#
# Copyright (C) 2016 bendikro <bro.devel+deluge@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
from twisted.internet.defer import Deferred, maybeDeferred, succeed
from twisted.internet.task import Clock

import deluge.component as component
import deluge.ui.sessionproxy
from deluge.conftest import BaseTestCase


class Core:
    def __init__(self):
        self.reset()

    def reset(self):
        self.torrents = {}
        self.torrents['a'] = {'key1': 1, 'key2': 2, 'key3': 3, 'state': 'Downloading'}
        self.torrents['b'] = {'key1': 1, 'key2': 2, 'key3': 3, 'state': 'Downloading'}
        self.torrents['c'] = {'key1': 1, 'key2': 2, 'key3': 3, 'state': 'Seeding'}
        self.prev_status = {}
        self.calls = []
        self.pending_torrents_status = None
        self.pending_torrent_status = None

    def get_session_state(self):
        return maybeDeferred(self.torrents.keys)

    def get_torrent_status(self, torrent_id, keys, diff=False):
        self.calls.append(('get_torrent_status', torrent_id, list(keys), diff))
        if torrent_id not in self.torrents:
            return succeed({})

        if not keys:
            keys = list(self.torrents[torrent_id])

        status_dict = {
            key: self.torrents[torrent_id][key]
            for key in keys
            if key in self.torrents[torrent_id]
        }

        if not diff:
            ret = status_dict
        elif torrent_id in self.prev_status:
            ret = {}
            for key, value in status_dict.items():
                if (
                    key not in self.prev_status[torrent_id]
                    or self.prev_status[torrent_id][key] != value
                ):
                    ret[key] = value
            self.prev_status[torrent_id].update(status_dict)
        else:
            self.prev_status[torrent_id] = dict(status_dict)
            ret = dict(status_dict)

        if self.pending_torrent_status is not None:
            d = Deferred()
            self.pending_torrent_status.append((d, ret))
            return d
        return succeed(ret)

    def get_torrents_status(self, filter_dict, keys, diff=False):
        self.calls.append(('get_torrents_status', dict(filter_dict), list(keys), diff))
        if not filter_dict:
            torrents = list(self.torrents)
        elif 'id' in filter_dict:
            torrents = [tid for tid in filter_dict['id'] if tid in self.torrents]
        else:
            torrents = [
                tid
                for tid, status in self.torrents.items()
                if all(status.get(fk) == fv for fk, fv in filter_dict.items())
            ]

        ret = {}
        for torrent in torrents:
            t_keys = keys if keys else list(self.torrents[torrent])
            status_dict = {
                key: self.torrents[torrent][key]
                for key in t_keys
                if key in self.torrents[torrent]
            }
            if not diff:
                ret[torrent] = status_dict
            else:
                if torrent in self.prev_status:
                    t_diff = {}
                    for key, value in status_dict.items():
                        if (
                            key not in self.prev_status[torrent]
                            or self.prev_status[torrent][key] != value
                        ):
                            t_diff[key] = value
                    self.prev_status[torrent].update(status_dict)
                    ret[torrent] = t_diff
                else:
                    self.prev_status[torrent] = dict(status_dict)
                    ret[torrent] = dict(status_dict)

        if self.pending_torrents_status is not None:
            d = Deferred()
            self.pending_torrents_status.append((d, ret))
            return d
        return succeed(ret)


class Client:
    def __init__(self):
        self.core = Core()

    def __noop__(self, *args, **kwargs):
        return None

    def __getattr__(self, *args, **kwargs):
        return self.__noop__


client = Client()


