#
# Copyright (C) 2013 Bro <bro.development@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import deluge.component as component
import deluge.error
from deluge.common import AUTH_LEVEL_READONLY, get_localhost_auth
from deluge.conftest import BaseTestCase
from deluge.core import rpcserver
from deluge.core.authmanager import AuthManager
from deluge.core.eventmanager import EventManager
from deluge.core.rpcserver import DelugeRPCProtocol, RPCServer
from deluge.event import SessionPausedEvent
from deluge.log import setup_logger

setup_logger('none')


class DelugeRPCProtocolTester(DelugeRPCProtocol):
    messages = []

    def getPeer(self):  # NOQA: N802
        return SimpleNamespace(host='localhost', port=0)

    def transfer_message(self, data):
        self.messages.append(data)


class TestRPCServer(BaseTestCase):
    def set_up(self):
        self.rpcserver = RPCServer(listen=False)
        self.rpcserver.factory.protocol = DelugeRPCProtocolTester
        self.factory = self.rpcserver.factory
        self.session_id = '0'
        self.request_id = 11
        self.protocol = self.rpcserver.factory.protocol()
        self.protocol.factory = self.factory
        self.protocol.transport = self.protocol
        self.factory.session_protocols[self.session_id] = self.protocol
        self.factory.authorized_sessions[self.session_id] = None
        self.factory.interested_events[self.session_id] = ['TorrentFolderRenamedEvent']
        self.protocol.sessionno = self.session_id
        return component.start()

    def tear_down(self):
        def on_shutdown(result):
            del self.rpcserver

        return component.shutdown().addCallback(on_shutdown)

    def test_emit_event_for_session_id(self):
        torrent_id = '12'
        from deluge.event import TorrentFolderRenamedEvent

        data = [torrent_id, 'new name', 'old name']
        e = TorrentFolderRenamedEvent(*data)
        self.rpcserver.emit_event_for_session_id(self.session_id, e)
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_EVENT, str(msg)
        assert msg[1] == 'TorrentFolderRenamedEvent', str(msg)
        assert msg[2] == data, str(msg)

    def test_set_event_interest_before_login(self):
        del self.factory.interested_events[self.session_id]
        self.protocol.connectionMade()

        self.protocol.dispatch(
            self.request_id, 'daemon.set_event_interest', [['SessionPausedEvent']], {}
        )
        msg = self.protocol.messages.pop()
        assert msg[:3] == (rpcserver.RPC_ERROR, self.request_id, 'NotAuthorizedError')
        assert self.session_id not in self.factory.interested_events

    def test_set_event_interest_readonly(self):
        del self.factory.interested_events[self.session_id]
        self.factory.authorized_sessions[self.session_id] = self.protocol.AuthLevel(
            AUTH_LEVEL_READONLY, 'test'
        )

        self.protocol.dispatch(
            self.request_id, 'daemon.set_event_interest', [['SessionPausedEvent']], {}
        )
        msg = self.protocol.messages.pop()
        assert msg == (rpcserver.RPC_RESPONSE, self.request_id, True)
        assert self.factory.interested_events[self.session_id] == ['SessionPausedEvent']

    @pytest.mark.parametrize(
        'failing_protocols',
        [
            pytest.param({}, id='no-protocol'),
            pytest.param(
                {'failing': Mock(sendData=Mock(side_effect=RuntimeError))},
                id='send-fails',
            ),
        ],
    )
    def test_emit_event_continues_after_failing_session(self, failing_protocols):
        working = Mock()
        self.factory.session_protocols = {**failing_protocols, 'working': working}
        self.factory.interested_events = {
            'failing': ['SessionPausedEvent'],
            'working': ['SessionPausedEvent'],
        }
        event_manager = EventManager()
        handler = Mock()
        event_manager.register_event_handler('SessionPausedEvent', handler)

        event_manager.emit(SessionPausedEvent())

        working.sendData.assert_called_once_with(
            (rpcserver.RPC_EVENT, 'SessionPausedEvent', [])
        )
        handler.assert_called_once_with()

    def test_invalid_client_login(self):
        self.protocol.dispatch(self.request_id, 'daemon.login', [1], {})
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_ERROR
        assert msg[1] == self.request_id

    def test_valid_client_login(self):
        self.authmanager = AuthManager()
        auth = get_localhost_auth()
        self.protocol.dispatch(
            self.request_id, 'daemon.login', auth, {'client_version': 'Test'}
        )
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_RESPONSE, str(msg)
        assert msg[1] == self.request_id, str(msg)
        assert msg[2] == rpcserver.AUTH_LEVEL_ADMIN, str(msg)

    @pytest.mark.parametrize('valid_password', [True, False])
    def test_login_message_size(self, valid_password):
        self.authmanager = AuthManager()
        username, password = get_localhost_auth()
        if not valid_password:
            password += '-invalid'

        assert self.protocol.max_message_size == 4 * 1024
        self.protocol.dispatch(
            self.request_id,
            'daemon.login',
            (username, password),
            {'client_version': 'Test'},
        )

        msg = self.protocol.messages.pop()
        assert msg[0] == (
            rpcserver.RPC_RESPONSE if valid_password else rpcserver.RPC_ERROR
        )
        assert self.protocol.max_message_size == (None if valid_password else 4 * 1024)

    def test_client_login_error(self):
        # This test causes error log prints while running the test...
        self.protocol.transport = None  # This should cause AttributeError
        self.authmanager = AuthManager()
        auth = get_localhost_auth()
        self.protocol.dispatch(
            self.request_id, 'daemon.login', auth, {'client_version': 'Test'}
        )
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_ERROR
        assert msg[1] == self.request_id
        assert msg[2] == 'WrappedException'
        assert msg[3][1] == 'AttributeError'

    def test_client_invalid_method_call(self):
        self.authmanager = AuthManager()
        auth = get_localhost_auth()
        self.protocol.dispatch(self.request_id, 'invalid_function', auth, {})
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_ERROR
        assert msg[1] == self.request_id
        assert msg[2] == 'WrappedException'
        assert msg[3][1] == 'AttributeError'

    def test_daemon_info(self):
        self.protocol.dispatch(self.request_id, 'daemon.info', [], {})
        msg = self.protocol.messages.pop()
        assert msg[0] == rpcserver.RPC_RESPONSE, str(msg)
        assert msg[1] == self.request_id, str(msg)
        assert msg[2] == deluge.common.get_version(), str(msg)
