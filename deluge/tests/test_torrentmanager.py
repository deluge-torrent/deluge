#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import os
import shutil
import time
import warnings
from base64 import b64encode
from unittest import mock
from urllib.parse import quote_plus

import pytest
import pytest_twisted
from twisted.internet import reactor, task

from deluge import component
from deluge.bencode import bencode
from deluge.conftest import BaseTestCase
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

    def test_build_magnet_params_with_wss_tracker(self):
        info_hash = '2dc5d0e71a66fe69649a640d39cb00a259704973'
        tracker = 'wss://tracker.example/announce'
        magnet = f'magnet:?xt=urn:btih:{info_hash}&tr={quote_plus(tracker)}'
        options = self.tm._build_torrent_options({'download_location': os.getcwd()})
        torrent_id, params = self.tm._build_torrent_params(
            magnet=magnet, options=options
        )

        assert torrent_id == info_hash
        assert params.trackers == [tracker]

    def test_restore_magnet_wss_tracker_from_resume_data(self):
        """A WSS tracker in native resume params must survive restoration."""
        from deluge._libtorrent import lt

        info_hash = '2dc5d0e71a66fe69649a640d39cb00a259704973'
        tracker = 'wss://tracker.example/announce'
        magnet = f'magnet:?xt=urn:btih:{info_hash}&tr={quote_plus(tracker)}'
        resume_params = lt.parse_magnet_uri(magnet)
        options = self.tm._build_torrent_options({'download_location': os.getcwd()})

        with mock.patch.object(lt, 'read_resume_data', return_value=resume_params):
            torrent_id, restored = self.tm._build_torrent_params(
                magnet=magnet,
                options=options,
                resume_data=b'native-resume-data',
            )

        assert torrent_id == info_hash
        assert restored.trackers == [tracker]

    async def test_duplicate_torrent_merges_wss_tracker_into_existing_handle(self):
        """A WSS tracker from modern params is merged into the live handle."""
        from deluge._libtorrent import lt
        from deluge.error import AddTorrentError

        if not hasattr(lt.add_torrent_params(), 'info_hashes'):
            pytest.skip('Modern add_torrent_params is unavailable')
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as source:
            data = source.read()
        torrent_id = await self.core.add_torrent_file_async(
            filename, b64encode(data), {}
        )
        handle = self.tm.torrents[torrent_id].handle
        tracker = 'wss://tracker.example/announce'

        # Probe the actual runtime support. Some standard libtorrent builds
        # expose the STUN setting but still reject WebTorrent tracker URLs.
        original_trackers = handle.trackers()
        handle.add_tracker({'url': tracker, 'tier': 2})
        supports_wss_trackers = any(
            item['url'] == tracker and item['tier'] == 2 for item in handle.trackers()
        )
        handle.replace_trackers(original_trackers)
        if not supports_wss_trackers:
            pytest.skip('WebTorrent tracker support is unavailable')

        metainfo = lt.bdecode(data)
        metainfo[b'announce'] = b'https://tracker0.example/announce'
        metainfo[b'announce-list'] = [
            [b'https://tracker0.example/announce'],
            [b'https://tracker1.example/announce'],
            [tracker.encode()],
        ]
        filedump = lt.bencode(metainfo)

        with pytest.raises(AddTorrentError, match='already in session'):
            self.tm._build_torrent_params(
                options=self.tm._build_torrent_options({}),
                filedump=filedump,
            )

        assert any(
            item['url'] == tracker and item['tier'] == 2 for item in handle.trackers()
        )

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
        status1, _ = await d1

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

            status2, _ = await d2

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
