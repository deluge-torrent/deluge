#
# Copyright (C) 2007-2009 Andrew Resch <andrewresch@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

"""Internal Torrent class

Attributes:
    LT_TORRENT_STATE_MAP (dict): Maps the torrent state from libtorrent to Deluge state.

"""

import logging
import os
import socket
import threading
import time
from collections import namedtuple
from urllib.parse import urlparse

from twisted.internet import reactor, threads
from twisted.internet.defer import (
    Deferred,
    DeferredList,
    DeferredLock,
    ensureDeferred,
    maybeDeferred,
)
from twisted.python.failure import Failure

import deluge.component as component
from deluge._libtorrent import lt
from deluge.common import decode_bytes
from deluge.configmanager import ConfigManager, get_config_dir
from deluge.core import filecopy
from deluge.core.authmanager import AUTH_LEVEL_ADMIN
from deluge.decorators import deprecated
from deluge.event import (
    TorrentFolderRenamedEvent,
    TorrentStateChangedEvent,
    TorrentTrackerStatusEvent,
)

log = logging.getLogger(__name__)

# Status keys whose functions make synchronous libtorrent calls, each waiting on
# libtorrent's network thread: around a second apiece when it is saturated.
SLOW_STATUS_KEYS = ('file_progress', 'peers', 'pieces')

# pygeoip in STANDARD mode seeks a shared file descriptor, so guard concurrent
# get_peers() lookups across the TorrentStatus worker pool.
_geoip_lock = threading.Lock()


# One Deluge-managed move between volumes at a time, copy and verification.
_move_lock = DeferredLock()
# Seconds to wait for libtorrent to write out a finished download.
CACHE_FLUSH_TIMEOUT = 300

# What to clean up once libtorrent confirms it uses the copied files.
_MovedFiles = namedtuple('_MovedFiles', 'source sources created')

LT_TORRENT_STATE_MAP = {
    'queued_for_checking': 'Checking',
    'checking_files': 'Checking',
    'downloading_metadata': 'Downloading',
    'downloading': 'Downloading',
    'finished': 'Seeding',
    'seeding': 'Seeding',
    'allocating': 'Allocating',
    'checking_resume_data': 'Checking',
}


def sanitize_filepath(filepath, folder=False):
    """Returns a sanitized filepath to pass to libtorrent rename_file().

    The filepath will have backslashes substituted along with whitespace
    padding and duplicate slashes stripped.

    Args:
        folder (bool): A trailing slash is appended to the returned filepath.
    """

    def clean_filename(filename):
        """Strips whitespace and discards dotted filenames"""
        filename = filename.strip()
        if filename.replace('.', '') == '':
            return ''
        return filename

    if '\\' in filepath or '/' in filepath:
        folderpath = filepath.replace('\\', '/').split('/')
        folderpath = [clean_filename(x) for x in folderpath]
        newfilepath = '/'.join([path for path in folderpath if path])
    else:
        newfilepath = clean_filename(filepath)

    if folder is True:
        newfilepath += '/'

    return newfilepath


def convert_lt_files(files, renamed_files=None):
    """Indexes and decodes files from libtorrent file_storage.

    Args:
        files (file_storage): The libtorrent torrent files.
        renamed_files (renamed_files, optional): Libtorrent renamed files mapping.

    Returns:
        list of dict: The files.

        The format for the file dict::

            {
                "index": int,
                "path": str,
                "size": int,
                "offset": int
            }
    """
    filelist = []
    for index in range(files.num_files()):
        raw_path = (
            renamed_files.file_path(files, index)
            if renamed_files is not None
            else files.file_path(index)
        )
        file_path = decode_bytes(raw_path)

        filelist.append(
            {
                'index': index,
                'path': file_path.replace('\\', '/'),
                'size': files.file_size(index),
                'offset': files.file_offset(index),
            }
        )

    return filelist


class TorrentOptions(dict):
    """TorrentOptions create a dict of the torrent options.

    Attributes:
        add_paused (bool): Add the torrrent in a paused state.
        auto_managed (bool): Set torrent to auto managed mode, i.e. will be started or queued automatically.
        download_location (str): The path for the torrent data to be stored while downloading.
        file_priorities (list of int): The priority for files in torrent, range is [0..7] however
            only [0, 1, 4, 7] are normally used and correspond to [Skip, Low, Normal, High]
        mapped_files (dict): A mapping of the renamed filenames in 'index:filename' pairs.
        max_connections (int): Sets maximum number of connections this torrent will open.
            This must be at least 2. The default is unlimited (-1).
        max_download_speed (float): Will limit the download bandwidth used by this torrent to the
            limit you set.The default is unlimited (-1) but will not exceed global limit.
        max_upload_slots (int): Sets the maximum number of peers that are
            unchoked at the same time on this torrent. This defaults to infinite (-1).
        max_upload_speed (float): Will limit the upload bandwidth used by this torrent to the limit
            you set. The default is unlimited (-1) but will not exceed global limit.
        move_completed (bool): Move the torrent when downloading has finished.
        move_completed_path (str): The path to move torrent to when downloading has finished.
        name (str): The display name of the torrent.
        owner (str): The user this torrent belongs to.
        pre_allocate_storage (bool): When adding the torrent should all files be pre-allocated.
        prioritize_first_last_pieces (bool): Prioritize the first and last pieces in the torrent.
        remove_at_ratio (bool): Remove the torrent when it has reached the stop_ratio.
        seed_mode (bool): Assume that all files are present for this torrent (Only used when adding a torent).
        sequential_download (bool): Download the pieces of the torrent in order.
        shared (bool): Enable the torrent to be seen by other Deluge users.
        stop_at_ratio (bool): Stop the torrent when it has reached stop_ratio.
        stop_ratio (float): The seeding ratio to stop (or remove) the torrent at.
        super_seeding (bool): Enable super seeding/initial seeding.
    """

    def __init__(self):
        super().__init__()
        config = ConfigManager('core.conf').config
        options_conf_map = {
            'add_paused': 'add_paused',
            'auto_managed': 'auto_managed',
            'download_location': 'download_location',
            'max_connections': 'max_connections_per_torrent',
            'max_download_speed': 'max_download_speed_per_torrent',
            'max_upload_slots': 'max_upload_slots_per_torrent',
            'max_upload_speed': 'max_upload_speed_per_torrent',
            'move_completed': 'move_completed',
            'move_completed_path': 'move_completed_path',
            'pre_allocate_storage': 'pre_allocate_storage',
            'prioritize_first_last_pieces': 'prioritize_first_last_pieces',
            'remove_at_ratio': 'remove_seed_at_ratio',
            'sequential_download': 'sequential_download',
            'shared': 'shared',
            'stop_at_ratio': 'stop_seed_at_ratio',
            'stop_ratio': 'stop_seed_ratio',
            'super_seeding': 'super_seeding',
        }
        for opt_k, conf_k in options_conf_map.items():
            self[opt_k] = config[conf_k]
        self['file_priorities'] = []
        self['mapped_files'] = {}
        self['name'] = ''
        self['owner'] = ''
        self['seed_mode'] = False


class TorrentError:
    def __init__(self, error_message, was_paused=False, restart_to_resume=False):
        self.error_message = error_message
        self.was_paused = was_paused
        self.restart_to_resume = restart_to_resume


