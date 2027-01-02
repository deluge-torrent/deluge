#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
from unittest.mock import patch

import pytest
import pytest_twisted
from twisted.internet import defer, reactor, task

from deluge import error
from deluge.common import AUTH_LEVEL_NORMAL, get_localhost_auth, get_version
from deluge.core.authmanager import AUTH_LEVEL_ADMIN
from deluge.ui.client import Client, DaemonSSLProxy, client
from deluge.ui.hostlist import HostList


class NoVersionSendingDaemonSSLProxy(DaemonSSLProxy):
    def authenticate(self, username, password):
        self.login_deferred = defer.Deferred()
        d = self.call('daemon.login', username, password)
        d.addCallback(self.__on_login, username)
        d.addErrback(self.__on_login_fail)
        return self.login_deferred

    def __on_login(self, result, username):
        self.login_deferred.callback(result)

    def __on_login_fail(self, result):
        self.login_deferred.errback(result)


class NoVersionSendingClient(Client):
    def connect(
        self,
        host='127.0.0.1',
        port=58846,
        username='',
        password='',
        skip_authentication=False,
    ):
        self._daemon_proxy = NoVersionSendingDaemonSSLProxy()
        self._daemon_proxy.set_disconnect_callback(self.__on_disconnect)

        d = self._daemon_proxy.connect(host, port)

        def on_connect_fail(reason):
            self.disconnect()
            return reason

        def on_authenticate(result, daemon_info):
            return result

        def on_authenticate_fail(reason):
            return reason

        def on_connected(daemon_version):
            return daemon_version

        def authenticate(daemon_version, username, password):
            d = self._daemon_proxy.authenticate(username, password)
            d.addCallback(on_authenticate, daemon_version)
            d.addErrback(on_authenticate_fail)
            return d

        d.addCallback(on_connected)
        d.addErrback(on_connect_fail)
        if not skip_authentication:
            d.addCallback(authenticate, username, password)
        return d

    def __on_disconnect(self):
        if self.disconnect_callback:
            self.disconnect_callback()


