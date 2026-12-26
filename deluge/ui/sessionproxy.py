#
# Copyright (C) 2010 Andrew Resch <andrewresch@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import logging
from time import time

from twisted.internet.defer import maybeDeferred, succeed

import deluge.component as component
from deluge.ui.client import client

log = logging.getLogger(__name__)


class SessionProxy(component.Component):
    """
    The SessionProxy component is used to cache session information client-side
    to reduce the number of RPCs needed to provide a rich user interface.

    It will query the Core for only changes in the status of the torrents
    and will try to satisfy client requests from the cache.

    """

    def __init__(self):
        log.debug('SessionProxy init..')
        component.Component.__init__(self, 'SessionProxy', interval=5)

        # Set the cache time in seconds
        # This is how long data will be valid before re-fetching from the core
        self.cache_time = 1.5

        # Hold the torrents' status.. {torrent_id: [time, {status_dict}], ...}
        self.torrents = {}

        # Holds the time of the last key update.. {torrent_id: {key1, time, ...}, ...}
        self.cache_times = {}

        # Tracks removal sequence numbers so in-flight responses don't resurrect removed torrents
        self._removal_seq = 0
        self._removed_torrents = {}

        # Tracks keys confirmed unavailable on the daemon (key -> timestamp) to avoid repeated fallbacks
        self._unavailable_keys = {}
        self._unavailable_key_ttl = 60.0

    def start(self):
        client.register_event_handler(
            'TorrentStateChangedEvent', self.on_torrent_state_changed
        )
        client.register_event_handler('TorrentRemovedEvent', self.on_torrent_removed)
        client.register_event_handler('TorrentAddedEvent', self.on_torrent_added)

        def on_get_session_state(torrent_ids):
            for torrent_id in torrent_ids:
                # Let's at least store the torrent ids with empty statuses
                # so that upcoming queries or status updates don't throw errors.
                self.torrents.setdefault(torrent_id, [time() - self.cache_time - 1, {}])
                self.cache_times.setdefault(torrent_id, {})
            return torrent_ids

        return client.core.get_session_state().addCallback(on_get_session_state)

    def stop(self):
        client.deregister_event_handler(
            'TorrentStateChangedEvent', self.on_torrent_state_changed
        )
        client.deregister_event_handler('TorrentRemovedEvent', self.on_torrent_removed)
        client.deregister_event_handler('TorrentAddedEvent', self.on_torrent_added)
        self.torrents = {}
        self.cache_times = {}
        self._removal_seq = 0
        self._removed_torrents = {}
        self._unavailable_keys = {}

    def create_status_dict(self, torrent_ids, keys):
        """
        Creates a status dict from the cache.

        :param torrent_ids: the torrent_ids
        :type torrent_ids: list of strings
        :param keys: the status keys
        :type keys: list of strings

        :returns: a dict with the status information for the *torrent_ids*
        :rtype: dict

        """
        sd = {}
        keys = set(keys)

        for torrent_id in torrent_ids:
            try:
                cached = self.torrents[torrent_id][1]
                if keys:
                    sd[torrent_id] = {k: cached[k] for k in keys if k in cached}
                else:
                    sd[torrent_id] = dict(cached)
            except KeyError:
                continue
        return sd

    def _find_missing_keys(self, torrent_id, keys, now):
        """Return requested keys absent from cache that are not known unavailable."""
        cached = self.torrents[torrent_id][1]
        missing = []
        for k in keys:
            if k not in cached:
                if (
                    k in self._unavailable_keys
                    and now - self._unavailable_keys[k] < self._unavailable_key_ttl
                ):
                    self.cache_times[torrent_id][k] = now
                else:
                    missing.append(k)
        return missing

    def get_torrent_status(self, torrent_id, keys):
        """
        Get a status dict for one torrent.

        :param torrent_id: the torrent_id
        :type torrent_id: string
        :param keys: the status keys
        :type keys: list of strings

        :returns: a dict of status information
        :rtype: dict

        """
        req_seq = self._removal_seq
        if torrent_id in self.torrents:
            # Keep track of keys we need to request from the core
            keys_to_get = []
            if not keys:
                keys = list(self.torrents[torrent_id][1])

            t_now = time()
            for key in keys:
                if t_now - self.cache_times[torrent_id].get(key, 0.0) > self.cache_time:
                    keys_to_get.append(key)
            if not keys_to_get and (keys or self.torrents[torrent_id][1]):
                return succeed(self.create_status_dict([torrent_id], keys)[torrent_id])
            else:
                d = client.core.get_torrent_status(torrent_id, keys_to_get, True)

                def on_status(result, torrent_id):
                    t = time()
                    try:
                        self.torrents[torrent_id][0] = t
                        self.torrents[torrent_id][1].update(result)
                        cached = self.torrents[torrent_id][1]
                        for k in result:
                            self.cache_times[torrent_id][k] = t
                            self._unavailable_keys.pop(k, None)
                        for key in keys_to_get:
                            if key in cached:
                                self.cache_times[torrent_id][key] = t
                        missing_keys = self._find_missing_keys(torrent_id, keys, t)
                        if missing_keys:

                            def on_missing(missing_result):
                                t2 = time()
                                if torrent_id in self.torrents:
                                    self.torrents[torrent_id][0] = t2
                                    self.torrents[torrent_id][1].update(missing_result)
                                    for k in missing_keys:
                                        self.cache_times[torrent_id][k] = t2
                                        if k in missing_result:
                                            self._unavailable_keys.pop(k, None)
                                        elif missing_result:
                                            self._unavailable_keys[k] = t2
                                    return self.create_status_dict([torrent_id], keys)[
                                        torrent_id
                                    ]
                                return {}

                            return client.core.get_torrent_status(
                                torrent_id, missing_keys, False
                            ).addCallback(on_missing)
                        return self.create_status_dict([torrent_id], keys)[torrent_id]
                    except KeyError:
                        log.debug(
                            f'Status missing for torrent (removed?): {torrent_id}'
                        )
                        return {}

                return d.addCallback(on_status, torrent_id)
        else:
            d = client.core.get_torrent_status(torrent_id, keys, True)

            def on_status(result):
                if self._removed_torrents.get(torrent_id, -1) > req_seq:
                    return {}
                if result:
                    t = time()
                    self.torrents.setdefault(torrent_id, [t, {}])
                    self.cache_times.setdefault(torrent_id, {})
                    self.torrents[torrent_id][0] = t
                    self.torrents[torrent_id][1].update(result)
                    for key in result:
                        self.cache_times[torrent_id][key] = t
                        self._unavailable_keys.pop(key, None)

                if keys and torrent_id in self.torrents:
                    t = time()
                    missing_keys = self._find_missing_keys(torrent_id, keys, t)
                    if missing_keys:

                        def on_missing(missing_result):
                            if self._removed_torrents.get(torrent_id, -1) > req_seq:
                                return {}
                            if torrent_id in self.torrents:
                                t2 = time()
                                self.torrents[torrent_id][0] = t2
                                self.torrents[torrent_id][1].update(missing_result)
                                for k in missing_keys:
                                    self.cache_times[torrent_id][k] = t2
                                    if k in missing_result:
                                        self._unavailable_keys.pop(k, None)
                                    elif missing_result:
                                        self._unavailable_keys[k] = t2
                                return self.create_status_dict([torrent_id], keys)[
                                    torrent_id
                                ]
                            return {}

                        return client.core.get_torrent_status(
                            torrent_id, missing_keys, False
                        ).addCallback(on_missing)
                    return self.create_status_dict([torrent_id], keys)[torrent_id]

                return result

            return d.addCallback(on_status)

    def get_torrents_status(self, filter_dict, keys):
        """
        Get a dict of torrent statuses.

        The filter can take 2 keys, *state* and *id*.  The state filter can be
        one of the torrent states or the special one *Active*.  The *id* key is
        simply a list of torrent_ids.

        :param filter_dict: the filter used for this query
        :type filter_dict: dict
        :param keys: the status keys
        :type keys: list of strings

        :returns: a dict of torrent_ids and their status dicts
        :rtype: dict

        """

        req_seq = self._removal_seq

        # Helper functions and callbacks ---------------------------------------
        def on_status(result, torrent_ids, keys):
            # Update the internal torrent status dict with the update values
            t = time()
            for key, value in result.items():
                if key not in self.torrents:
                    if self._removed_torrents.get(key, -1) > req_seq:
                        # The torrent was removed while the request was in flight
                        continue
                    self.torrents[key] = [t, {}]
                    self.cache_times[key] = {}
                self.torrents[key][0] = t
                self.torrents[key][1].update(value)
                for k in value:
                    self.cache_times[key][k] = t
                    self._unavailable_keys.pop(k, None)
                if keys:
                    cached = self.torrents[key][1]
                    for k in keys:
                        if k in cached:
                            self.cache_times[key][k] = t

            # Create the status dict
            if not torrent_ids:
                torrent_ids = list(result)

            if keys:
                missing_tids = []
                missing_keys = set()
                for tid in torrent_ids:
                    if tid in self.torrents:
                        tid_missing = self._find_missing_keys(tid, keys, t)
                        if tid_missing:
                            missing_tids.append(tid)
                            missing_keys.update(tid_missing)

                if missing_tids:
                    missing_keys_list = list(missing_keys)

                    def on_missing(missing_result):
                        t2 = time()
                        returned_keys = set()
                        for tid, value in missing_result.items():
                            if tid in self.torrents:
                                self.torrents[tid][0] = t2
                                self.torrents[tid][1].update(value)
                                for k in missing_keys_list:
                                    self.cache_times[tid][k] = t2
                                returned_keys.update(value)
                        for k in missing_keys_list:
                            if k in returned_keys:
                                self._unavailable_keys.pop(k, None)
                            elif missing_result:
                                self._unavailable_keys[k] = t2
                        return self.create_status_dict(torrent_ids, keys)

                    return client.core.get_torrents_status(
                        {'id': missing_tids}, missing_keys_list, False
                    ).addCallback(on_missing)

            return self.create_status_dict(torrent_ids, keys)

        def find_torrents_to_fetch(torrent_ids):
            to_fetch = []
            t = time()
            for torrent_id in torrent_ids:
                torrent = self.torrents[torrent_id]
                if t - torrent[0] > self.cache_time:
                    to_fetch.append(torrent_id)
                else:
                    # We need to check if a key is expired
                    for key in keys:
                        if (
                            t - self.cache_times[torrent_id].get(key, 0.0)
                            > self.cache_time
                        ):
                            to_fetch.append(torrent_id)
                            break

            return to_fetch

        # -----------------------------------------------------------------------

        if not filter_dict:
            # This means we want all the torrents status
            # We get a list of any torrent_ids with expired status dicts
            torrents_list = list(self.torrents)
            to_fetch = find_torrents_to_fetch(torrents_list)
            if to_fetch:
                d = client.core.get_torrents_status({'id': to_fetch}, keys, True)
                return d.addCallback(on_status, torrents_list, keys)

            # Don't need to fetch anything
            return maybeDeferred(self.create_status_dict, torrents_list, keys)

        if len(filter_dict) == 1 and 'id' in filter_dict:
            # At this point we should have a filter with just "id" in it
            to_fetch = find_torrents_to_fetch(filter_dict['id'])
            if to_fetch:
                d = client.core.get_torrents_status({'id': to_fetch}, keys, True)
                return d.addCallback(on_status, filter_dict['id'], keys)
            else:
                # Don't need to fetch anything, so just return data from the cache
                return maybeDeferred(self.create_status_dict, filter_dict['id'], keys)
        else:
            # This is a keyworded filter so lets just pass it onto the core
            # XXX: Add more caching here.
            d = client.core.get_torrents_status(filter_dict, keys, True)
            return d.addCallback(on_status, None, keys)

    def on_torrent_state_changed(self, torrent_id, state):
        if torrent_id in self.torrents:
            self.cache_times.setdefault(torrent_id, {})['state'] = 0.0

    def on_torrent_added(self, torrent_id, from_state):
        self._removed_torrents.pop(torrent_id, None)
        self.torrents.setdefault(torrent_id, [time() - self.cache_time - 1, {}])
        self.cache_times.setdefault(torrent_id, {})

        def on_status(status):
            if torrent_id in self.torrents:
                t = time()
                self.torrents[torrent_id][0] = t
                self.torrents[torrent_id][1].update(status)
                for key in status:
                    self.cache_times[torrent_id][key] = t
                    self._unavailable_keys.pop(key, None)

        client.core.get_torrent_status(torrent_id, [], True).addCallback(on_status)

    def on_torrent_removed(self, torrent_id):
        self._removal_seq += 1
        self._removed_torrents[torrent_id] = self._removal_seq
        if len(self._removed_torrents) > 100:
            cutoff = self._removal_seq - 100
            self._removed_torrents = {
                tid: seq for tid, seq in self._removed_torrents.items() if seq > cutoff
            }
        if torrent_id in self.torrents:
            del self.torrents[torrent_id]
            del self.cache_times[torrent_id]