class TestSessionProxy(BaseTestCase):
    def set_up(self):
        self.clock = Clock()
        self.patch(deluge.ui.sessionproxy, 'time', self.clock.seconds)
        self.patch(deluge.ui.sessionproxy, 'client', client)
        self.sp = deluge.ui.sessionproxy.SessionProxy()
        client.core.reset()
        d = self.sp.start()

        def do_get_torrents_status(torrent_ids):
            initial_keys = []
            # Advance clock to expire the cache times
            self.clock.advance(2)
            return self.sp.get_torrents_status({'id': torrent_ids}, initial_keys)

        d.addCallback(do_get_torrents_status)
        return d

    def tear_down(self):
        return component.deregister(self.sp)

    def test_startup(self):
        assert client.core.torrents['a'] == self.sp.torrents['a'][1]

    async def test_get_torrent_status_no_change(self):
        result = await self.sp.get_torrent_status('a', [])
        assert result == client.core.torrents['a']

    async def test_get_torrent_status_change_with_cache(self):
        client.core.torrents['a']['key1'] = 2
        result = await self.sp.get_torrent_status('a', ['key1'])
        assert result == {'key1': 1}

    async def test_get_torrent_status_change_without_cache(self):
        client.core.torrents['a']['key1'] = 2
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrent_status('a', [])
        assert result == client.core.torrents['a']

    async def test_get_torrent_status_key_not_updated(self):
        self.clock.advance(self.sp.cache_time + 0.1)
        self.sp.get_torrent_status('a', ['key1'])
        client.core.torrents['a']['key2'] = 99
        result = await self.sp.get_torrent_status('a', ['key2'])
        assert result == {'key2': 99}

    async def test_get_torrents_status_key_not_updated(self):
        self.clock.advance(self.sp.cache_time + 0.1)
        self.sp.get_torrents_status({'id': ['a']}, ['key1'])
        client.core.torrents['a']['key2'] = 99
        result = await self.sp.get_torrents_status({'id': ['a']}, ['key2'])
        assert result == {'a': {'key2': 99}}

    async def test_on_torrent_added_preserves_cache_and_syncs_diff(self):
        # Daemon already has a new torrent 'd'
        client.core.torrents['d'] = {
            'key1': 10,
            'key2': 20,
            'key3': 30,
            'state': 'Checking',
        }
        self.sp.on_torrent_added('d', False)
        # on_torrent_added must have used diff=True so daemon prev_status is populated
        assert client.core.prev_status['d'] == client.core.torrents['d']
        assert self.sp.torrents['d'][1] == client.core.torrents['d']

        # Value changes A -> B -> A: daemon and client stay in sync
        client.core.torrents['d']['state'] = 'Downloading'
        self.clock.advance(self.sp.cache_time + 0.1)
        res = await self.sp.get_torrent_status('d', ['state'])
        assert res == {'state': 'Downloading'}

        client.core.torrents['d']['state'] = 'Checking'
        self.clock.advance(self.sp.cache_time + 0.1)
        res = await self.sp.get_torrent_status('d', ['state'])
        assert res == {'state': 'Checking'}

        # Calling on_torrent_added again for an already-cached torrent must not wipe it
        self.sp.on_torrent_added('d', False)
        assert self.sp.torrents['d'][1]['key1'] == 10

    async def test_on_torrent_state_changed_no_stale_state(self):
        # Start with state 'Downloading' in both client and daemon prev_status
        assert self.sp.torrents['a'][1]['state'] == 'Downloading'
        assert client.core.prev_status['a']['state'] == 'Downloading'

        # Torrent transitions to Paused and event arrives
        client.core.torrents['a']['state'] = 'Paused'
        self.sp.on_torrent_state_changed('a', 'Paused')

        # Event invalidated 'state' cache time, so an immediate fetch gets 'Paused' via diff=True
        res = await self.sp.get_torrent_status('a', ['state'])
        assert res == {'state': 'Paused'}
        assert client.core.prev_status['a']['state'] == 'Paused'

        # Transition back to Downloading works without going stale
        client.core.torrents['a']['state'] = 'Downloading'
        self.sp.on_torrent_state_changed('a', 'Downloading')
        res = await self.sp.get_torrent_status('a', ['state'])
        assert res == {'state': 'Downloading'}

    async def test_get_torrents_status_stores_untracked_torrent(self):
        # Torrent 'd' exists on daemon before SessionProxy receives TorrentAddedEvent
        client.core.torrents['d'] = {
            'key1': 7,
            'key2': 8,
            'key3': 9,
            'state': 'Downloading',
        }
        result = await self.sp.get_torrents_status(
            {'state': 'Downloading'}, ['key1', 'state']
        )
        assert 'd' in result
        assert result['d'] == {'key1': 7, 'state': 'Downloading'}
        assert self.sp.torrents['d'][1]['key1'] == 7

        # Subsequent diff refresh still returns 'key1' even though it hasn't changed
        self.clock.advance(self.sp.cache_time + 0.1)
        result2 = await self.sp.get_torrents_status({'id': ['d']}, ['key1'])
        assert result2 == {'d': {'key1': 7}}

    async def test_get_torrents_status_does_not_resurrect_removed_torrent(self):
        # Hold the RPC response in flight while the torrent is removed
        client.core.pending_torrents_status = []
        self.clock.advance(self.sp.cache_time + 0.1)
        d = self.sp.get_torrents_status({'state': 'Downloading'}, ['key1'])

        # Remove torrent 'a' while the request is in flight
        self.sp.on_torrent_removed('a')
        assert 'a' not in self.sp.torrents

        # Complete the in-flight RPC response
        pending_d, payload = client.core.pending_torrents_status.pop()
        client.core.pending_torrents_status = None
        pending_d.callback(payload)

        result = await d
        assert 'a' not in self.sp.torrents
        assert 'a' not in result

    async def test_gap_recovery_get_torrent_status(self):
        # Simulate a desync: daemon thinks client has 'key1', but client cache is missing it
        del self.sp.torrents['a'][1]['key1']
        self.clock.advance(self.sp.cache_time + 0.1)

        result = await self.sp.get_torrent_status('a', ['key1', 'key2'])
        assert result == {'key1': 1, 'key2': 2}
        assert self.sp.torrents['a'][1]['key1'] == 1

    async def test_gap_recovery_get_torrents_status(self):
        # Simulate a desync: daemon thinks client has 'key1', but client cache is missing it
        del self.sp.torrents['a'][1]['key1']
        self.clock.advance(self.sp.cache_time + 0.1)

        result = await self.sp.get_torrents_status({'id': ['a']}, ['key1', 'key2'])
        assert result == {'a': {'key1': 1, 'key2': 2}}
        assert self.sp.torrents['a'][1]['key1'] == 1

    async def test_get_torrent_status_unknown_torrent_mutable_entry(self):
        # Unknown torrent fetched via get_torrent_status must be stored as a mutable list
        client.core.torrents['d'] = {
            'key1': 42,
            'key2': 43,
            'key3': 44,
            'state': 'Seeding',
        }
        res = await self.sp.get_torrent_status('d', ['key1'])
        assert res == {'key1': 42}

        # Subsequent get_torrents_status must be able to update timestamp without TypeError
        self.clock.advance(self.sp.cache_time + 0.1)
        client.core.torrents['d']['key1'] = 45
        res2 = await self.sp.get_torrents_status({'id': ['d']}, ['key1'])
        assert res2 == {'d': {'key1': 45}}

    async def test_unavailable_key_does_not_amplify_rpcs(self):
        # Request a key that does not exist on the daemon (e.g. disabled plugin key)
        client.core.calls.clear()
        self.clock.advance(self.sp.cache_time + 0.1)
        res = await self.sp.get_torrents_status({'id': ['a']}, ['key1', 'label'])
        assert res == {'a': {'key1': 1}}
        # First call runs diff=True + one diff=False fallback to confirm absence
        assert len(client.core.calls) == 2

        # Within cache_time: served completely from cache (0 RPCs)
        client.core.calls.clear()
        res2 = await self.sp.get_torrents_status({'id': ['a']}, ['key1', 'label'])
        assert res2 == {'a': {'key1': 1}}
        assert len(client.core.calls) == 0

        # After cache_time expires (within unavailable TTL): only 1 diff=True RPC, no fallback
        client.core.calls.clear()
        self.clock.advance(self.sp.cache_time + 0.1)
        res3 = await self.sp.get_torrents_status({'id': ['a']}, ['key1', 'label'])
        assert res3 == {'a': {'key1': 1}}
        assert len(client.core.calls) == 1
        assert client.core.calls[0][3] is True

        # If the plugin is later enabled and returns 'label', normal diff=True picks it up
        client.core.torrents['a']['label'] = 'movies'
        self.clock.advance(self.sp.cache_time + 0.1)
        res4 = await self.sp.get_torrents_status({'id': ['a']}, ['key1', 'label'])
        assert res4 == {'a': {'key1': 1, 'label': 'movies'}}
        assert 'label' not in self.sp._unavailable_keys

    async def test_get_torrent_status_nonexistent_torrent_single_rpc(self):
        client.core.calls.clear()
        res = await self.sp.get_torrent_status('nonexistent', ['key1'])
        assert res == {}
        assert len(client.core.calls) == 1

    async def test_get_torrent_status_unknown_respects_in_flight_removal(self):
        client.core.torrents['d'] = {
            'key1': 10,
            'key2': 20,
            'key3': 30,
            'state': 'Seeding',
        }
        client.core.pending_torrent_status = []
        d = self.sp.get_torrent_status('d', ['key1'])

        # Torrent 'd' is removed while the RPC is in flight
        self.sp.on_torrent_removed('d')

        pending_d, payload = client.core.pending_torrent_status.pop()
        client.core.pending_torrent_status = None
        pending_d.callback(payload)

        res = await d
        assert res == {}
        assert 'd' not in self.sp.torrents

    async def test_get_torrent_status_unknown_merges_with_concurrent_add(self):
        client.core.torrents['d'] = {
            'key1': 10,
            'key2': 20,
            'key3': 30,
            'state': 'Seeding',
        }
        client.core.pending_torrent_status = []
        d = self.sp.get_torrent_status('d', ['key1'])

        # While in flight, torrent 'd' is added with 'key2' already cached
        self.sp.torrents['d'] = [self.clock.seconds(), {'key2': 20}]
        self.sp.cache_times['d'] = {'key2': self.clock.seconds()}

        pending_d, payload = client.core.pending_torrent_status.pop()
        client.core.pending_torrent_status = None
        pending_d.callback(payload)

        res = await d
        assert res == {'key1': 10}
        assert self.sp.torrents['d'][1]['key1'] == 10
        assert self.sp.torrents['d'][1]['key2'] == 20

    async def test_removed_torrent_fallback_does_not_poison_unavailable_keys(self):
        # Torrent 'a' is missing 'key1' in client cache, and is deleted on the daemon
        # before TorrentRemovedEvent reaches the client.
        del self.sp.torrents['a'][1]['key1']
        del client.core.torrents['a']
        self.clock.advance(self.sp.cache_time + 0.1)

        await self.sp.get_torrent_status('a', ['key1'])
        # 'key1' must NOT be marked globally unavailable just because 'a' disappeared
        assert 'key1' not in self.sp._unavailable_keys

        # Gap recovery for 'key1' on torrent 'b' still works
        del self.sp.torrents['b'][1]['key1']
        res = await self.sp.get_torrent_status('b', ['key1'])
        assert res == {'key1': 1}

    def test_create_status_dict_equal_len_different_keys(self):
        # Torrents with equal-length but disjoint cached key sets must not drop entries
        self.sp.torrents['x'] = [self.clock.seconds(), {'key1': 1, 'key2': 2}]
        self.sp.torrents['y'] = [self.clock.seconds(), {'key1': 10, 'key3': 30}]

        res = self.sp.create_status_dict(['x', 'y'], ['key1'])
        assert res == {'x': {'key1': 1}, 'y': {'key1': 10}}

    async def test_get_torrent_status_all_keys_on_empty_cache(self):
        # Empty cached dict (e.g. right after start()) with keys=[] must fetch from core
        client.core.torrents['e'] = {
            'key1': 11,
            'key2': 22,
            'key3': 33,
            'state': 'Seeding',
        }
        self.sp.torrents['e'] = [self.clock.seconds() - self.sp.cache_time - 1, {}]
        self.sp.cache_times['e'] = {}

        res = await self.sp.get_torrent_status('e', [])
        assert res == client.core.torrents['e']
        assert self.sp.torrents['e'][1] == client.core.torrents['e']
