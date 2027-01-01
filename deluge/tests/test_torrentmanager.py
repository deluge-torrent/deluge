#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import os
import shutil
import threading
import time
import warnings
from base64 import b64encode
from unittest import mock

import pytest
import pytest_twisted
from twisted.internet import reactor, task
from twisted.python import threadable

from deluge import component
from deluge.bencode import bencode
from deluge.conftest import BaseTestCase
from deluge.core import torrentmanager
from deluge.core.core import Core
from deluge.core.rpcserver import RPCServer
from deluge.error import InvalidTorrentError

from . import common

warnings.filterwarnings('ignore', category=RuntimeWarning)
warnings.resetwarnings()


class TestTorrentmanager(BaseTestCase):
    def set_up(self):
        self.rpcserver = RPCServer(listen=False)
        self.core = Core()
        self.core.config.config['lsd'] = False
        self.clock = task.Clock()
        self.tm = self.core.torrentmanager
        self.tm.callLater = self.clock.callLater
        self.tm.clock = self.clock
        return component.start()

    def tear_down(self):
        def on_shutdown(result):
            del self.rpcserver
            del self.core

        return component.shutdown().addCallback(on_shutdown)

    @pytest_twisted.inlineCallbacks
    def test_remove_torrent(self):
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        torrent_id = yield self.core.add_torrent_file_async(
            filename, b64encode(filedump), {}
        )
        assert self.tm.remove(torrent_id, False)

    @pytest_twisted.inlineCallbacks
    def test_remove_magnet(self):
        """Test remove magnet before received metadata and delete_copies is True"""
        magnet = 'magnet:?xt=urn:btih:ab570cdd5a17ea1b61e970bb72047de141bce173'
        options = {}
        self.core.config.config['copy_torrent_file'] = True
        self.core.config.config['del_copy_torrent_file'] = True
        torrent_id = yield self.core.add_torrent_magnet(magnet, options)
        assert self.tm.remove(torrent_id, False)

    async def test_prefetch_metadata(self):
        from deluge._libtorrent import lt

        with open(common.get_test_data_file('test.torrent'), 'rb') as _file:
            t_info = lt.torrent_info(lt.bdecode(_file.read()))
        mock_alert = mock.MagicMock()
        mock_alert.handle.info_hash = mock.MagicMock(
            return_value='ab570cdd5a17ea1b61e970bb72047de141bce173'
        )
        mock_alert.handle.get_torrent_info = mock.MagicMock(return_value=t_info)

        magnet = 'magnet:?xt=urn:btih:ab570cdd5a17ea1b61e970bb72047de141bce173'
        d = self.tm.prefetch_metadata(magnet, 30)
        # Make sure to use calllater, because the above prefetch call won't
        # actually start running until we await it.
        reactor.callLater(0, self.tm.on_alert_metadata_received, mock_alert)

        expected = (
            'ab570cdd5a17ea1b61e970bb72047de141bce173',
            b64encode(
                bencode(
                    {
                        b'piece length': 32768,
                        b'sha1': (
                            b'2\xce\xb6\xa8"\xd7\xf0\xd4\xbf\xdc^K\xba\x1bh'
                            b'\x9d\xc5\xb7\xac\xdd'
                        ),
                        b'name': b'azcvsupdater_2.6.2.jar',
                        b'private': 0,
                        b'pieces': (
                            b"\xdb\x04B\x05\xc3'\xdab\xb8su97\xa9u"
                            b'\xca<w\\\x1ef\xd4\x9b\x16\xa9}\xc0\x9f:\xfd'
                            b'\x97qv\x83\xa2"\xef\x9d7\x0by!\rl\xe5v\xb7'
                            b'\x18{\xf7/"P\xe9\x8d\x01D\x9e8\xbd\x16\xe3'
                            b'\xfb-\x9d\xaa\xbcM\x11\xba\x92\xfc\x13F\xf0'
                            b'\x1c\x86x+\xc8\xd0S\xa9\x90`\xa1\xe4\x82\xe8'
                            b'\xfc\x08\xf7\xe3\xe5\xf6\x85\x1c%\xe7%\n\xed'
                            b'\xc0\x1f\xa1;\x9a\xea\xcf\x90\x0c/F>\xdf\xdagA'
                            b'\xc42|\xda\x82\xf5\xa6b\xa1\xb8#\x80wI\xd8f'
                            b'\xf8\xbd\xacW\xab\xc3s\xe0\xbbw\xf2K\xbe\xee'
                            b'\xa8rG\xe1W\xe8\xb7\xc2i\xf3\xd8\xaf\x9d\xdc'
                            b'\xd0#\xf4\xc1\x12u\xcd\x0bE?:\xe8\x9c\x1cu'
                            b'\xabb(oj\r^\xd5\xd5A\x83\x88\x9a\xa1J\x1c?'
                            b'\xa1\xd6\x8c\x83\x9e&'
                        ),
                        b'length': 307949,
                        b'name.utf-8': b'azcvsupdater_2.6.2.jar',
                        b'ed2k': b'>p\xefl\xfa]\x95K\x1b^\xc2\\;;e\xb7',
                    }
                )
            ),
        )
        assert expected == await d

    async def test_prefetch_metadata_timeout(self):
        magnet = 'magnet:?xt=urn:btih:deadbeefdeadbeefdeadbeefdeadbeefdeadbeef'
        timeout = 30
        d = self.tm.prefetch_metadata(magnet, timeout)
        # Prefetch won't start running until awaited so use callLater to ensure
        # clock advance runs after timeout registered and coroutine started.
        reactor.callLater(0, self.clock.advance, timeout + 1)
        result = await d
        expected = ('deadbeefdeadbeefdeadbeefdeadbeefdeadbeef', b'')
        assert result == expected

    async def _add_test_torrent(self, name='test.torrent'):
        filename = common.get_test_data_file(name)
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        return await self.core.add_torrent_file_async(filename, b64encode(filedump), {})

    async def test_status_request_runs_slow_keys_off_reactor(self):
        torrent_id = await self._add_test_torrent()
        calls = []

        def get_peers():
            calls.append(threadable.isInIOThread())
            return ['peer']

        self.tm[torrent_id].status_funcs['peers'] = get_peers
        self.tm.session.post_torrent_updates = mock.Mock()
        self.tm.last_state_update_alert_ts = 0

        d = self.tm.torrents_status_update([torrent_id], ['peers', 'name'])
        self.tm.on_alert_state_update(mock.Mock(status=[]))
        status = await d

        assert status[torrent_id]['peers'] == ['peer']
        assert status[torrent_id]['name'] == self.tm[torrent_id].get_name()
        assert calls == [False]

    async def test_status_request_leaves_out_torrent_whose_fetch_failed(self):
        torrent_id = await self._add_test_torrent()

        def get_peers():
            raise ValueError('boom')

        self.tm[torrent_id].status_funcs['peers'] = get_peers
        self.tm.session.post_torrent_updates = mock.Mock()
        self.tm.last_state_update_alert_ts = 0

        other_id = await self._add_test_torrent('test_torrent.file.torrent')

        with mock.patch('deluge.core.torrentmanager.log') as log:
            d = self.tm.torrents_status_update(
                [torrent_id, other_id], ['peers', 'name']
            )
            self.tm.on_alert_state_update(mock.Mock(status=[]))
            assert list(await d) == [other_id]

        assert 'boom' in log.warning.call_args[0][-1]

    async def test_status_request_diffs_every_torrent_after_its_fetches(self):
        moving_id = await self._add_test_torrent()
        other_id = await self._add_test_torrent('test_torrent.file.torrent')
        release = threading.Event()

        def get_progress():
            release.wait(5)
            return 50.0

        self.tm[moving_id].state = 'Moving'
        self.tm[moving_id].status_funcs['progress'] = get_progress
        self.tm.session.post_torrent_updates = mock.Mock()
        self.tm.last_state_update_alert_ts = 0
        self.rpcserver.factory.session_id = 1

        d = self.tm.torrents_status_update(
            [moving_id, other_id], ['progress'], diff=True
        )
        self.tm.on_alert_state_update(mock.Mock(status=[]))
        # Diffed now, a torrent with nothing slow to fetch would reach the
        # client after a newer diff of it sent by a quicker request.
        assert self.tm[other_id].prev_status == {}
        release.set()
        status = await d.addTimeout(5, reactor)

        assert set(status) == {moving_id, other_id}
        assert 1 in self.tm[other_id].prev_status

    async def test_status_request_diffs_against_requesting_session(self):
        torrent_id = await self._add_test_torrent()
        self.tm.session.post_torrent_updates = mock.Mock()
        self.tm.last_state_update_alert_ts = 0
        self.rpcserver.factory.session_id = 1

        d = self.tm.torrents_status_update([torrent_id], ['name'], diff=True)
        # Another session's call is dispatched before the alert arrives.
        self.rpcserver.factory.session_id = 2
        self.tm.on_alert_state_update(mock.Mock(status=[]))
        await d

        assert list(self.tm[torrent_id].prev_status) == [1]

    @pytest.mark.todo
    def test_remove_torrent_false(self):
        """Test when remove_torrent returns False"""
        common.todo_test(self)

    def test_remove_invalid_torrent(self):
        with pytest.raises(InvalidTorrentError):
            self.tm.remove('torrentidthatdoesntexist')

    @pytest_twisted.inlineCallbacks
    def test_remove_torrent_missing_from_queued_set(self):
        """An unfinished torrent absent from queued_torrents must still be removed.

        By this point session.remove_torrent() has already destroyed the
        libtorrent handle, so abandoning the removal leaves a Torrent whose
        every later status read raises RuntimeError for the life of the daemon.

        on_alert_torrent_finished reaches this state on its own: when a
        move_completed path is set it queues the move and leaves is_finished
        False, while still dropping the id from queued_torrents.
        """
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        torrent_id = yield self.core.add_torrent_file_async(
            filename, b64encode(filedump), {}
        )
        self.tm.queued_torrents.discard(torrent_id)
        assert not self.tm.torrents[torrent_id].is_finished

        assert self.tm.remove(torrent_id, False)
        assert torrent_id not in self.tm.torrents

    @pytest_twisted.inlineCallbacks
    def test_remove_torrent_with_dead_handle(self):
        """A torrent whose handle libtorrent already dropped must be removable.

        remove_torrent() raises on an invalid handle, so returning False here
        left the only existing zombies unremovable short of a daemon restart.
        """
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        torrent_id = yield self.core.add_torrent_file_async(
            filename, b64encode(filedump), {}
        )
        torrent = self.tm.torrents[torrent_id]

        # Kill the handle behind TorrentManager's back, as an aborted remove does.
        self.tm.session.remove_torrent(torrent.handle, 0)
        for _ in range(100):
            if not torrent.handle.is_valid():
                break
            yield task.deferLater(reactor, 0.05)
        assert not torrent.handle.is_valid(), 'libtorrent never dropped the handle'
        # A real zombie has outlived the 5s status cache, so reads hit the handle.
        torrent._status_last_update = 0

        assert self.tm.remove(torrent_id, False)
        assert torrent_id not in self.tm.torrents

    def test_open_state(self):
        """Open a state with a UTF-8 encoded torrent filename."""
        shutil.copy(
            common.get_test_data_file('utf8_filename_torrents.state'),
            os.path.join(self.config_dir, 'state', 'torrents.state'),
        )

        state = self.tm.open_state()
        assert len(state.torrents) == 1

    def test_update_posts_torrent_updates(self):
        """The periodic update must refresh the status cache itself.

        Nothing else calls post_torrent_updates() when no client is polling, so
        without this the cached status would never refresh and daemon-side
        consumers such as the stop_at_ratio check would read stale values.
        """
        with mock.patch.object(self.tm.session, 'post_torrent_updates') as post:
            self.tm.update()

        post.assert_called_once_with()

    def test_on_alert_state_update_without_pending_request(self):
        """A state_update_alert with no client request queued must not raise."""
        self.tm.torrents_status_requests = []

        self.tm.on_alert_state_update(mock.Mock(status=[]))

    @pytest_twisted.inlineCallbacks
    def test_update_refreshes_a_bounded_rotating_slice(self):
        """Idle torrents are reported by state_update_alert once and never again.

        Refreshing every torrent to compensate is what pegged the reactor thread,
        so update() refreshes a fixed-size slice per tick and rotates through the
        rest on later ticks. The cost stays constant as the torrent count grows.
        """
        slice_size = torrentmanager.STATUS_REFRESH_PER_TICK
        fake_torrents = {
            f'torrent{i}': mock.Mock(options={'stop_at_ratio': False})
            for i in range(slice_size * 2)
        }

        def refreshed():
            return {
                tid
                for tid, torrent in fake_torrents.items()
                if torrent.get_lt_status.called
            }

        with mock.patch.dict(self.tm.torrents, fake_torrents, clear=True):
            with mock.patch.object(self.tm.session, 'post_torrent_updates'):
                yield self.tm.refresh_status_slice()
                first = refreshed()
                for torrent in fake_torrents.values():
                    torrent.get_lt_status.reset_mock()
                yield self.tm.refresh_status_slice()
                second = refreshed()

        assert first, 'each tick should make progress'
        assert second, 'each tick should make progress'
        assert len(first) <= slice_size, 'never more than the per-tick cap'
        assert len(second) <= slice_size, 'never more than the per-tick cap'
        assert not first & second, 'consecutive ticks should refresh different torrents'

    @pytest_twisted.inlineCallbacks
    def test_refresh_status_slice_runs_off_the_reactor(self):
        """A contended handle.status() can block for hundreds of milliseconds.

        Bounding the slice by count, then by time, both failed: a single call is
        already too expensive to make on the reactor thread at 3 Gbps. It has to
        run in a thread like the resume-data scan does.
        """
        reactor_thread = threading.get_ident()
        refresh_threads = []

        def get_lt_status():
            refresh_threads.append(threading.get_ident())

        fake_torrents = {}
        for i in range(torrentmanager.STATUS_REFRESH_PER_TICK):
            t = mock.Mock(options={'stop_at_ratio': False})
            t.get_lt_status.side_effect = get_lt_status
            fake_torrents[f'torrent{i}'] = t

        with mock.patch.dict(self.tm.torrents, fake_torrents, clear=True):
            yield self.tm.refresh_status_slice()

        assert refresh_threads, 'refresh never ran'
        assert reactor_thread not in refresh_threads, (
            'the refresh must not run on the reactor thread'
        )

    @pytest_twisted.inlineCallbacks
    def test_save_resume_data_scan_runs_off_the_reactor(self):
        """need_save_resume_data() takes libtorrent's session mutex.

        Scanning ~900 torrents for it on the reactor thread was measured blocking
        the daemon for 40-110 seconds at a time during a 3 Gbps download.
        """
        reactor_thread = threading.get_ident()
        scan_threads = []

        def need_save_resume_data():
            scan_threads.append(threading.get_ident())
            return False

        fake = mock.Mock()
        fake.handle.need_save_resume_data.side_effect = need_save_resume_data

        with mock.patch.dict(self.tm.torrents, {'faketorrent': fake}, clear=True):
            yield self.tm.save_resume_data()

        assert scan_threads, 'need_save_resume_data was never consulted'
        assert reactor_thread not in scan_threads, (
            'the scan must not run on the reactor thread'
        )

    @pytest.mark.timeout(30)
    @pytest_twisted.inlineCallbacks
    def test_save_resume_data_survives_torrent_removed_during_scan(self):
        """A torrent removed while the off-thread scan runs must not abort the save.

        save_resume_data() snapshots the torrent ids off-thread, which yields to
        the reactor for the length of the scan. A remove landing in that window
        leaves a stale id, and indexing self.torrents with it raised KeyError out
        of the coroutine driving save_resume_data_timer, stopping the LoopingCall
        for the rest of the process lifetime.
        """
        stale_id = '0' * 40
        self.tm._torrents_needing_resume_data = lambda torrent_ids: [stale_id]

        yield self.tm.save_resume_data()

    @pytest.mark.timeout(30)
    @pytest_twisted.inlineCallbacks
    def test_save_resume_data_leaves_no_stranded_waiting_entry(self):
        """A stale id must not leave an entry in waiting_on_resume_data.

        The entry is inserted before the torrent lookup, so a stale id strands a
        Deferred that no alert can ever fire. on_all_resume_data_finished gates
        on this dict being empty, so one stranded entry stops every future
        fastresume write, not just the periodic timer.
        """
        stale_id = '0' * 40
        self.tm._torrents_needing_resume_data = lambda torrent_ids: [stale_id]

        yield self.tm.save_resume_data()

        assert stale_id not in self.tm.waiting_on_resume_data

    @pytest.mark.timeout(30)
    @pytest_twisted.inlineCallbacks
    def test_save_resume_data_still_saves_live_torrents_alongside_stale_id(self):
        """Skipping a stale id must not skip torrents that are still present."""
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        torrent_id = yield self.core.add_torrent_file_async(
            filename, b64encode(filedump), {}
        )
        torrent = self.tm.torrents[torrent_id]
        stale_id = '0' * 40
        self.tm._torrents_needing_resume_data = lambda ids: [stale_id, torrent_id]

        # wraps, not a bare mock: the real call must still reach libtorrent or
        # the resume alert never fires and the DeferredList never completes.
        with mock.patch.object(
            torrent, 'save_resume_data', wraps=torrent.save_resume_data
        ) as spy:
            yield self.tm.save_resume_data()

        assert spy.call_count == 1

    async def _add_test_torrent(self, name='test.torrent'):
        filename = common.get_test_data_file(name)
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        return await self.core.add_torrent_file_async(filename, b64encode(filedump), {})

    def _tracker_reply(self, torrent_id):
        handle = mock.Mock(info_hash=mock.Mock(return_value=torrent_id))
        self.tm.on_alert_tracker_reply(mock.Mock(handle=handle))

    def _state_update(self, torrent_id, num_complete, num_incomplete):
        """Deliver a state_update_alert reporting these swarm counts."""
        torrent = self.tm.torrents[torrent_id]
        real_status = torrent.handle.status()
        t_status = mock.Mock(
            info_hash=torrent_id,
            num_complete=num_complete,
            num_incomplete=num_incomplete,
        )
        # The handler answers a queued status request; none is under test here.
        self.tm.torrents_status_requests.insert(0, None)
        try:
            with mock.patch.object(self.tm, 'handle_torrents_status_callback'):
                self.tm.on_alert_state_update(mock.Mock(status=[t_status]))
        finally:
            torrent.status = real_status

    async def test_tracker_reply_does_not_read_status_from_libtorrent(self):
        torrent_id = await self._add_test_torrent()
        torrent = self.tm.torrents[torrent_id]
        with mock.patch.object(torrent, 'handle', mock.Mock(wraps=torrent.handle)):
            self._tracker_reply(torrent_id)
            torrent.handle.status.assert_not_called()

    @pytest.mark.parametrize('counts', [(-1, -1), (-1, 2), (5, -1)])
    async def test_tracker_reply_without_swarm_counts_scrapes_once(self, counts):
        torrent_id = await self._add_test_torrent()
        torrent = self.tm.torrents[torrent_id]
        with mock.patch.object(torrent, 'scrape_tracker') as scrape:
            self._tracker_reply(torrent_id)
            scrape.assert_not_called()
            self._state_update(torrent_id, *counts)
            self._state_update(torrent_id, *counts)
        scrape.assert_called_once_with()

    async def test_tracker_reply_with_swarm_counts_does_not_scrape(self):
        torrent_id = await self._add_test_torrent()
        torrent = self.tm.torrents[torrent_id]
        with mock.patch.object(torrent, 'scrape_tracker') as scrape:
            self._tracker_reply(torrent_id)
            self._state_update(torrent_id, 5, 2)
        scrape.assert_not_called()

    async def test_status_update_without_tracker_reply_does_not_scrape(self):
        torrent_id = await self._add_test_torrent()
        torrent = self.tm.torrents[torrent_id]
        with mock.patch.object(torrent, 'scrape_tracker') as scrape:
            self._state_update(torrent_id, -1, -1)
        scrape.assert_not_called()

    @pytest.mark.timeout(30)
    def test_add_resumes_alertmanager_when_torrent_construction_fails(self):
        """AlertManager must not be left paused if adding raises after the pause.

        add() pauses AlertManager around session.add_torrent, but the resume for
        the success path lives inside _add_torrent_obj. Anything raising between
        the two left the pause set forever, so pop_alerts() was never called
        again and the daemon went permanently deaf to libtorrent.
        """
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()

        alertmanager = component.get('AlertManager')
        assert alertmanager._component_state == 'Started'

        with mock.patch(
            'deluge.core.torrentmanager.Torrent',
            side_effect=RuntimeError('handle went invalid'),
        ):
            with pytest.raises(RuntimeError):
                self.tm.add(filedump=filedump, filename=filename)

        assert alertmanager._component_state == 'Started'

    async def test_torrents_status_update_multi_client_session_isolation(self):
        """Deferred torrents_status_update must diff against the caller's session_id."""
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            filedump = _file.read()
        torrent_id = self.tm.add(filedump=filedump, filename=filename)
        torrent = self.tm.torrents[torrent_id]

        rpcserver = component.get('RPCServer')
        # Ensure we exercise the callLater(0) deferred path first
        self.tm.last_state_update_alert_ts = time.time()

        # Client 1 calls torrents_status_update(diff=True)
        rpcserver.factory.session_id = 1
        d1 = self.tm.torrents_status_update([torrent_id], ['name'], diff=True)

        # Before d1's callback runs, Client 2 makes an RPC call
        rpcserver.factory.session_id = 2
        status1 = await d1

        assert 'name' in status1[torrent_id]
        assert 1 in torrent.prev_status
        assert 2 not in torrent.prev_status

        # Now exercise the post_torrent_updates / on_alert_state_update queued path
        self.tm.last_state_update_alert_ts = 0
        with mock.patch.object(self.tm.session, 'post_torrent_updates'):
            rpcserver.factory.session_id = 1
            d2 = self.tm.torrents_status_update([torrent_id], ['name'], diff=True)

            # Client 2 becomes active before state_update_alert fires
            rpcserver.factory.session_id = 2
            alert = mock.MagicMock()
            alert.status = []
            self.tm.on_alert_state_update(alert)

            status2 = await d2

        # Client 1 already received 'name' and it hasn't changed, so diff is empty,
        # and Client 2's prev_status remains untouched.
        assert status2[torrent_id] == {}
        assert 2 not in torrent.prev_status

    def test_add_magnet_with_corrupt_resume_data(self):
        """A magnet with corrupt resume_data must still parse the magnet URI."""
        magnet = (
            'magnet:?xt=urn:btih:ab570cdd5a17ea1b61e970bb72047de141baf173'
            '&dn=test_magnet'
        )
        torrent_id = self.tm.add(magnet=magnet, resume_data=b'not valid resume data')
        assert torrent_id == 'ab570cdd5a17ea1b61e970bb72047de141baf173'
        assert torrent_id in self.tm.torrents