class Torrent:
    """Torrent holds information about torrents added to the libtorrent session.

    Args:
        handle: The libtorrent torrent handle.
        options (dict): The torrent options.
        state (TorrentState): The torrent state.
        filename (str): The filename of the torrent file.
        magnet (str): The magnet URI.

    Attributes:
        torrent_id (str): The torrent_id for this torrent
        handle: Holds the libtorrent torrent handle
        magnet (str): The magnet URI used to add this torrent (if available).
        status: Holds status info so that we don"t need to keep getting it from libtorrent.
        torrent_info: store the torrent info.
        has_metadata (bool): True if the metadata for the torrent is available, False otherwise.
        status_funcs (dict): The function mappings to get torrent status
        prev_status (dict): Previous status dicts returned for this torrent. We use this to return
            dicts that only contain changes from the previous.
            {session_id: status_dict, ...}
        waiting_on_folder_rename (list of dict): A list of Deferreds for file indexes we're waiting for file_rename
            alerts on. This is so we can send one folder_renamed signal instead of multiple file_renamed signals.
            [{index: Deferred, ...}, ...]
        options (dict): The torrent options.
        filename (str): The filename of the torrent file in case it is required.
        is_finished (bool): Keep track if torrent is finished to prevent some weird things on state load.
        statusmsg (str): Status message holds error/extra info about the torrent.
        state (str): The torrent's state
        trackers (list of dict): The torrent's trackers
        tracker_status (str): Status message of currently connected tracker
        tracker_host (str): Hostname of the currently connected tracker
        forcing_recheck (bool): Keep track if we're forcing a recheck of the torrent
        forcing_recheck_paused (bool): Keep track if we're forcing a recheck of the torrent so that
            we can re-pause it after its done if necessary
        forced_error (TorrentError): Keep track if we have forced this torrent to be in Error state.
    """

    def __init__(self, handle, options, state=None, filename=None, magnet=None):
        self.torrent_id = str(handle.info_hash())
        if log.isEnabledFor(logging.DEBUG):
            log.debug('Creating torrent object %s', self.torrent_id)

        # Get the core config
        self.config = ConfigManager('core.conf')
        self.rpcserver = component.get('RPCServer')

        self.handle = handle

        self.magnet = magnet
        self._status: lt.torrent_status | None = None
        self._status_last_update: float = 0.0

        self.torrent_info = self.handle.torrent_file()
        self.has_metadata = self.status.has_metadata

        self.options = TorrentOptions()
        self.options.update(options)

        # Load values from state if we have it
        if state:
            self.set_trackers(state.trackers)
            self.is_finished = state.is_finished
            self.filename = state.filename
        else:
            self.set_trackers()
            self.is_finished = False
            self.filename = filename

        if not self.filename:
            self.filename = ''

        self.forced_error = None
        self.statusmsg = None
        self.state = None
        self.moving_storage_dest_path = None
        # Set while Deluge itself copies the data to another volume.
        self.copy_progress = None
        # Set from pointing libtorrent at the copied files until the source is gone.
        self._moved_files = None
        self._removing_source = False
        self._cache_flushed = None
        self.tracker_status = ''
        self.tracker_host = None
        self.scrape_check_pending = False
        self.forcing_recheck = False
        self.forcing_recheck_paused = False
        self.status_funcs = None
        self.prev_status = {}
        self._slow_status_waiters = {}
        self.waiting_on_folder_rename = []

        self._create_status_funcs()
        self.set_options(self.options)
        self.update_state()

        if log.isEnabledFor(logging.DEBUG):
            log.debug('Torrent object created.')

    def _set_handle_flags(self, flag: lt.torrent_flags, set_flag: bool):
        """set or unset a flag to the lt handle

        Args:
            flag (lt.torrent_flags): the flag to set/unset
            set_flag (bool): True for setting the flag, False for unsetting it
        """
        if set_flag:
            self.handle.set_flags(flag)
        else:
            self.handle.unset_flags(flag)

    def on_metadata_received(self):
        """Process the metadata received alert for this torrent"""
        self.has_metadata = True
        self.torrent_info = self.handle.get_torrent_info()
        if self.options['prioritize_first_last_pieces']:
            self.set_prioritize_first_last_pieces(True)
        self.write_torrentfile()

    def on_file_priorities_updated(self):
        """Process the file prio alert for this torrent"""
        # Libtorrent has just reset the piece priorities to those of the files.
        if self.options['prioritize_first_last_pieces']:
            self.set_prioritize_first_last_pieces(True)

    # --- Options methods ---
    def set_options(self, options):
        """Set the torrent options.

        Args:
            options (dict): Torrent options, see TorrentOptions class for valid keys.
        """

        # Skip set_prioritize_first_last if set_file_priorities is in options as it also calls the method.
        if 'file_priorities' in options and 'prioritize_first_last_pieces' in options:
            self.options['prioritize_first_last_pieces'] = options.pop(
                'prioritize_first_last_pieces'
            )

        for key, value in options.items():
            if key in self.options:
                options_set_func = getattr(self, 'set_' + key, None)
                if options_set_func:
                    options_set_func(value)
                else:
                    # Update config options that do not have funcs
                    self.options[key] = value

    def get_options(self):
        """Get the torrent options.

        Returns:
            dict: the torrent options.
        """
        return self.options

    def set_max_connections(self, max_connections):
        """Sets maximum number of connections this torrent will open.

        Args:
            max_connections (int): Maximum number of connections

        Note:
            The minimum value for handle.max_connections is 2 (or -1 for unlimited connections).
            This is enforced by libtorrent and values 0 or 1 raise an assert with lt debug builds.
        """

        if max_connections == 0:
            max_connections = -1
        elif max_connections == 1:
            max_connections = 2

        self.options['max_connections'] = max_connections
        self.handle.set_max_connections(max_connections)

    def set_max_upload_slots(self, max_slots):
        """Sets maximum number of upload slots for this torrent.

        Args:
            max_slots (int): Maximum upload slots
        """
        self.options['max_upload_slots'] = max_slots
        self.handle.set_max_uploads(max_slots)

    def set_max_upload_speed(self, m_up_speed):
        """Sets maximum upload speed for this torrent.

        Args:
            m_up_speed (float): Maximum upload speed in KiB/s.
        """
        self.options['max_upload_speed'] = m_up_speed
        if m_up_speed < 0:
            value = -1
        else:
            value = int(m_up_speed * 1024)
        self.handle.set_upload_limit(value)

    def set_max_download_speed(self, m_down_speed):
        """Sets maximum download speed for this torrent.

        Args:
            m_down_speed (float): Maximum download speed in KiB/s.
        """
        self.options['max_download_speed'] = m_down_speed
        if m_down_speed < 0:
            value = -1
        else:
            value = int(m_down_speed * 1024)
        self.handle.set_download_limit(value)

    @deprecated
    def set_prioritize_first_last(self, prioritize):
        """Deprecated: Use set_prioritize_first_last_pieces."""
        self.set_prioritize_first_last_pieces(prioritize)

    def set_prioritize_first_last_pieces(self, prioritize):
        """Prioritize the first and last pieces in the torrent.

        Args:
            prioritize (bool): Prioritize the first and last pieces.

        """
        if not self.has_metadata:
            return

        self.options['prioritize_first_last_pieces'] = prioritize
        if not prioritize:
            # If we are turning off this option, call set_file_priorities to
            # reset all the piece priorities
            self.set_file_priorities(self.options['file_priorities'])
            return

        # A list of priorities for each piece in the torrent
        priorities = self._get_file_piece_priorities()

        def get_file_piece(idx, byte_offset):
            return self.torrent_info.map_file(idx, byte_offset, 0).piece

        files = self._get_file_storage()
        for idx in range(files.num_files()):
            file_size = files.file_size(idx)
            two_percent_bytes = int(0.02 * file_size)
            # Get the pieces for the byte offsets
            first_start = get_file_piece(idx, 0)
            first_end = get_file_piece(idx, two_percent_bytes) + 1
            last_start = get_file_piece(idx, file_size - two_percent_bytes)
            last_end = get_file_piece(idx, max(file_size - 1, 0)) + 1

            # Set the pieces in first and last ranges to priority 7
            # if they are not marked as do not download
            priorities[first_start:first_end] = [
                p and 7 for p in priorities[first_start:first_end]
            ]
            priorities[last_start:last_end] = [
                p and 7 for p in priorities[last_start:last_end]
            ]

        # Setting the priorites for all the pieces of this torrent
        self.handle.prioritize_pieces(priorities)

    def _get_file_piece_priorities(self):
        """Return the priority of each piece, based on the file priorities.

        The piece priorities from libtorrent can be out of date as it updates them
        asynchronously after the file priorities are set.
        """
        files = self._get_file_storage()
        file_priorities = self.options['file_priorities']
        if len(file_priorities) != files.num_files():
            file_priorities = self.handle.get_file_priorities()

        priorities = [0] * self.torrent_info.num_pieces()
        for idx, priority in enumerate(file_priorities):
            file_size = files.file_size(idx)
            is_pad_file = files.file_flags(idx) & lt.file_flags_t.flag_pad_file
            if not file_size or is_pad_file:
                continue

            first_piece = self.torrent_info.map_file(idx, 0, 0).piece
            last_piece = self.torrent_info.map_file(idx, file_size - 1, 0).piece
            for piece in range(first_piece, last_piece + 1):
                # A piece shared by several files has the highest priority of them
                priorities[piece] = max(priorities[piece], priority)
        return priorities

    def set_sequential_download(self, sequential):
        """Sets whether to download the pieces of the torrent in order.

        Args:
            sequential (bool): Enable sequential downloading.
        """
        self.options['sequential_download'] = sequential
        self._set_handle_flags(
            flag=lt.torrent_flags.sequential_download,
            set_flag=sequential,
        )

    def set_auto_managed(self, auto_managed):
        """Set auto managed mode, i.e. will be started or queued automatically.

        Args:
            auto_managed (bool): Enable auto managed.
        """
        self.options['auto_managed'] = auto_managed
        if not (self.status.paused and not self.status.auto_managed):
            self._set_handle_flags(
                flag=lt.torrent_flags.auto_managed,
                set_flag=auto_managed,
            )
            self.update_state()

    def set_super_seeding(self, super_seeding):
        """Set super seeding/initial seeding.

        Args:
            super_seeding (bool): Enable super seeding.
        """
        self.options['super_seeding'] = super_seeding
        self._set_handle_flags(
            flag=lt.torrent_flags.super_seeding,
            set_flag=super_seeding,
        )

    def set_stop_ratio(self, stop_ratio):
        """The seeding ratio to stop (or remove) the torrent at.

        Args:
            stop_ratio (float): The seeding ratio.
        """
        self.options['stop_ratio'] = stop_ratio

    def set_stop_at_ratio(self, stop_at_ratio):
        """Stop the torrent when it has reached stop_ratio.

        Args:
            stop_at_ratio (bool): Stop the torrent.
        """
        self.options['stop_at_ratio'] = stop_at_ratio

    def set_remove_at_ratio(self, remove_at_ratio):
        """Remove the torrent when it has reached the stop_ratio.

        Args:
            remove_at_ratio (bool): Remove the torrent.
        """
        self.options['remove_at_ratio'] = remove_at_ratio

    def set_move_completed(self, move_completed):
        """Set whether to move the torrent when downloading has finished.

        Args:
            move_completed (bool): Move the torrent.

        """
        self.options['move_completed'] = move_completed

    def set_move_completed_path(self, move_completed_path):
        """Set the path to move torrent to when downloading has finished.

        Args:
            move_completed_path (str): The move path.
        """
        self.options['move_completed_path'] = move_completed_path

    def set_file_priorities(self, file_priorities):
        """Sets the file priotities.

        Args:
            file_priorities (list of int): List of file priorities.
        """
        if not self.has_metadata:
            return

        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                'Setting %s file priorities to: %s', self.torrent_id, file_priorities
            )

        if file_priorities and len(file_priorities) == len(self.get_files()):
            self.handle.prioritize_files(file_priorities)
        else:
            log.debug('Unable to set new file priorities.')
            file_priorities = self.handle.get_file_priorities()

        if 0 in self.options['file_priorities']:
            # Previously marked a file 'skip' so check for any 0's now >0.
            for index, priority in enumerate(self.options['file_priorities']):
                if priority == 0 and file_priorities[index] > 0:
                    # Changed priority from skip to download so update state.
                    self.is_finished = False
                    self.update_state()
                    break

        # Store the priorities.
        self.options['file_priorities'] = file_priorities

        # Set the first/last priorities if needed.
        if self.options['prioritize_first_last_pieces']:
            self.set_prioritize_first_last_pieces(True)

    @deprecated
    def set_save_path(self, download_location):
        """Deprecated: Use set_download_location."""
        self.set_download_location(download_location)

    def set_download_location(self, download_location):
        """The location for downloading torrent data."""
        self.options['download_location'] = download_location

    def set_owner(self, account):
        """Sets the owner of this torrent.

        Args:
            account (str): The new owner account name.

        Notes:
            Only a user with admin level auth can change this value.

        """

        if self.rpcserver.get_session_auth_level() == AUTH_LEVEL_ADMIN:
            self.options['owner'] = account

    # End Options methods #

    def set_trackers(self, trackers=None):
        """Sets the trackers for this torrent.

        Args:
            trackers (list of dicts): A list of trackers.
        """
        if trackers is None:
            self.trackers = list(self.handle.trackers())
            self.tracker_host = None
            return

        if log.isEnabledFor(logging.DEBUG):
            log.debug('Setting trackers for %s: %s', self.torrent_id, trackers)

        tracker_list = []

        for tracker in trackers:
            new_entry = lt.announce_entry(str(tracker['url']))
            new_entry.tier = tracker['tier']
            tracker_list.append(new_entry)
        self.handle.replace_trackers(tracker_list)

        # Print out the trackers
        if log.isEnabledFor(logging.DEBUG):
            log.debug('Trackers set for %s:', self.torrent_id)
            for tracker in self.handle.trackers():
                log.debug(' [tier %s]: %s', tracker['tier'], tracker['url'])
        # Set the tracker list in the torrent object
        self.trackers = trackers
        if len(trackers) > 0:
            # Force a re-announce if there is at least 1 tracker
            self.force_reannounce()
        self.tracker_host = None

    def set_tracker_status(self, status):
        """Sets the tracker status.

        Args:
            status (str): The tracker status.

        Emits:
            TorrentTrackerStatusEvent upon tracker status change.

        """

        self.tracker_host = None

        if self.tracker_status != status:
            self.tracker_status = status
            component.get('EventManager').emit(
                TorrentTrackerStatusEvent(self.torrent_id, self.tracker_status)
            )

    def merge_trackers(self, torrent_info, trackers=None):
        """Merges new trackers into torrent"""
        log.info(
            'Adding any new trackers to torrent (%s) already in session...',
            self.torrent_id,
        )
        if not torrent_info:
            return
        # Don't merge trackers if either torrent has private flag set.
        if torrent_info.priv() or self.get_status(['private'])['private']:
            log.info('Adding trackers aborted: Torrent has private flag set.')
        else:
            if trackers is None:
                trackers = [
                    {'url': tracker.url, 'tier': tracker.tier}
                    for tracker in torrent_info.trackers()
                ]
            for tracker in trackers:
                self.handle.add_tracker(tracker)
            # Update torrent.trackers from libtorrent handle.
            self.set_trackers()

    def update_state(self):
        """Updates the state, based on libtorrent's torrent state"""
        status = self.get_lt_status()
        session_paused = component.get('Core').session.is_paused()
        old_state = self.state
        self.set_status_message()
        status_error = status.errc.message() if status.errc.value() else ''

        if self.forced_error:
            self.state = 'Error'
            self.set_status_message(self.forced_error.error_message)
        elif status_error:
            self.state = 'Error'
            # auto-manage status will be reverted upon resuming.
            self._set_handle_flags(
                flag=lt.torrent_flags.auto_managed,
                set_flag=False,
            )
            self.set_status_message(decode_bytes(status_error))
        elif status.moving_storage or self.copy_progress is not None:
            self.state = 'Moving'
        elif not session_paused and status.paused and status.auto_managed:
            self.state = 'Queued'
        elif session_paused or status.paused:
            self.state = 'Paused'
        else:
            self.state = LT_TORRENT_STATE_MAP.get(str(status.state), str(status.state))

        if self.state != old_state:
            component.get('EventManager').emit(
                TorrentStateChangedEvent(self.torrent_id, self.state)
            )

        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                'State from lt was: %s | Session is paused: %s\nTorrent state set from "%s" to "%s" (%s)',
                'error' if status_error else status.state,
                session_paused,
                old_state,
                self.state,
                self.torrent_id,
            )
            if self.forced_error:
                log.debug(
                    'Torrent Error state message: %s', self.forced_error.error_message
                )

    def set_status_message(self, message=None):
        """Sets the torrent status message.

        Calling method without a message will reset the message to 'OK'.

        Args:
            message (str, optional): The status message.

        """
        if not message:
            message = 'OK'
        self.statusmsg = message

    def force_error_state(self, message, restart_to_resume=True):
        """Forces the torrent into an error state.

        For setting an error state not covered by libtorrent.

        Args:
            message (str): The error status message.
            restart_to_resume (bool, optional): Prevent resuming clearing the error, only restarting
                session can resume.
        """
        status = self.get_lt_status()
        self._set_handle_flags(
            flag=lt.torrent_flags.auto_managed,
            set_flag=False,
        )
        self.forced_error = TorrentError(message, status.paused, restart_to_resume)
        if not status.paused:
            self.handle.pause()
        self.update_state()

    def clear_forced_error_state(self, update_state=True):
        if not self.forced_error:
            return

        if self.forced_error.restart_to_resume:
            log.error('Restart deluge to clear this torrent error')

        if not self.forced_error.was_paused and self.options['auto_managed']:
            self._set_handle_flags(
                flag=lt.torrent_flags.auto_managed,
                set_flag=True,
            )
        self.forced_error = None
        self.set_status_message('OK')
        if update_state:
            self.update_state()

    def get_eta(self):
        """Get the ETA for this torrent.

        Returns:
            int: The ETA in seconds.

        """
        status = self.status
        eta = 0
        if (
            self.is_finished
            and self.options['stop_at_ratio']
            and status.upload_payload_rate
        ):
            # We're a seed, so calculate the time to the 'stop_share_ratio'
            eta = (
                int(status.all_time_download * self.options['stop_ratio'])
                - status.all_time_upload
            ) // status.upload_payload_rate
        elif status.download_payload_rate:
            left = status.total_wanted - status.total_wanted_done
            if left > 0:
                eta = left // status.download_payload_rate

        # Limit to 1 year, avoid excessive values and prevent GTK int overflow.
        return eta if eta < 31557600 else -1

    def get_ratio(self):
        """Get the ratio of upload/download for this torrent.

        Returns:
            float: The ratio or -1.0 (for infinity).

        """
        if self.status.total_done > 0:
            return self.status.all_time_upload / self.status.total_done
        else:
            return -1.0

    def _get_file_storage(self, orig=False):
        """Return libtorrent file_storage (layout() on 2.1+, files()/orig_files() on 2.0)."""
        if hasattr(self.torrent_info, 'layout'):
            return self.torrent_info.layout()
        return self.torrent_info.orig_files() if orig else self.torrent_info.files()

    def _get_renamed_files(self):
        """Return libtorrent renamed_files mapping if handle is valid, else None."""
        if not self.handle.is_valid():
            return None
        try:
            return self.handle.get_renamed_files()
        except RuntimeError:
            return None

    def get_files(self):
        """Get the files this torrent contains.

        Returns:
            list of dict: The files.

        """
        if not self.has_metadata:
            return []

        files = self._get_file_storage()
        if hasattr(self.torrent_info, 'layout'):
            return convert_lt_files(files, self._get_renamed_files())
        return convert_lt_files(files)

    def get_orig_files(self):
        """Get the original filenames of files in this torrent.

        Returns:
            list of dict: The files with original filenames.

        """
        if not self.has_metadata:
            return []

        return convert_lt_files(self._get_file_storage(orig=True))

    def get_peers(self):
        """Get the peers for this torrent.

        A list of peers and various information about them.

        Returns:
            list of dict: The peers.

            The format for the peer dict::

                {
                    "client": str,
                    "country": str,
                    "down_speed": int,
                    "ip": str,
                    "progress": float,
                    "seed": bool,
                    "up_speed": int
                }
        """
        ret = []
        peers = self.handle.get_peer_info()

        for peer in peers:
            # We do not want to report peers that are half-connected
            if peer.flags & peer.connecting or peer.flags & peer.handshake:
                continue

            try:
                client = decode_bytes(peer.client)
            except UnicodeDecodeError:
                # libtorrent on Py3 can raise UnicodeDecodeError for peer_info.client
                client = 'unknown'

            try:
                geoip = component.get('Core').geoip_instance
                with _geoip_lock:
                    country = geoip.country_code_by_addr(peer.ip[0])
            except AttributeError:
                country = ''
            except Exception as ex:
                # Only ignore the IPv6 database error on IPv4-only GeoIP DBs
                if 'supports IPv4 addresses, not IPv6' in str(ex):
                    country = ''
                else:
                    raise
            else:
                try:
                    country = ''.join(
                        [char if char.isalpha() else ' ' for char in country]
                    )
                except TypeError:
                    country = ''

            ret.append(
                {
                    'client': client,
                    'country': country,
                    'down_speed': peer.payload_down_speed,
                    'ip': f'{peer.ip[0]}:{peer.ip[1]}',
                    'progress': peer.progress,
                    'seed': peer.flags & peer.seed,
                    'up_speed': peer.payload_up_speed,
                }
            )

        return ret

    def get_queue_position(self):
        """Get the torrents queue position

        Returns:
            int: queue position
        """
        return self.handle.queue_position()

    def get_file_priorities(self):
        """Return the file priorities"""
        if not self.handle.status().has_metadata:
            return []

        if not self.options['file_priorities']:
            # Ensure file_priorities option is populated.
            self.set_file_priorities([])

        return self.options['file_priorities']

    def get_file_progress(self):
        """Calculates the file progress as a percentage.

        Returns:
            list of floats: The file progress (0.0 -> 1.0), empty list if n/a.
        """
        if not self.has_metadata:
            return []

        files = self._get_file_storage()
        file_sizes = [files.file_size(i) for i in range(files.num_files())]
        try:
            file_progress = self.handle.file_progress()
        except Exception:
            # Handle libtorrent >=2.0.0,<=2.0.4 file_progress error
            file_progress = (0 for _ in file_sizes)

        return [
            progress / size if size else 0.0
            for progress, size in zip(file_progress, file_sizes)
        ]

    def get_tracker_host(self):
        """Get the hostname of the currently connected tracker.

        If no tracker is connected, it uses the 1st tracker.

        Returns:
            str: The tracker host
        """
        if self.tracker_host:
            return self.tracker_host

        tracker = self.status.current_tracker
        if not tracker and self.trackers:
            tracker = self.trackers[0]['url']

        if tracker:
            url = urlparse(tracker.replace('udp://', 'http://'))
            if hasattr(url, 'hostname'):
                host = url.hostname or 'DHT'
                # Check if hostname is an IP address and just return it if that's the case
                try:
                    socket.inet_aton(host)
                except OSError:
                    pass
                else:
                    # This is an IP address because an exception wasn't raised
                    return url.hostname

                parts = host.split('.')
                if len(parts) > 2:
                    if parts[-2] in ('co', 'com', 'net', 'org') or parts[-1] == 'uk':
                        host = '.'.join(parts[-3:])
                    else:
                        host = '.'.join(parts[-2:])
                self.tracker_host = host
                return host
        return ''

    def get_magnet_uri(self):
        """Returns a magnet URI for this torrent"""
        return lt.make_magnet_uri(self.handle)

    def get_name(self):
        """The name of the torrent (distinct from the filenames).

        Note:
            Can be manually set in options through `name` key. If the key is
            reset to empty string "" it will return the original torrent name.

        Returns:
            str: the name of the torrent.

        """
        if self.options['name']:
            return self.options['name']

        if self.has_metadata:
            # Use the top-level folder as torrent name.
            files = self._get_file_storage()
            renamed_files = (
                self._get_renamed_files()
                if hasattr(self.torrent_info, 'layout')
                else None
            )
            raw_path = (
                renamed_files.file_path(files, 0)
                if renamed_files is not None
                else files.file_path(0)
            )
            filename = decode_bytes(raw_path)
            name = filename.replace('\\', '/', 1).split('/', 1)[0]
        else:
            name = decode_bytes(self.handle.status().name)

        if not name:
            name = self.torrent_id

        return name

    def get_progress(self):
        """The progress of this torrent's current task.

        Returns:
            float: The progress percentage (0 to 100).

        """

        def get_size(files, path):
            """Returns total size of 'files' currently located in 'path'"""
            files = [os.path.join(path, f) for f in files]
            return sum(os.stat(f).st_size for f in files if os.path.exists(f))

        # Can run in a worker thread while the reactor thread clears this.
        copy_progress = self.copy_progress

        if self.state == 'Error':
            progress = 100.0
        elif self.state == 'Moving' and copy_progress is not None:
            progress = copy_progress.percent
        elif self.state == 'Moving':
            # Check if torrent has downloaded any data yet.
            if self.status.total_done:
                torrent_files = [f['path'] for f in self.get_files()]
                dest_path_size = get_size(torrent_files, self.moving_storage_dest_path)
                progress = dest_path_size / self.status.total_done * 100
            else:
                progress = 100.0
        else:
            progress = self.status.progress * 100

        return progress

    def get_time_since_transfer(self):
        """The time since either upload/download from peers"""
        time_since = (self.status.time_since_download, self.status.time_since_upload)
        try:
            return min(x for x in time_since if x != -1)
        except ValueError:
            return -1

    def get_status(
        self,
        keys,
        diff=False,
        update=False,
        all_keys=False,
        plugin_status=None,
        defer_slow=False,
        fetched=None,
        session_id=None,
    ):
        """Returns the status of the torrent based on the keys provided

        Args:
            keys (list of str): the keys to get the status on
            diff (bool): Will return a diff of the changes since the last
                call to get_status based on the session_id
            update (bool): If True the status will be updated from libtorrent
                if False, the cached values will be returned
            all_keys (bool): If True return all keys while ignoring the keys param
                if False, return only the requested keys
            plugin_status (dict): Status fields supplied by plugins. Merged in
                before the diff is taken so unchanged plugin values diff out.
            defer_slow (bool): Run the status functions that wait on libtorrent
                in a thread, returning a Deferred if any of the keys need one.
            fetched (dict): Values already fetched by fetch_slow_status.
            session_id (int, optional): The RPC session ID to diff against.
                Defaults to the current RPCServer session ID.

        Returns:
            dict or Deferred: a dictionary of the status keys and their values
        """
        if update:
            self.get_lt_status()

        if all_keys:
            keys = list(self.status_funcs)

        if diff and session_id is None:
            session_id = self.rpcserver.get_session_id()

        fetch = self.fetch_slow_status(keys) if defer_slow else None
        if fetch:
            return fetch.addCallback(
                self._build_status, keys, plugin_status, diff, session_id
            )
        return self._build_status(fetched or {}, keys, plugin_status, diff, session_id)

    def fetch_slow_status(self, keys, all_keys=False):
        """Run the status functions that wait on libtorrent in a thread.

        A fetch of the same keys already in flight is shared. Without that, a
        client polling faster than libtorrent answers would queue fetches
        without limit, since the reactor no longer blocks on them and so no
        longer holds the client back.

        Returns:
            Deferred: Fires with a dict of the fetched values, or None if none
                of the keys is slow.
        """
        if all_keys:
            keys = self.status_funcs
        slow_keys = [key for key in keys if key in SLOW_STATUS_KEYS]
        # While moving, progress stats every file at the destination.
        if 'progress' in keys and self.state == 'Moving':
            slow_keys.append('progress')
        if not slow_keys:
            return None

        keys = frozenset(slow_keys)
        waiter = Deferred()
        if keys in self._slow_status_waiters:
            self._slow_status_waiters[keys].append(waiter)
            return waiter
        self._slow_status_waiters[keys] = [waiter]

        def deliver(result):
            for waiter in self._slow_status_waiters.pop(keys):
                waiter.callback(result)

        maybeDeferred(self._run_slow_status, keys).addBoth(deliver)
        return waiter

    def _run_slow_status(self, keys):
        pool = component.get('TorrentManager').status_threadpool
        # A stopped pool drops work silently, which would leave every later
        # request for these keys waiting on a fetch that never returns.
        if pool is None or not pool.started:
            raise RuntimeError('Torrent status threadpool is not running')

        def fetch():
            # stop() still runs queued work, so drop it rather than hold up
            # shutdown until the backlog drains.
            if pool.joined:
                raise RuntimeError('Torrent status threadpool is stopping')
            return {key: self.status_funcs[key]() for key in keys}

        return threads.deferToThreadPool(reactor, pool, fetch)

    def _build_status(self, fetched, keys, plugin_status, diff, session_id):
        status_dict = {}

        for key in keys:
            if key in fetched:
                status_dict[key] = fetched[key]
            else:
                status_dict[key] = self.status_funcs[key]()

        if plugin_status:
            status_dict.update(plugin_status)

        if diff:
            if session_id is None:
                session_id = self.rpcserver.get_session_id()
            if session_id in self.prev_status:
                # We have a previous status dict, so lets make a diff
                status_diff = {}
                for key, value in status_dict.items():
                    if key in self.prev_status[session_id]:
                        if value != self.prev_status[session_id][key]:
                            status_diff[key] = value
                    else:
                        status_diff[key] = value

                self.prev_status[session_id].update(status_dict)
                return status_diff

            self.prev_status[session_id] = status_dict
            return status_dict

        return status_dict

    def get_lt_status(self) -> 'lt.torrent_status':
        """Get the torrent status fresh, not from cache.

        This should be used when a guaranteed fresh status is needed rather than
        `torrent.handle.status()` because it will update the cache as well.
        """
        self.status = self.handle.status()
        return self.status

    @property
    def status(self) -> 'lt.torrent_status':
        """Cached copy of the libtorrent status for this torrent.

        If it has not been updated within the last five seconds, it will be
        automatically refreshed.
        """
        if self._status_last_update < (time.time() - 5):
            self.status = self.handle.status()
        return self._status

    @status.setter
    def status(self, status: 'lt.torrent_status') -> None:
        """Updates the cached status.

        Args:
            status: a libtorrent torrent status
        """
        self._status = status
        self._status_last_update = time.time()

    def _create_status_funcs(self):
        """Creates the functions for getting torrent status"""
        self.status_funcs = {
            'active_time': lambda: self.status.active_time,
            'seeding_time': lambda: self.status.seeding_time,
            'finished_time': lambda: self.status.finished_time,
            'all_time_download': lambda: self.status.all_time_download,
            'storage_mode': lambda: self.status.storage_mode.name.split('_')[
                2
            ],  # sparse or allocate
            'distributed_copies': lambda: max(0.0, self.status.distributed_copies),
            'download_payload_rate': lambda: self.status.download_payload_rate,
            'file_priorities': self.get_file_priorities,
            'hash': lambda: self.torrent_id,
            'auto_managed': lambda: self.options['auto_managed'],
            'is_auto_managed': lambda: self.options['auto_managed'],
            'is_finished': lambda: self.is_finished,
            'max_connections': lambda: self.options['max_connections'],
            'max_download_speed': lambda: self.options['max_download_speed'],
            'max_upload_slots': lambda: self.options['max_upload_slots'],
            'max_upload_speed': lambda: self.options['max_upload_speed'],
            'message': lambda: self.statusmsg,
            'move_on_completed_path': lambda: self.options[
                'move_completed_path'
            ],  # Deprecated: move_completed_path
            'move_on_completed': lambda: self.options[
                'move_completed'
            ],  # Deprecated: Use move_completed
            'move_completed_path': lambda: self.options['move_completed_path'],
            'move_completed': lambda: self.options['move_completed'],
            'next_announce': lambda: self.status.next_announce.seconds,
            'num_peers': lambda: self.status.num_peers - self.status.num_seeds,
            'num_seeds': lambda: self.status.num_seeds,
            'owner': lambda: self.options['owner'],
            'paused': lambda: self.status.paused,
            'prioritize_first_last': lambda: self.options[
                'prioritize_first_last_pieces'
            ],
            # Deprecated: Use prioritize_first_last_pieces
            'prioritize_first_last_pieces': lambda: self.options[
                'prioritize_first_last_pieces'
            ],
            'sequential_download': lambda: self.options['sequential_download'],
            'progress': self.get_progress,
            'shared': lambda: self.options['shared'],
            'remove_at_ratio': lambda: self.options['remove_at_ratio'],
            'save_path': lambda: self.options[
                'download_location'
            ],  # Deprecated: Use download_location
            'download_location': lambda: self.options['download_location'],
            'seeds_peers_ratio': lambda: (
                -1.0
                if self.status.num_incomplete == 0
                # Use -1.0 to signify infinity
                else (self.status.num_complete / self.status.num_incomplete)
            ),
            'seed_rank': lambda: self.status.seed_rank,
            'state': lambda: self.state,
            'stop_at_ratio': lambda: self.options['stop_at_ratio'],
            'stop_ratio': lambda: self.options['stop_ratio'],
            'time_added': lambda: self.status.added_time,
            'total_done': lambda: self.status.total_done,
            'total_payload_download': lambda: self.status.total_payload_download,
            'total_payload_upload': lambda: self.status.total_payload_upload,
            'total_peers': lambda: self.status.num_incomplete,
            'total_seeds': lambda: self.status.num_complete,
            'total_uploaded': lambda: self.status.all_time_upload,
            'total_wanted': lambda: self.status.total_wanted,
            'total_remaining': lambda: (
                self.status.total_wanted - self.status.total_wanted_done
            ),
            'tracker': lambda: self.status.current_tracker,
            'tracker_host': self.get_tracker_host,
            'trackers': lambda: self.trackers,
            'tracker_status': lambda: self.tracker_status,
            'upload_payload_rate': lambda: self.status.upload_payload_rate,
            'comment': lambda: (
                decode_bytes(self.torrent_info.comment()) if self.has_metadata else ''
            ),
            'creator': lambda: (
                decode_bytes(self.torrent_info.creator()) if self.has_metadata else ''
            ),
            'num_files': lambda: (
                self.torrent_info.num_files() if self.has_metadata else 0
            ),
            'num_pieces': lambda: (
                self.torrent_info.num_pieces() if self.has_metadata else 0
            ),
            'piece_length': lambda: (
                self.torrent_info.piece_length() if self.has_metadata else 0
            ),
            'private': lambda: self.torrent_info.priv() if self.has_metadata else False,
            'total_size': lambda: (
                self.torrent_info.total_size() if self.has_metadata else 0
            ),
            'eta': self.get_eta,
            'file_progress': self.get_file_progress,
            'files': self.get_files,
            'orig_files': self.get_orig_files,
            'is_seed': lambda: self.status.is_seeding,
            'peers': self.get_peers,
            'queue': lambda: self.status.queue_position,
            'ratio': self.get_ratio,
            'completed_time': lambda: self.status.completed_time,
            'last_seen_complete': lambda: self.status.last_seen_complete,
            'name': self.get_name,
            'pieces': self._get_pieces_info,
            'seed_mode': lambda: self.status.seed_mode,
            'super_seeding': lambda: self.status.super_seeding,
            'time_since_download': lambda: self.status.time_since_download,
            'time_since_upload': lambda: self.status.time_since_upload,
            'time_since_transfer': self.get_time_since_transfer,
        }

    def pause(self):
        """Pause this torrent.

        Returns:
            bool: True is successful, otherwise False.

        """
        # Turn off auto-management so the torrent will not be unpaused by lt queueing
        self._set_handle_flags(
            flag=lt.torrent_flags.auto_managed,
            set_flag=False,
        )
        if self.state == 'Error':
            log.debug('Unable to pause torrent while in Error state')
        elif self.status.paused:
            # This torrent was probably paused due to being auto managed by lt
            # Since we turned auto_managed off, we should update the state which should
            # show it as 'Paused'.  We need to emit a torrent_paused signal because
            # the torrent_paused alert from libtorrent will not be generated.
            self.update_state()
            component.get('EventManager').emit(
                TorrentStateChangedEvent(self.torrent_id, 'Paused')
            )
        else:
            try:
                self.handle.pause()
            except RuntimeError as ex:
                log.debug('Unable to pause torrent: %s', ex)

    def resume(self):
        """Resumes this torrent."""
        if self.status.paused and self.status.auto_managed:
            log.debug('Resume not possible for auto-managed torrent!')
        elif self.forced_error and self.forced_error.was_paused:
            log.debug(
                'Resume skipped for forced_error torrent as it was originally paused.'
            )
        elif (
            self.status.is_finished
            and self.options['stop_at_ratio']
            and self.get_ratio() >= self.options['stop_ratio']
        ):
            log.debug('Resume skipped for torrent as it has reached "stop_seed_ratio".')
        else:
            # Check if torrent was originally being auto-managed.
            if self.options['auto_managed']:
                self._set_handle_flags(
                    flag=lt.torrent_flags.auto_managed,
                    set_flag=True,
                )
            try:
                self.handle.resume()
            except RuntimeError as ex:
                log.debug('Unable to resume torrent: %s', ex)

        # Clear torrent error state.
        if self.forced_error and not self.forced_error.restart_to_resume:
            self.clear_forced_error_state()
        elif self.state == 'Error' and not self.forced_error:
            self.handle.clear_error()

    def connect_peer(self, peer_ip, peer_port):
        """Manually add a peer to the torrent

        Args:
            peer_ip (str) : Peer IP Address
            peer_port (int): Peer Port

        Returns:
            bool: True is successful, otherwise False
        """
        try:
            self.handle.connect_peer((peer_ip, int(peer_port)), 0)
        except (RuntimeError, ValueError) as ex:
            log.debug('Unable to connect to peer: %s', ex)
            return False
        return True

    def set_ssl_certificate(
        self,
        certificate_path: str,
        private_key_path: str,
        dh_params_path: str,
        password: str = '',
    ):
        """add a peer to the torrent

        Args:
            certificate_path(str) : Path to the PEM-encoded x509 certificate
            private_key_path(str) : Path to the PEM-encoded private key
            dh_params_path(str) : Path to the PEM-encoded Diffie-Hellman parameter
            password(str) : (Optional) password used to decrypt the private key

        Returns:
            bool: True is successful, otherwise False
        """
        try:
            self.handle.set_ssl_certificate(
                certificate_path, private_key_path, dh_params_path, password
            )
        except RuntimeError as ex:
            log.error('Unable to set ssl certificate from file: %s', ex)
            return False
        return True

    def set_ssl_certificate_buffer(
        self,
        certificate: str,
        private_key: str,
        dh_params: str,
    ):
        """add a peer to the torrent

        Args:
            certificate(str) : PEM-encoded content of the x509 certificate
            private_key(str) : PEM-encoded content of the private key
            dh_params(str) : PEM-encoded content of the Diffie-Hellman parameters

        Returns:
            bool: True is successful, otherwise False
        """
        try:
            self.handle.set_ssl_certificate_buffer(certificate, private_key, dh_params)
        except RuntimeError as ex:
            log.error('Unable to set ssl certificate from buffer: %s', ex)
            return False
        return True

    def move_storage(self, dest):
        """Move a torrent's storage location

        Args:
            dest (str): The destination folder for the torrent data

        Returns:
            bool: True if successful, otherwise False

        """
        dest = decode_bytes(dest)

        if not os.path.exists(dest):
            try:
                os.makedirs(dest)
            except OSError as ex:
                log.error(
                    'Could not move storage for torrent %s since %s does '
                    'not exist and could not create the directory: %s',
                    self.torrent_id,
                    dest,
                    ex,
                )
                return False

        if self.copy_progress is not None or self._moved_files:
            log.warning('Torrent %s is already being moved', self.torrent_id)
            return False

        if self._can_copy_move():
            self._copy_move_storage(dest)
        elif not self._lt_move_storage(dest):
            return False
        self.moving_storage_dest_path = dest
        self.update_state()
        return True

    def _lt_move_storage(self, dest):
        """Have libtorrent move the data, returns True if it accepted the request."""
        try:
            # lt needs utf8 byte-string. Otherwise if wstrings enabled, unicode string.
            # Keyword argument flags=2 (dont_replace) dont overwrite target files but delete source.
            try:
                self.handle.move_storage(dest.encode('utf8'), flags=2)
            except TypeError:
                self.handle.move_storage(dest, flags=2)
        except RuntimeError as ex:
            log.error('Error calling libtorrent move_storage: %s', ex)
            return False
        return True

    def _can_copy_move(self):
        """Whether Deluge may copy the data itself instead of libtorrent.

        Whether the destination really is on another volume is decided in a
        thread to avoid blocking on network filesystems here. Uses the cached
        status and Deluge's own record of file priorities, as synchronous
        libtorrent calls can block the reactor while the network thread is busy.
        """
        if (
            not hasattr(lt.move_flags_t, 'reset_save_path_unchecked')
            or not self.has_metadata
        ):
            return False

        # The copy is verified with v1 piece hashes. Without info_hashes()
        # libtorrent is too old for any other kind.
        info_hashes = getattr(self.torrent_info, 'info_hashes', None)
        if info_hashes and not info_hashes().has_v1():
            return False

        status = self.status
        if not status.is_seeding or status.moving_storage:
            return False

        # libtorrent keeps the pieces of skipped files in a part file and
        # recreates symlinks, so leave torrents with those to it. Pad files are
        # always skipped and never on disk.
        file_storage = self._get_file_storage()
        priorities = self.options['file_priorities']
        for index in range(file_storage.num_files()):
            flags = file_storage.file_flags(index)
            if flags & lt.file_flags_t.flag_symlink:
                return False
            if (
                index < len(priorities)
                and priorities[index] == 0
                and not flags & lt.file_flags_t.flag_pad_file
            ):
                return False
        return True

    def _copy_move_storage(self, dest):
        """Move the data to another volume by copy, verify and delete.

        On the same volume, or when a part file exists, libtorrent moves the
        data. Otherwise the files are copied in a thread, then read back and
        checked against the torrent's v1 piece hashes. Only then is libtorrent
        pointed at the copy, and the source deleted once it confirms that, see
        :meth:`on_storage_moved`. Files already at the destination are kept,
        like libtorrent's ``dont_replace``, and verified as well.

        One copy runs at a time, including its verification, so that they do
        not compete for the same disk or share.
        """
        progress = filecopy.CopyProgress()
        self.copy_progress = progress
        created = []

        def check_cancelled():
            if progress.cancelled or not self._is_in_session():
                raise filecopy.CopyCancelled()

        def needs_copy():
            source = decode_bytes(self.handle.status().save_path)
            part_file = os.path.join(source, f'.{self.torrent_id}.parts')
            return not os.path.exists(part_file) and not filecopy.is_same_device(
                source, dest
            )

        def copy_and_verify():
            # Synchronous libtorrent calls, so not done on the reactor thread.
            source = decode_bytes(self.handle.status().save_path)
            torrent_files = self.get_files()
            file_storage = self._get_file_storage()
            piece_hashes = [
                self.torrent_info.hash_for_piece(index)
                for index in range(self.torrent_info.num_pieces())
            ]

            log.info('Copying torrent %s from %s to %s', self.torrent_id, source, dest)
            pairs = []
            verify_entries = []
            for f in sorted(torrent_files, key=lambda f: f['offset']):
                if file_storage.file_flags(f['index']) & lt.file_flags_t.flag_pad_file:
                    verify_entries.append((None, f['size']))
                    continue
                src = filecopy.join_path(source, f['path'])
                dst = filecopy.join_path(dest, f['path'])
                if f['size']:
                    verify_entries.append((dst, f['size']))
                if os.path.lexists(dst):
                    continue
                if os.path.isfile(src):
                    pairs.append((src, dst))
                elif f['size']:
                    raise FileNotFoundError(f'Missing source file: {src}')

            progress.total = sum(os.stat(src).st_size for src, _ in pairs)
            progress.total += sum(size for path, size in verify_entries if path)
            try:
                filecopy.copy_files(pairs, progress=progress, created=created)
                log.info('Verifying torrent %s at %s', self.torrent_id, dest)
                bad_piece = filecopy.verify_pieces(
                    verify_entries,
                    self.torrent_info.piece_length(),
                    piece_hashes,
                    progress,
                )
                if bad_piece is not None:
                    raise OSError(
                        f'copied data failed verification (piece {bad_piece})'
                    )
                if self.get_files() != torrent_files:
                    raise OSError('files were renamed during the move')
            except BaseException:
                filecopy.remove_files(created)
                raise
            return _MovedFiles(source, [src for src, _ in pairs], created)

        def switch(moved):
            """Point libtorrent at the verified copy."""
            try:
                check_cancelled()
                self._moved_files = moved
                self.handle.move_storage(
                    dest, flags=lt.move_flags_t.reset_save_path_unchecked
                )
            except (filecopy.CopyCancelled, RuntimeError):
                self._moved_files = None
                # Done before the next copy starts, which might share files.
                d = threads.deferToThread(filecopy.remove_files, created)
                failure = Failure()
                return d.addCallback(lambda _: failure)
            log.info('Verified torrent %s at %s', self.torrent_id, dest)

        def copy():
            check_cancelled()
            d = self._flush_cache()
            d.addCallback(lambda _: check_cancelled())
            d.addCallback(lambda _: threads.deferToThread(copy_and_verify))
            d.addCallback(switch)
            return d

        def start(is_copy):
            check_cancelled()
            if is_copy:
                # Releases the lock however the copy ends.
                return _move_lock.run(copy)
            if not self._lt_move_storage(dest):
                raise OSError('libtorrent refused to move storage')

        def on_finished(result):
            self.copy_progress = None
            if not self._is_in_session():
                log.info('Torrent %s was removed while moving', self.torrent_id)
                return
            if not isinstance(result, Failure):
                self.update_state()
                return
            if result.check(filecopy.CopyCancelled):
                log.info('Cancelled moving torrent %s', self.torrent_id)
                self.update_state()
            else:
                message = result.getErrorMessage()
                log.error(
                    'Failed to move torrent %s to %s: %s',
                    self.torrent_id,
                    dest,
                    message,
                )
                self.force_error_state(f'Failed to move download folder: {message}')
            component.get('TorrentManager').on_move_storage_failed(self.torrent_id)

        d = threads.deferToThread(needs_copy)
        d.addCallback(start)
        d.addBoth(on_finished)
        d.addErrback(lambda f: log.error('Error moving storage: %s', f.getTraceback()))
        return d

    def _flush_cache(self):
        """Have libtorrent write this torrent's data out to its files.

        A torrent is finished once its pieces pass the hash check, which can be
        before they are on disk, so its files must not be read until then.

        Returns:
            Deferred: Fires once the data is on disk. It also fires on timeout
                as verification catches anything that is still missing.
        """
        d = self._cache_flushed = Deferred()
        d.addTimeout(
            CACHE_FLUSH_TIMEOUT,
            reactor,
            onTimeoutCancel=lambda *_: log.warning(
                'Timed out flushing torrent %s to disk', self.torrent_id
            ),
        )
        try:
            self.handle.flush_cache()
        except RuntimeError:
            self._cache_flushed = None
            d.errback()
        return d

    def on_cache_flushed(self):
        """libtorrent has written this torrent's data to disk."""
        flushed, self._cache_flushed = self._cache_flushed, None
        if flushed and not flushed.called:
            flushed.callback(None)

    def _is_in_session(self):
        return component.get('TorrentManager').torrents.get(self.torrent_id) is self

    def cancel_copy_move(self):
        """Abort a copy-move that has not completed, keeping the source files.

        Returns:
            _MovedFiles or None: Set if libtorrent was already told to use the
                copy, which leaves the source files behind.
        """
        if self.copy_progress is not None:
            self.copy_progress.cancel()
            # A removed torrent will not report back that it was flushed. Done
            # later so that a removal is complete by then.
            reactor.callLater(0, self.on_cache_flushed)
        moved, self._moved_files = self._moved_files, None
        return moved

    def on_storage_move_failed(self):
        """libtorrent could not switch to the copied data, keep the source."""
        moved, self._moved_files = self._moved_files, None
        if moved:
            threads.deferToThread(filecopy.remove_files, moved.created)

    def _has_all_files(self, folder):
        """Whether all data files are in folder. Blocks, so use in a thread."""
        file_storage = self._get_file_storage()
        for f in self.get_files():
            if (
                not f['size']
                or file_storage.file_flags(f['index']) & lt.file_flags_t.flag_pad_file
            ):
                continue
            try:
                stat = os.stat(filecopy.join_path(folder, f['path']))
            except OSError:
                return False
            if stat.st_size != f['size']:
                return False
        return True

    def on_storage_moved(self):
        """libtorrent switched to the copied data, so delete the source."""
        moved = self._moved_files
        if not moved or self._removing_source:
            return None
        self._removing_source = True
        dest = self.options['download_location']

        def remove_source(saved):
            """Returns whether the torrent has to go back to the source."""
            if not saved:
                log.warning(
                    'Keeping %s as the new location was not saved', moved.source
                )
                return False
            # A rename just before the switch was applied to the source files,
            # so the copy lacks the new name. One after it is still completing.
            for _ in range(5):
                if self._has_all_files(dest):
                    log.info('Removing moved source files of %s', self.torrent_id)
                    filecopy.remove_moved_files(moved.sources, moved.source)
                    return False
                time.sleep(0.5)
            return self._has_all_files(moved.source)

        def on_removed(go_back):
            if not self._is_in_session():
                return
            if go_back:
                log.error(
                    'Torrent %s was renamed while moving, going back to %s',
                    self.torrent_id,
                    moved.source,
                )
                self.handle.move_storage(
                    moved.source, flags=lt.move_flags_t.reset_save_path_unchecked
                )
                self.force_error_state(
                    'Failed to move download folder: files were renamed during the move'
                )

        def on_finished(result):
            self._moved_files = None
            self._removing_source = False
            if isinstance(result, Failure):
                log.error('Error removing moved files: %s', result.getErrorMessage())

        # Record the new location first, or a crash could leave the saved state
        # pointing at files that are gone.
        d = ensureDeferred(component.get('TorrentManager').save_state_now())
        d.addCallback(lambda saved: threads.deferToThread(remove_source, saved))
        d.addCallback(on_removed)
        d.addBoth(on_finished)
        return d

    def save_resume_data(self, flush_disk_cache=False):
        """Signals libtorrent to build resume data for this torrent.

        Args:
            flush_disk_cache (bool): Avoids potential issue with file timestamps
                and is only needed when stopping the session.

        Returns:
            None: The response with resume data is returned in a libtorrent save_resume_data_alert.

        """
        if log.isEnabledFor(logging.DEBUG):
            log.debug('Requesting save_resume_data for torrent: %s', self.torrent_id)
        flags = lt.save_resume_flags_t.flush_disk_cache if flush_disk_cache else 0
        # Don't generate fastresume data if torrent is in a Deluge Error state.
        if self.forced_error:
            component.get('TorrentManager').waiting_on_resume_data[
                self.torrent_id
            ].errback(UserWarning('Skipped creating resume_data while in Error state'))
        else:
            self.handle.save_resume_data(flags)

    def write_torrentfile(self, filedump=None):
        """Writes the torrent file to the state dir and optional 'copy of' dir.

        Args:
            filedump (str, optional): bencoded filedump of a torrent file.

        """

        def write_file(filepath, filedump):
            """Write out the torrent file"""
            log.debug('Writing torrent file to: %s', filepath)
            try:
                with open(filepath, 'wb') as save_file:
                    save_file.write(filedump)
            except OSError as ex:
                log.error('Unable to save torrent file to: %s', ex)

        filepath = os.path.join(get_config_dir(), 'state', self.torrent_id + '.torrent')

        if filedump is None:
            if hasattr(lt, 'write_torrent_file'):
                atp = lt.add_torrent_params()
                atp.ti = self.torrent_info
                filedump = lt.bencode(lt.write_torrent_file(atp))
            else:
                lt_ct = lt.create_torrent(self.torrent_info)
                filedump = lt.bencode(lt_ct.generate())

        write_file(filepath, filedump)

        # If the user has requested a copy of the torrent be saved elsewhere we need to do that.
        if self.config['copy_torrent_file']:
            if not self.filename:
                self.filename = self.get_name() + '.torrent'
            filepath = os.path.join(self.config['torrentfiles_location'], self.filename)
            write_file(filepath, filedump)

    def delete_torrentfile(self, delete_copies=False):
        """Deletes the .torrent file in the state directory in config"""
        torrent_files = [
            os.path.join(get_config_dir(), 'state', self.torrent_id + '.torrent')
        ]
        if delete_copies and self.filename:
            torrent_files.append(
                os.path.join(self.config['torrentfiles_location'], self.filename)
            )

        for torrent_file in torrent_files:
            log.debug('Deleting torrent file: %s', torrent_file)
            try:
                os.remove(torrent_file)
            except OSError as ex:
                log.warning('Unable to delete the torrent file: %s', ex)

    def force_reannounce(self):
        """Force a tracker reannounce"""
        try:
            self.handle.force_reannounce()
        except RuntimeError as ex:
            log.debug('Unable to force reannounce: %s', ex)
            return False
        return True

    def scrape_tracker(self):
        """Scrape the tracker

        A scrape request queries the tracker for statistics such as total
        number of incomplete peers, complete peers, number of downloads etc.
        """
        try:
            self.handle.scrape_tracker()
        except RuntimeError as ex:
            log.debug('Unable to scrape tracker: %s', ex)
            return False
        return True

    def force_recheck(self):
        """Forces a recheck of the torrent's pieces"""
        if self.forced_error:
            self.forcing_recheck_paused = self.forced_error.was_paused
            self.clear_forced_error_state(update_state=False)
        else:
            self.forcing_recheck_paused = self.status.paused

        try:
            self.handle.force_recheck()
            self.handle.resume()
            self.forcing_recheck = True
        except RuntimeError as ex:
            log.debug('Unable to force recheck: %s', ex)
            self.forcing_recheck = False
        return self.forcing_recheck

    def rename_files(self, filenames):
        """Renames files in the torrent.

        Args:
            filenames (list): A list of (index, filename) pairs.
        """
        for index, filename in filenames:
            # Make sure filename is a sanitized unicode string.
            filename = sanitize_filepath(decode_bytes(filename))
            self.handle.rename_file(index, filename)

    def rename_folder(self, folder, new_folder):
        """Renames a folder within a torrent.

        This basically does a file rename on all of the folders children.

        Args:
            folder (str): The original folder name
            new_folder (str): The new folder name

        Returns:
            twisted.internet.defer.Deferred: A deferred which fires when the rename is complete
        """
        log.debug('Attempting to rename folder: %s to %s', folder, new_folder)

        # Empty string means remove the dir and move its content to the parent
        if len(new_folder) > 0:
            new_folder = sanitize_filepath(new_folder, folder=True)

        def on_file_rename_complete(dummy_result, wait_dict, index):
            """File rename complete"""
            wait_dict.pop(index, None)

        wait_on_folder = {}
        self.waiting_on_folder_rename.append(wait_on_folder)
        for _file in self.get_files():
            if _file['path'].startswith(folder):
                # Keep track of filerenames we're waiting on
                wait_on_folder[_file['index']] = Deferred().addBoth(
                    on_file_rename_complete, wait_on_folder, _file['index']
                )
                new_path = _file['path'].replace(folder, new_folder, 1)
                self.handle.rename_file(_file['index'], new_path)

        def on_folder_rename_complete(dummy_result, torrent, folder, new_folder):
            """Folder rename complete"""
            component.get('EventManager').emit(
                TorrentFolderRenamedEvent(torrent.torrent_id, folder, new_folder)
            )
            # Empty folders are removed after libtorrent folder renames
            self.remove_empty_folders(folder)
            torrent.waiting_on_folder_rename = [
                _dir for _dir in torrent.waiting_on_folder_rename if _dir
            ]
            component.get('TorrentManager').save_resume_data((self.torrent_id,))

        d = DeferredList(list(wait_on_folder.values()))
        d.addBoth(on_folder_rename_complete, self, folder, new_folder)
        return d

    def remove_empty_folders(self, folder):
        """Recursively removes folders but only if they are empty.

        This cleans up after libtorrent folder renames.

        Args:
            folder (str): The folder to recursively check
        """
        # Removes leading slashes that can cause join to ignore download_location
        download_location = self.options['download_location']
        folder_full_path = os.path.normpath(
            os.path.join(download_location, folder.lstrip('\\/'))
        )

        try:
            if not os.listdir(folder_full_path):
                os.removedirs(folder_full_path)
                log.debug('Removed Empty Folder %s', folder_full_path)
            else:
                for root, dirs, dummy_files in os.walk(folder_full_path, topdown=False):
                    for name in dirs:
                        try:
                            os.removedirs(os.path.join(root, name))
                            log.debug(
                                'Removed Empty Folder %s', os.path.join(root, name)
                            )
                        except OSError as ex:
                            log.debug(ex)

        except OSError as ex:
            log.debug('Cannot Remove Folder: %s', ex)

    def cleanup_prev_status(self):
        """Checks the validity of the keys in the prev_status dict.

        If the key is no longer valid, the dict will be deleted.
        """
        # Dict will be modified so iterate over generated list
        for key in list(self.prev_status):
            if not self.rpcserver.is_session_valid(key):
                del self.prev_status[key]

    def _get_pieces_info(self):
        """Get the pieces for this torrent."""
        if not self.has_metadata or self.status.is_seeding:
            pieces = None
        else:
            pieces = []
            for piece, avail_piece in zip(
                self.status.pieces, self.handle.piece_availability()
            ):
                if piece:
                    # Completed.
                    pieces.append(3)
                elif avail_piece:
                    # Available, just not downloaded nor being downloaded.
                    pieces.append(1)
                else:
                    # Missing, no known peer with piece, or not asked for yet.
                    pieces.append(0)

            for peer_info in self.handle.get_peer_info():
                if peer_info.downloading_piece_index >= 0:
                    # Being downloaded from peer.
                    pieces[peer_info.downloading_piece_index] = 2

        return pieces
