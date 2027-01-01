#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import itertools
import os
import threading
import time
from base64 import b64encode
from unittest import mock
from unittest.mock import AsyncMock

import pytest
from twisted.internet import defer, reactor
from twisted.internet.task import deferLater
from twisted.python import threadable
from twisted.python.threadpool import ThreadPool

import deluge.component as component
import deluge.core.torrent
import deluge.tests.common as common
from deluge._libtorrent import lt
from deluge.common import VersionSplit, utf8_encode_structure
from deluge.conftest import BaseTestCase
from deluge.core import filecopy
from deluge.core.core import Core
from deluge.core.rpcserver import RPCServer
from deluge.core.torrent import Torrent
from deluge.core.torrentmanager import TorrentManager, TorrentState


class TestTorrent(BaseTestCase):
    def setup_config(self):
        core_config = deluge.config.Config(
            'core.conf',
            defaults=deluge.core.preferencesmanager.DEFAULT_PREFS,
            config_dir=self.config_dir,
        )
        core_config.save()

    def set_up(self):
        self.setup_config()
        self.rpcserver = RPCServer(listen=False)
        self.core = Core()
        self.core.config.config['lsd'] = False
        self.core.config.config['new_release_check'] = False
        self.session = self.core.session
        self.torrent = None
        return component.start()

    def tear_down(self):
        def on_shutdown(result):
            del self.rpcserver
            del self.core

        return component.shutdown().addCallback(on_shutdown)

    def print_priority_list(self, priorities):
        tmp = ''
        for i, p in enumerate(priorities):
            if i % 100 == 0:
                print(tmp)
                tmp = ''
            tmp += '%s' % p
        print(tmp)

    def assert_state(self, torrent, state):
        """Assert torrent state matches expected state"""
        torrent.update_state()
        assert torrent.state == state

    def assert_state_wait(self, torrent, expected, timeout=5, interval=0.1):
        """Assert state but retry with timeout e.g. Allow for async lt alerts"""
        start = time.time()

        while time.time() - start < timeout:
            torrent.update_state()
            time.sleep(interval)
            if torrent.state == expected:
                break
        else:
            assert torrent.state == expected

    def get_torrent_atp(self, filename):
        filename = common.get_test_data_file(filename)
        if hasattr(lt, 'load_torrent_file'):
            atp = lt.load_torrent_file(filename)
        else:
            atp = lt.add_torrent_params()
            with open(filename, 'rb') as _file:
                atp.ti = lt.torrent_info(lt.bdecode(_file.read()))
        atp.save_path = os.getcwd()
        atp.storage_mode = lt.storage_mode_t.storage_mode_sparse
        atp.flags = (
            lt.torrent_flags.auto_managed
            | lt.torrent_flags.duplicate_is_error & ~lt.torrent_flags.paused
        )
        return atp

    async def test_set_file_priorities(self):
        if getattr(lt, 'file_prio_alert', None):
            # Libtorrent 2.0.3 and later has a file_prio_alert
            prios_set = defer.Deferred()
            prios_set.addTimeout(1.5, reactor)
            component.get('AlertManager').register_handler(
                'file_prio_alert', lambda a: prios_set.callback(True)
            )
        else:
            # On older libtorrent, we just wait a while
            prios_set = deferLater(reactor, 0.8)

        atp = self.get_torrent_atp('dir_with_6_files.torrent')
        handle = self.session.add_torrent(atp)
        torrent = Torrent(handle, {})

        result = torrent.get_file_priorities()
        assert all(x == 4 for x in result)

        new_priorities = [3, 1, 2, 0, 5, 6, 7]
        torrent.set_file_priorities(new_priorities)
        assert torrent.get_file_priorities() == new_priorities

        # Test with handle.piece_priorities as handle.file_priorities async
        # updates and will return old value. Also need to remove a priority
        # value as one file is much smaller than piece size so doesn't show.
        await prios_set  # Delay to wait for alert from lt
        piece_prio = handle.get_piece_priorities()
        result = all(p in piece_prio for p in [3, 2, 0, 5, 6, 7])
        assert result

    @pytest.mark.flaky(reruns=3, reruns_delay=2)
    def test_set_prioritize_first_last_pieces(self):
        piece_indexes = [
            0,
            1,
            50,
            51,
            52,
            110,
            111,
            112,
            113,
            200,
            201,
            202,
            212,
            213,
            214,
            215,
            216,
            217,
            457,
            458,
            459,
            460,
            461,
            462,
        ]
        self.run_test_set_prioritize_first_last_pieces(
            'dir_with_6_files.torrent', piece_indexes
        )

    def run_test_set_prioritize_first_last_pieces(
        self, torrent_file, prioritized_piece_indexes
    ):
        atp = self.get_torrent_atp(torrent_file)
        handle = self.session.add_torrent(atp)

        self.torrent = Torrent(handle, {})
        priorities_original = handle.get_piece_priorities()
        self.torrent.set_prioritize_first_last_pieces(True)
        priorities = handle.get_piece_priorities()

        # The length of the list of new priorites is the same as the original
        assert len(priorities_original) == len(priorities)

        # Test the priority of all the pieces against the calculated indexes.
        for idx, priority in enumerate(priorities):
            if idx in prioritized_piece_indexes:
                assert priorities[idx] == 7
            else:
                assert priorities[idx] == 4

        # self.print_priority_list(priorities)

    def test_set_prioritize_first_last_pieces_false(self):
        atp = self.get_torrent_atp('dir_with_6_files.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        # First set some pieces prioritized
        self.torrent.set_prioritize_first_last_pieces(True)
        # Reset pirorities
        self.torrent.set_prioritize_first_last_pieces(False)
        priorities = handle.get_piece_priorities()

        # Test the priority of the prioritized pieces
        for i in priorities:
            assert priorities[i] == 4

        # self.print_priority_list(priorities)

    def wait_for_file_prio_alert(self):
        prios_set = defer.Deferred()
        prios_set.addTimeout(1.5, reactor)
        component.get('AlertManager').register_handler(
            'file_prio_alert', lambda a: prios_set.called or prios_set.callback(True)
        )
        return prios_set

    @pytest.mark.skipif(
        not hasattr(lt, 'file_prio_alert'),
        reason='libtorrent before 2.0.3 has no file_prio_alert',
    )
    async def test_set_file_priorities_with_prioritize_first_last_pieces(self):
        prios_set = self.wait_for_file_prio_alert()
        atp = self.get_torrent_atp('dir_with_6_files.torrent')
        handle = self.session.add_torrent(atp)
        options = {
            # Only the third file is wanted, which is in pieces 0 to 51.
            'file_priorities': [0, 0, 4, 0, 0, 0, 0],
            'prioritize_first_last_pieces': True,
        }
        torrent = Torrent(handle, options)
        self.core.torrentmanager.torrents[torrent.torrent_id] = torrent

        # The piece priorities are reset by lt when the file priorities are set.
        await prios_set
        expected = [7] * 2 + [4] * 48 + [7] * 2 + [0] * 411
        assert handle.get_piece_priorities() == expected

    @pytest.mark.skipif(
        not hasattr(lt, 'file_prio_alert'),
        reason='libtorrent before 2.0.3 has no file_prio_alert',
    )
    async def test_set_prioritize_first_last_pieces_ignores_old_priorities(self):
        file_priorities = [0, 0, 4, 0, 0, 0, 0]
        prios_set = self.wait_for_file_prio_alert()
        atp = self.get_torrent_atp('dir_with_6_files.torrent')
        handle = self.session.add_torrent(atp)
        handle.prioritize_files(file_priorities)
        await prios_set
        # As left in the resume data when the skipped files were not respected.
        handle.prioritize_pieces([4] * 463)

        options = {
            'file_priorities': file_priorities,
            'prioritize_first_last_pieces': True,
        }
        self.torrent = Torrent(handle, options)
        expected = [7] * 2 + [4] * 48 + [7] * 2 + [0] * 411
        assert handle.get_piece_priorities() == expected

    def test_torrent_error_data_missing(self):
        if VersionSplit(lt.__version__) > VersionSplit('2.0.7.0'):
            pytest.xfail('Test not working as expected after lt 2.0.7')
        options = {'seed_mode': True}
        filename = common.get_test_data_file('test_torrent.file.torrent')
        with open(filename, 'rb') as _file:
            filedump = b64encode(_file.read())
        torrent_id = self.core.add_torrent_file(filename, filedump, options)
        torrent = self.core.torrentmanager.torrents[torrent_id]

        # Inital check will fail and return to download state
        self.assert_state_wait(torrent, 'Downloading')

        # Force an error by reading (non-existant) piece from disk
        torrent.handle.read_piece(0)
        self.assert_state_wait(torrent, 'Error')

    def test_torrent_error_resume_original_state(self):
        if VersionSplit(lt.__version__) > VersionSplit('2.0.7.0'):
            pytest.xfail('Test not working as expected after lt 2.0.7')
        options = {'seed_mode': True, 'add_paused': True}
        filename = common.get_test_data_file('test_torrent.file.torrent')
        with open(filename, 'rb') as _file:
            filedump = b64encode(_file.read())
        torrent_id = self.core.add_torrent_file(filename, filedump, options)
        torrent = self.core.torrentmanager.torrents[torrent_id]

        orig_state = 'Paused'
        self.assert_state(torrent, orig_state)

        # Force an error by reading (non-existant) piece from disk
        torrent.handle.read_piece(0)
        self.assert_state_wait(torrent, 'Error')

        # Clear error and verify returned to original state
        torrent.force_recheck()

    def test_torrent_error_resume_data_unaltered(self):
        if VersionSplit(lt.__version__) >= VersionSplit('1.2.0.0'):
            pytest.xfail('Test not working as expected on lt 1.2 or greater')

        resume_data = {
            'active_time': 13399,
            'num_incomplete': 16777215,
            'announce_to_lsd': 1,
            'seed_mode': 0,
            'pieces': '\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01',
            'paused': 0,
            'seeding_time': 13399,
            'last_scrape': 13399,
            'info-hash': '-\xc5\xd0\xe7\x1af\xfeid\x9ad\r9\xcb\x00\xa2YpIs',
            'max_uploads': 16777215,
            'max_connections': 16777215,
            'num_downloaders': 16777215,
            'total_downloaded': 0,
            'file-format': 'libtorrent resume file',
            'peers6': '',
            'added_time': 1411826665,
            'banned_peers6': '',
            'file_priority': [1],
            'last_seen_complete': 0,
            'total_uploaded': 0,
            'piece_priority': '\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01',
            'file-version': 1,
            'announce_to_dht': 1,
            'auto_managed': 1,
            'upload_rate_limit': 0,
            'completed_time': 1411826665,
            'allocation': 'sparse',
            'blocks per piece': 2,
            'download_rate_limit': 0,
            'libtorrent-version': '0.16.17.0',
            'banned_peers': '',
            'num_seeds': 16777215,
            'sequential_download': 0,
            'announce_to_trackers': 1,
            'peers': '\n\x00\x02\x0f=\xc6SC\x17]\xd8}\x7f\x00\x00\x01=\xc6',
            'finished_time': 13399,
            'last_upload': 13399,
            'trackers': [[]],
            'super_seeding': 0,
            'file sizes': [[512000, 1411826586]],
            'last_download': 13399,
        }
        torrent_state = TorrentState(
            torrent_id='2dc5d0e71a66fe69649a640d39cb00a259704973',
            filename='test_torrent.file.torrent',
            name='',
            save_path='/home/ubuntu/Downloads',
            file_priorities=[1],
            is_finished=True,
        )

        filename = common.get_test_data_file('test_torrent.file.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        resume_data = utf8_encode_structure(resume_data)
        torrent_id = self.core.torrentmanager.add(
            state=torrent_state, filedump=filedump, resume_data=lt.bencode(resume_data)
        )
        torrent = self.core.torrentmanager.torrents[torrent_id]

        def assert_resume_data():
            self.assert_state(torrent, 'Error')
            tm_resume_data = lt.bdecode(
                self.core.torrentmanager.resume_data[torrent.torrent_id]
            )
            assert tm_resume_data == resume_data

        return deferLater(reactor, 0.5, assert_resume_data)

    def test_get_eta_seeding(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        assert self.torrent.get_eta() == 0
        self.torrent.status = mock.MagicMock()

        self.torrent.status.upload_payload_rate = 5000
        self.torrent.status.download_payload_rate = 0
        self.torrent.status.all_time_download = 10000
        self.torrent.status.all_time_upload = 500
        self.torrent.is_finished = True
        self.torrent.options = {'stop_at_ratio': False}
        # Test finished and uploading but no stop_at_ratio set.
        assert self.torrent.get_eta() == 0

        self.torrent.options = {'stop_at_ratio': True, 'stop_ratio': 1.5}
        result = self.torrent.get_eta()
        assert result == 2
        assert isinstance(result, int)

    def test_get_eta_downloading(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        assert self.torrent.get_eta() == 0

        self.torrent.status = mock.MagicMock()
        self.torrent.status.download_payload_rate = 50
        self.torrent.status.total_wanted = 10000
        self.torrent.status.total_wanted_done = 5000

        result = self.torrent.get_eta()
        assert result == 100
        assert isinstance(result, int)

    def test_get_name_unicode(self):
        """Test retrieving a unicode torrent name from libtorrent."""
        atp = self.get_torrent_atp('unicode_file.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        assert self.torrent.get_name() == 'সুকুমার রায়.txt'

    def _record_thread(self, torrent, key, value, release=None):
        """Replace a status function with one recording if it ran on the reactor."""
        calls = []

        def status_func():
            calls.append(threadable.isInIOThread())
            if release:
                release.wait(5)
            return value

        torrent.status_funcs[key] = status_func
        return calls

    async def test_get_status_runs_slow_keys_off_reactor(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        calls = self._record_thread(torrent, 'peers', ['peer'])

        result = torrent.get_status(['peers', 'name'], defer_slow=True)

        assert isinstance(result, defer.Deferred)
        status = await result
        assert status == {'peers': ['peer'], 'name': torrent.get_name()}
        assert calls == [False]

    def test_get_status_fast_keys_stay_synchronous(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        calls = self._record_thread(torrent, 'peers', ['peer'])

        assert torrent.get_status(['name'], defer_slow=True) == {
            'name': torrent.get_name()
        }
        # Without defer_slow, in-process callers keep a plain dict.
        assert torrent.get_status(['peers']) == {'peers': ['peer']}
        assert calls == [True]

    async def test_get_status_shares_slow_fetch_in_flight(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        release = threading.Event()
        calls = self._record_thread(torrent, 'peers', ['peer'], release)

        first = torrent.get_status(['peers'], defer_slow=True)
        second = torrent.get_status(['peers'], defer_slow=True)
        release.set()

        assert (
            await first.addTimeout(5, reactor)
            == await second.addTimeout(5, reactor)
            == {'peers': ['peer']}
        )
        assert len(calls) == 1
        # Once delivered, the next request fetches afresh.
        await torrent.get_status(['peers'], defer_slow=True).addTimeout(5, reactor)
        assert len(calls) == 2

    async def test_get_status_shared_fetch_failure_reaches_every_request(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        release = threading.Event()

        def get_peers():
            release.wait(5)
            raise ValueError('boom')

        torrent.status_funcs['peers'] = get_peers
        first = torrent.get_status(['peers'], defer_slow=True)
        second = torrent.get_status(['peers'], defer_slow=True)
        release.set()

        for result in (first, second):
            with pytest.raises(ValueError):
                await result.addTimeout(5, reactor)
        assert torrent._slow_status_waiters == {}

    async def test_get_status_queued_fetch_dropped_when_pool_stops(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        pool = ThreadPool(0, 1)
        pool.start()
        running_started = threading.Event()

        def get_peers():
            running_started.set()
            # Hold the only thread until stop() has begun.
            for _ in range(500):
                if pool.joined:
                    break
                time.sleep(0.01)
            return []

        torrent.status_funcs['peers'] = get_peers
        pieces_calls = self._record_thread(torrent, 'pieces', [])

        tm = component.get('TorrentManager')
        with mock.patch.object(tm, 'status_threadpool', pool):
            running = torrent.get_status(['peers'], defer_slow=True)
            queued = torrent.get_status(['pieces'], defer_slow=True)
            assert running_started.wait(5)
            pool.stop()

        assert await running.addTimeout(5, reactor) == {'peers': []}
        with pytest.raises(RuntimeError):
            await queued.addTimeout(5, reactor)
        assert pieces_calls == []

    async def test_get_status_progress_off_reactor_only_while_moving(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        calls = self._record_thread(torrent, 'progress', 50.0)

        assert torrent.get_status(['progress'], defer_slow=True) == {'progress': 50.0}
        torrent.state = 'Moving'
        result = torrent.get_status(['progress'], defer_slow=True)

        assert isinstance(result, defer.Deferred)
        assert await result == {'progress': 50.0}
        assert calls == [True, False]

    async def test_get_status_slow_fetch_fails_while_pool_stopped(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        self._record_thread(torrent, 'peers', ['peer'])
        stopped_pool = ThreadPool(0, 1)

        tm = component.get('TorrentManager')
        with mock.patch.object(tm, 'status_threadpool', stopped_pool):
            with pytest.raises(RuntimeError):
                await torrent.get_status(['peers'], defer_slow=True).addTimeout(
                    5, reactor
                )

        assert torrent._slow_status_waiters == {}
        status = torrent.get_status(['peers'], defer_slow=True)
        assert await status.addTimeout(5, reactor) == {'peers': ['peer']}

    async def test_get_status_diffs_against_requesting_session(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        torrent = Torrent(self.session.add_torrent(atp), {})
        self._record_thread(torrent, 'peers', ['peer'])
        self.rpcserver.factory.session_id = 1

        result = torrent.get_status(['peers'], diff=True, defer_slow=True)
        # Another session's call is dispatched before the fetch returns.
        self.rpcserver.factory.session_id = 2
        await result

        assert list(torrent.prev_status) == [1]

    def test_rename_unicode(self):
        """Test renaming file/folders with unicode filenames."""
        atp = self.get_torrent_atp('unicode_filenames.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        # Ignore TorrentManager method call
        TorrentManager.save_resume_data = AsyncMock()

        result = self.torrent.rename_folder('unicode_filenames', 'Горбачёв')
        assert isinstance(result, defer.DeferredList)

        result = self.torrent.rename_files([[0, 'new_рбачёв']])
        assert result is None

    def test_connect_peer_port(self):
        """Test to ensure port is int for libtorrent"""
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        handle = self.session.add_torrent(atp)
        self.torrent = Torrent(handle, {})
        assert not self.torrent.connect_peer('127.0.0.1', 'text')
        assert self.torrent.connect_peer('127.0.0.1', '1234')

    def test_status_cache(self):
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        handle = self.session.add_torrent(atp)
        mock_time = mock.Mock(return_value=time.time())
        with mock.patch('time.time', mock_time):
            torrent = Torrent(handle, {})
            counter = itertools.count()
            handle.status = mock.Mock(side_effect=counter.__next__)
            first_status = torrent.get_lt_status()
            assert first_status == 0, 'sanity check'
            assert first_status == torrent.status, 'cached status should be used'
            assert torrent.get_lt_status() == 1, 'status should update'
            assert torrent.status == 1
            # Advance time and verify cache expires and updates
            mock_time.return_value += 10
            assert torrent.status == 2

    def test_get_status_diff_merges_prev_status(self):
        """Interleaved diff requests for different keys must not clobber prev_status."""
        atp = self.get_torrent_atp('test_torrent.file.torrent')
        handle = self.session.add_torrent(atp)
        torrent = Torrent(handle, {})

        # First diff request for ['name'] records 'name' in prev_status
        first = torrent.get_status(['name'], diff=True)
        assert 'name' in first

        # Second diff request for ['state'] should merge into prev_status, not replace it
        second = torrent.get_status(['state'], diff=True)
        assert 'state' in second

        # Third diff request for ['name'] with no change must return an empty diff
        third = torrent.get_status(['name'], diff=True)
        assert third == {}


class TestCopyMoveStorage(BaseTestCase):
    """Moving a finished torrent to another volume by copy, verify and delete."""

    def set_up(self):
        deluge.config.Config(
            'core.conf',
            defaults=deluge.core.preferencesmanager.DEFAULT_PREFS,
            config_dir=self.config_dir,
        ).save()
        self.rpcserver = RPCServer(listen=False)
        self.core = Core()
        self.core.config.config['lsd'] = False
        self.core.config.config['new_release_check'] = False
        self.src = os.path.join(self.config_dir, 'src')
        self.dst = os.path.join(self.config_dir, 'dst')
        self.content = self.make_data('data')
        return component.start()

    def make_data(self, folder):
        content = {}
        for name, size in (('a.bin', 300_000), ('sub/b.bin', 70_000)):
            path = os.path.join(self.src, folder, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            content[name] = os.urandom(size)
            with open(path, 'wb') as _file:
                _file.write(content[name])
        return content

    def tear_down(self):
        return component.shutdown()

    async def wait_for(self, condition, timeout=15):
        start = time.time()
        while not condition():
            if time.time() - start > timeout:
                raise AssertionError('Timed out waiting for condition')
            await deferLater(reactor, 0.1)

    def other_volume(self):
        return mock.patch.object(filecopy, 'is_same_device', return_value=False)

    def exists(self, root, folder='data'):
        return os.path.exists(os.path.join(root, folder, 'a.bin'))

    async def add_seeding_torrent(self, folder='data', flags=0):
        file_storage = lt.file_storage()
        lt.add_files(file_storage, os.path.join(self.src, folder))
        creator = lt.create_torrent(file_storage, 16384, flags=flags)
        lt.set_piece_hashes(creator, self.src)
        filedump = b64encode(lt.bencode(creator.generate()))
        torrent_id = self.core.add_torrent_file(
            f'{folder}.torrent', filedump, {'download_location': self.src}
        )
        torrent = self.core.torrentmanager.torrents[torrent_id]
        await self.wait_for(lambda: torrent.get_lt_status().is_seeding)
        return torrent

    async def test_copy_move_verifies_then_removes_source(self):
        torrent = await self.add_seeding_torrent()
        with mock.patch(
            'deluge.core.filecopy.is_same_device', return_value=False
        ) as same_device:
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: not os.path.exists(os.path.join(self.src, 'data'))
            )
        assert same_device.called
        assert torrent.options['download_location'] == os.path.normpath(self.dst)
        for name, data in self.content.items():
            with open(os.path.join(self.dst, 'data', name), 'rb') as _file:
                assert _file.read() == data
        assert not os.path.exists(os.path.join(self.src, 'data'))
        assert torrent.get_lt_status().is_seeding

    async def test_copy_move_corrupt_copy_keeps_source(self):
        torrent = await self.add_seeding_torrent()

        def corrupt_copy(src, tmp, progress, block_size):
            with open(tmp, 'wb') as _file:
                _file.write(b'\0' * os.path.getsize(src))

        with (
            mock.patch('deluge.core.filecopy.is_same_device', return_value=False),
            mock.patch('deluge.core.filecopy._copy_once', corrupt_copy),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: torrent.state == 'Error')

        # Caught before libtorrent was pointed at the copy, which is removed.
        assert torrent.options['download_location'] == self.src
        assert not os.path.exists(os.path.join(self.dst, 'data', 'a.bin'))
        assert 'failed verification' in torrent.get_status(['message'])['message']
        for name, data in self.content.items():
            with open(os.path.join(self.src, 'data', name), 'rb') as _file:
                assert _file.read() == data

    async def test_copy_move_waits_for_data_on_disk(self):
        torrent = await self.add_seeding_torrent()
        with (
            self.other_volume(),
            mock.patch.object(
                filecopy, 'copy_files', side_effect=filecopy.copy_files
            ) as copied,
            mock.patch.object(Torrent, 'on_cache_flushed') as flushed,
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: flushed.called)
            await deferLater(reactor, 0.3)
            assert not copied.called
            assert torrent.state == 'Moving'

            torrent._cache_flushed.callback(None)
            await self.wait_for(lambda: not self.exists(self.src))
        assert copied.called

    async def test_remove_while_waiting_for_disk_frees_next_move(self):
        self.make_data('data2')
        first = await self.add_seeding_torrent('data')
        second = await self.add_seeding_torrent('data2')
        flush = Torrent.on_cache_flushed
        ignored = []
        removing = []

        def ignore_first_alert(torrent):
            if torrent is first and not removing:
                ignored.append(torrent)
                return
            flush(torrent)

        manager = self.core.torrentmanager
        with (
            mock.patch('deluge.core.filecopy.is_same_device', return_value=False),
            mock.patch.object(Torrent, 'on_cache_flushed', ignore_first_alert),
            mock.patch.object(
                manager,
                'on_move_storage_failed',
                side_effect=manager.on_move_storage_failed,
            ) as failed,
        ):
            assert first.move_storage(self.dst)
            assert second.move_storage(self.dst)
            await self.wait_for(lambda: ignored)
            removing.append(first)
            self.core.torrentmanager.remove(first.torrent_id)
            await self.wait_for(
                lambda: not os.path.exists(os.path.join(self.src, 'data2', 'a.bin'))
            )
        assert os.path.exists(os.path.join(self.src, 'data', 'a.bin'))
        assert not failed.called

    async def test_copy_move_renamed_file(self):
        torrent = await self.add_seeding_torrent()
        index = next(
            f['index'] for f in torrent.get_files() if f['path'].endswith('a.bin')
        )
        torrent.rename_files([(index, 'data/renamed.bin')])
        await self.wait_for(
            lambda: 'data/renamed.bin' in [f['path'] for f in torrent.get_files()]
        )
        with mock.patch('deluge.core.filecopy.is_same_device', return_value=False):
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: (
                    torrent.state == 'Error'
                    or not os.path.exists(os.path.join(self.src, 'data', 'renamed.bin'))
                )
            )
        with open(os.path.join(self.dst, 'data', 'renamed.bin'), 'rb') as _file:
            assert _file.read() == self.content['a.bin']
        assert torrent.get_lt_status().is_seeding

    async def test_copy_move_renamed_during_copy_keeps_source(self):
        torrent = await self.add_seeding_torrent()
        copy_files = filecopy.copy_files

        def rename_during_copy(*args, **kwargs):
            result = copy_files(*args, **kwargs)
            before = torrent.get_files()
            torrent.rename_files([(before[0]['index'], 'data/renamed.bin')])
            end = time.time() + 5
            while torrent.get_files() == before and time.time() < end:
                time.sleep(0.05)
            return result

        with (
            mock.patch('deluge.core.filecopy.is_same_device', return_value=False),
            mock.patch('deluge.core.filecopy.copy_files', rename_during_copy),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: torrent.state == 'Error')
        assert 'renamed' in torrent.get_status(['message'])['message']
        assert torrent.options['download_location'] == self.src
        assert os.path.exists(os.path.join(self.src, 'data', 'renamed.bin'))
        assert not any(files for _, _, files in os.walk(self.dst))

    async def test_torrents_left_to_libtorrent(self):
        """Without v1 hashes, or with symlinks, libtorrent moves the data."""
        torrent = await self.add_seeding_torrent(flags=lt.create_torrent.v2_only)
        with (
            self.other_volume(),
            mock.patch.object(filecopy, 'copy_files') as copied,
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: self.exists(self.dst))
            await self.wait_for(
                lambda: torrent.options['download_location'] == self.dst
            )
        assert not copied.called

        self.make_data('data2')
        torrent = await self.add_seeding_torrent('data2')
        assert torrent._can_copy_move()
        storage = mock.Mock()
        storage.num_files.return_value = 1
        storage.file_flags.return_value = lt.file_flags_t.flag_symlink
        with mock.patch.object(torrent, '_get_file_storage', return_value=storage):
            assert not torrent._can_copy_move()

    async def test_same_volume_move_skips_queue(self):
        self.make_data('data2')
        copying = await self.add_seeding_torrent('data')
        renaming = await self.add_seeding_torrent('data2')
        started, release = threading.Event(), threading.Event()
        copy_files = filecopy.copy_files

        def slow_copy(*args, **kwargs):
            started.set()
            release.wait(10)
            return copy_files(*args, **kwargs)

        other = os.path.join(self.config_dir, 'other')
        with (
            mock.patch.object(
                filecopy, 'is_same_device', lambda source, dest: dest == other
            ),
            mock.patch.object(filecopy, 'copy_files', slow_copy),
        ):
            try:
                assert copying.move_storage(self.dst)
                await self.wait_for(started.is_set)
                assert renaming.move_storage(other)
                await self.wait_for(lambda: self.exists(other, 'data2'), timeout=5)
                assert not release.is_set()
            finally:
                release.set()
            await self.wait_for(lambda: not self.exists(self.src))

    async def test_remove_during_volume_check_frees_next_move(self):
        self.make_data('data2')
        first = await self.add_seeding_torrent('data')
        second = await self.add_seeding_torrent('data2')
        checking, release = threading.Event(), threading.Event()

        def slow_check(source, dest):
            if not checking.is_set():
                checking.set()
                release.wait(10)
                return True
            return False

        with mock.patch.object(filecopy, 'is_same_device', slow_check):
            assert first.move_storage(self.dst)
            await self.wait_for(checking.is_set)
            self.core.torrentmanager.remove(first.torrent_id)
            release.set()
            assert second.move_storage(self.dst)
            await self.wait_for(lambda: not self.exists(self.src, 'data2'))
        assert self.exists(self.src, 'data')
        assert not deluge.core.torrent._move_lock.locked

    async def test_second_move_after_libtorrent_took_over(self):
        torrent = await self.add_seeding_torrent()
        other = os.path.join(self.config_dir, 'other')
        assert torrent.move_storage(self.dst)
        await self.wait_for(lambda: torrent.copy_progress is None)
        assert torrent.move_storage(other)
        await self.wait_for(lambda: torrent.options['download_location'] == other)
        assert self.exists(other)
        assert torrent.state != 'Error'

    async def test_copy_move_without_empty_source_file(self):
        empty = os.path.join(self.src, 'data', 'empty.txt')
        open(empty, 'wb').close()
        torrent = await self.add_seeding_torrent()
        os.remove(empty)
        with self.other_volume():
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: torrent.state == 'Error' or not self.exists(self.src)
            )
        assert torrent.state != 'Error'
        assert self.exists(self.dst)

    async def test_copy_move_long_path(self):
        torrent = await self.add_seeding_torrent()
        long_dst = os.path.join(self.dst, *['n' * 60] * 4)
        os.makedirs(filecopy.join_path(long_dst, ''))
        with self.other_volume(), mock.patch('os.path.exists', return_value=True):
            assert torrent.move_storage(long_dst)
        with self.other_volume():
            await self.wait_for(
                lambda: torrent.state == 'Error' or not self.exists(self.src)
            )
        assert torrent.state != 'Error'
        with open(filecopy.join_path(long_dst, 'data/a.bin'), 'rb') as _file:
            assert _file.read() == self.content['a.bin']

    def index_of(self, torrent, name):
        return next(f['index'] for f in torrent.get_files() if f['path'].endswith(name))

    async def test_rename_before_switch_keeps_source(self):
        torrent = await self.add_seeding_torrent()
        index = self.index_of(torrent, 'a.bin')
        cleared = mock.Mock(wraps=filecopy.CopyProgress().cancel)
        is_in_session = Torrent._is_in_session
        renamed = os.path.join(self.src, 'data', 'renamed.bin')

        def rename_first(torrent_):
            # Called between the last check of the copy and the switch.
            if os.path.exists(os.path.join(self.dst, 'data', 'sub', 'b.bin')):
                if not cleared.called:
                    cleared()
                    torrent.handle.rename_file(index, 'data/renamed.bin')
                    end = time.time() + 5
                    while not os.path.exists(renamed) and time.time() < end:
                        time.sleep(0.02)
            return is_in_session(torrent_)

        with (
            self.other_volume(),
            mock.patch.object(Torrent, '_is_in_session', rename_first),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: torrent.state == 'Error')
        await self.wait_for(lambda: torrent.options['download_location'] == self.src)
        with open(renamed, 'rb') as _file:
            assert _file.read() == self.content['a.bin']
        await self.wait_for(lambda: torrent.get_lt_status().progress == 1)

    async def test_rename_after_switch_completes_move(self):
        """Such as from a script that renames finished torrents."""
        torrent = await self.add_seeding_torrent()
        index = self.index_of(torrent, 'a.bin')
        save_state_now = self.core.torrentmanager.save_state_now

        async def rename_then_save():
            torrent.rename_files([(index, 'data/renamed.bin')])
            return await save_state_now()

        with (
            self.other_volume(),
            mock.patch.object(
                self.core.torrentmanager, 'save_state_now', rename_then_save
            ),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: torrent.state == 'Error' or not self.exists(self.src)
            )
        assert torrent.state != 'Error'
        with open(os.path.join(self.dst, 'data', 'renamed.bin'), 'rb') as _file:
            assert _file.read() == self.content['a.bin']

    async def test_saves_new_location_after_running_save(self):
        torrent = await self.add_seeding_torrent()
        manager = self.core.torrentmanager
        create_state = manager.create_state
        saving, release = threading.Event(), threading.Event()
        saved = []

        def slow_first_save():
            state = create_state()
            saved.append((state.torrents[0].save_path, self.exists(self.src)))
            if not saving.is_set():
                saving.set()
                release.wait(10)
            return state

        with (
            self.other_volume(),
            mock.patch.object(manager, 'create_state', slow_first_save),
        ):
            await self.wait_for(lambda: not manager.is_saving_state)
            manager.save_state()
            await self.wait_for(saving.is_set)
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: torrent.options['download_location'] == self.dst
            )
            await deferLater(reactor, 0.3)
            assert self.exists(self.src)
            release.set()
            await self.wait_for(lambda: not self.exists(self.src))
        assert saved[0][0] == self.src
        assert (self.dst, True) in saved

    async def test_keeps_source_if_state_not_saved(self):
        torrent = await self.add_seeding_torrent()
        with (
            self.other_volume(),
            mock.patch('deluge.core.torrentmanager.pickle.dump', side_effect=OSError),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: torrent.options['download_location'] == self.dst
            )
            await self.wait_for(lambda: not torrent._moved_files)
        assert self.exists(self.src)
        assert self.exists(self.dst)

    async def test_no_second_move_until_source_removed(self):
        torrent = await self.add_seeding_torrent()
        release = threading.Event()
        remove = filecopy.remove_moved_files

        def slow_remove(*args):
            release.wait(10)
            remove(*args)

        with (
            self.other_volume(),
            mock.patch.object(filecopy, 'remove_moved_files', slow_remove),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(
                lambda: torrent.options['download_location'] == self.dst
            )
            assert not torrent.move_storage(self.src)
            release.set()
            await self.wait_for(lambda: not torrent._moved_files)
            assert torrent.move_storage(self.src)
            await self.wait_for(lambda: not self.exists(self.dst))
        assert self.exists(self.src)

    async def test_can_copy_move_without_info_hashes(self):
        """As in some libtorrent 1.2 releases."""
        torrent = await self.add_seeding_torrent()
        torrent.torrent_info = mock.Mock(spec=['layout'], wraps=torrent.torrent_info)
        with mock.patch.object(
            torrent, '_get_file_storage', return_value=mock.Mock(num_files=lambda: 0)
        ):
            assert torrent._can_copy_move()

    async def test_saves_state_before_deleting_source(self):
        torrent = await self.add_seeding_torrent()
        saved = []
        create_state = self.core.torrentmanager.create_state

        def record_state():
            state = create_state()
            saved.append((state.torrents[0].save_path, self.exists(self.src)))
            return state

        with (
            self.other_volume(),
            mock.patch.object(self.core.torrentmanager, 'create_state', record_state),
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: not self.exists(self.src))
        assert (self.dst, True) in saved

    async def test_remove_with_data_after_switch(self):
        torrent = await self.add_seeding_torrent()
        with (
            self.other_volume(),
            mock.patch.object(Torrent, 'on_storage_moved') as moved,
        ):
            assert torrent.move_storage(self.dst)
            await self.wait_for(lambda: moved.called)
            self.core.torrentmanager.remove(torrent.torrent_id, remove_data=True)
            await self.wait_for(
                lambda: (
                    not os.path.exists(os.path.join(self.src, 'data'))
                    and not self.exists(self.dst)
                )
            )

    async def test_copy_moves_do_not_overlap(self):
        self.make_data('data2')
        first = await self.add_seeding_torrent('data')
        second = await self.add_seeding_torrent('data2')
        events = []
        copy_files = filecopy.copy_files
        verify_pieces = filecopy.verify_pieces

        def name_of(path):
            return 'data2' if 'data2' in path else 'data'

        def record_copy(pairs, **kwargs):
            events.append(('copy', name_of(pairs[0][1])))
            time.sleep(0.2)
            return copy_files(pairs, **kwargs)

        def record_verify(entries, *args, **kwargs):
            events.append(('verify-start', name_of(entries[0][0])))
            time.sleep(0.2)
            result = verify_pieces(entries, *args, **kwargs)
            events.append(('verify-end', name_of(entries[0][0])))
            return result

        with (
            mock.patch('deluge.core.filecopy.is_same_device', return_value=False),
            mock.patch('deluge.core.filecopy.copy_files', record_copy),
            mock.patch('deluge.core.filecopy.verify_pieces', record_verify),
        ):
            assert first.move_storage(self.dst)
            assert second.move_storage(self.dst)
            await self.wait_for(lambda: len(events) == 6)

        # Either can be first, as both check for another volume before queueing.
        order = [events[0][1], events[3][1]]
        assert sorted(order) == ['data', 'data2']
        assert events == [
            (event, name)
            for name in order
            for event in ('copy', 'verify-start', 'verify-end')
        ]