@pytest.mark.usefixtures('daemon', 'client')
class TestClient:
    @pytest.fixture
    def no_event_handlers(self, monkeypatch):
        """Client keeps its event handlers on the class, so they outlive a test."""
        monkeypatch.setattr(Client, '_Client__event_handlers', {})

    def test_connect_no_credentials(self):
        d = client.connect('localhost', self.listen_port, username='', password='')

        def on_connect(result):
            assert client.get_auth_level() == AUTH_LEVEL_ADMIN
            return result

        d.addCallbacks(on_connect, self.fail)
        return d

    def test_connect_localclient(self):
        username, password = get_localhost_auth()
        d = client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        def on_connect(result):
            assert client.get_auth_level() == AUTH_LEVEL_ADMIN
            return result

        d.addCallbacks(on_connect, self.fail)
        return d

    def test_connect_bad_password(self):
        username, password = get_localhost_auth()
        d = client.connect(
            'localhost', self.listen_port, username=username, password=password + '1'
        )

        def on_failure(failure):
            assert failure.trap(error.BadLoginError) == error.BadLoginError
            assert failure.value.message == 'Password does not match'

        d.addCallbacks(self.fail, on_failure)
        return d

    def test_connect_invalid_user(self):
        d = client.connect('localhost', self.listen_port, username='invalid-user')

        def on_failure(failure):
            assert failure.trap(error.BadLoginError) == error.BadLoginError
            assert failure.value.message == 'Username does not exist'

        d.addCallbacks(self.fail, on_failure)
        return d

    def test_connect_without_password(self):
        username, password = get_localhost_auth()
        d = client.connect('localhost', self.listen_port, username=username)

        def on_failure(failure):
            assert (
                failure.trap(error.AuthenticationRequired)
                == error.AuthenticationRequired
            )
            assert failure.value.username == username

        d.addCallbacks(self.fail, on_failure)
        return d

    @pytest_twisted.inlineCallbacks
    def test_connect_with_password(self):
        username, password = get_localhost_auth()
        yield client.connect(
            'localhost', self.listen_port, username=username, password=password
        )
        yield client.core.create_account('testuser', 'testpw', 'DEFAULT')
        yield client.disconnect()
        ret = yield client.connect(
            'localhost', self.listen_port, username='testuser', password='testpw'
        )
        assert ret == AUTH_LEVEL_NORMAL

    @pytest_twisted.inlineCallbacks
    def test_invalid_rpc_method_call(self):
        yield client.connect('localhost', self.listen_port, username='', password='')
        d = client.core.invalid_method()

        def on_failure(failure):
            assert failure.trap(error.WrappedException) == error.WrappedException

        d.addCallbacks(self.fail, on_failure)
        yield d

    def test_connect_without_sending_client_version_fails(self):
        username, password = get_localhost_auth()
        no_version_sending_client = NoVersionSendingClient()
        d = no_version_sending_client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        def on_failure(failure):
            assert failure.trap(error.IncompatibleClient) == error.IncompatibleClient

        d.addCallbacks(self.fail, on_failure)
        return d

    async def test_host_status_without_login(self, no_event_handlers, mock_callback):
        """The connection managers check a host without logging in to it."""
        client.register_event_handler('SessionPausedEvent', mock_callback)
        hostlist = HostList()
        host_id = hostlist.add_host('localhost', self.listen_port, 'nobody', 'wrong')

        status = await hostlist.get_host_status(host_id)
        assert status == (host_id, 'Online', get_version())

    async def test_event_interest_without_login(self, no_event_handlers, mock_callback):
        """A client that has not logged in must not affect events for the others."""
        other = Client()
        await other.connect('localhost', self.listen_port, skip_authentication=True)
        with pytest.raises(error.NotAuthorizedError):
            await other.daemon.set_event_interest(['SessionPausedEvent'])

        client.register_event_handler('SessionPausedEvent', mock_callback)
        try:
            await client.core.pause_session()
            await mock_callback.deferred
        finally:
            await other.disconnect()

    async def test_event_handler_registered_before_login(
        self, no_event_handlers, mock_callback
    ):
        other = Client()
        await other.connect('localhost', self.listen_port, skip_authentication=True)
        proxy = other._daemon_proxy
        with patch.object(proxy, 'call') as call:
            other.register_event_handler('SessionPausedEvent', mock_callback)
            call.assert_not_called()

        await proxy.authenticate(*get_localhost_auth())
        try:
            await other.core.pause_session()
            await mock_callback.deferred
        finally:
            await other.disconnect()

    @pytest_twisted.inlineCallbacks
    def test_daemon_version(self):
        username, password = get_localhost_auth()
        yield client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        assert client.daemon_version == get_version()

    @pytest_twisted.inlineCallbacks
    def test_daemon_version_check_min(self):
        username, password = get_localhost_auth()
        yield client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        assert client.daemon_version_check_min(get_version())
        assert not client.daemon_version_check_min('99.0.0')
        assert client.daemon_version_check_min('0.1.0')

    @pytest_twisted.inlineCallbacks
    def test_set_config_invalid_interface(self):
        errors = yield client.core.set_config(
            {'listen_interface': 'nope0', 'outgoing_interface': '127.0.0.1'}
        )
        assert list(errors) == ['listen_interface']

        config = yield client.core.get_config_values(
            ['listen_interface', 'outgoing_interface']
        )
        assert config == {'listen_interface': '', 'outgoing_interface': '127.0.0.1'}

    @pytest_twisted.inlineCallbacks
    def test_connect_again_closes_previous_connection(self):
        # The client fixture has already connected, so this is the second connect.
        previous = client._daemon_proxy
        username, password = get_localhost_auth()
        yield client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        for _ in range(50):
            if not previous.connected:
                break
            yield task.deferLater(reactor, 0.1, lambda: None)
        assert not previous.connected
        assert client.connected()

    @pytest_twisted.inlineCallbacks
    def test_connect_again_does_not_report_a_lost_connection(self):
        # deluge-web stops its session cache and plugins on this callback, which
        # would land after the new connection had started them.
        lost = []
        client.set_disconnect_callback(lambda: lost.append(True))
        previous = client._daemon_proxy
        username, password = get_localhost_auth()
        yield client.connect(
            'localhost', self.listen_port, username=username, password=password
        )

        for _ in range(50):
            if not previous.connected:
                break
            yield task.deferLater(reactor, 0.1, lambda: None)
        client.set_disconnect_callback(None)
        assert not previous.connected
        assert not lost

    @pytest_twisted.inlineCallbacks
    def test_reconnect_from_disconnect_still_reports_the_disconnect(self):
        # The GTK UI switches hosts this way and resets its view on the callback.
        lost = []
        client.set_disconnect_callback(lambda: lost.append(True))
        username, password = get_localhost_auth()

        def connect_again(result):
            return client.connect(
                'localhost', self.listen_port, username=username, password=password
            )

        yield client.disconnect().addCallback(connect_again)
        client.set_disconnect_callback(None)
        assert lost
        assert client.connected()
