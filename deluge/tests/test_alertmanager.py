#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import socket
from dataclasses import dataclass
from functools import partial

import pytest
import pytest_twisted
from twisted.internet import defer, reactor, task

from deluge.core.core import Core


class LtSessionMock:
    def __init__(self):
        self.alerts = []

    def push_alerts(self, alerts):
        self.alerts = alerts

    def wait_for_alert(self, timeout):
        raise AssertionError('wait_for_alert must not be called')

    def pop_alerts(self):
        alerts = self.alerts
        self.alerts = []
        return alerts


class LtSessionNotifyMock(LtSessionMock):
    """A session with set_alert_fd, matching libtorrent's behavior: a byte is
    written to the given socket when the alert queue becomes non-empty."""

    def __init__(self):
        super().__init__()
        self.alert_fd = None

    def set_alert_fd(self, fd):
        self.alert_fd = fd
        if self.alerts:
            self._notify()

    def _notify(self):
        try:
            sock = socket.socket(fileno=self.alert_fd)
        except OSError:
            return
        try:
            sock.send(b'\0')
        except OSError:
            pass
        finally:
            sock.detach()

    def push_alerts(self, alerts):
        notify = not self.alerts and bool(alerts)
        super().push_alerts(alerts)
        if notify and self.alert_fd is not None:
            self._notify()


@dataclass
class LtAlertMock:
    type: int
    name: str
    message: str

    def message(self):
        return self.message

    def what(self):
        return self.name


@pytest.fixture
def mock_alert1():
    return LtAlertMock(type=1, name='mock_alert1', message='Alert 1')


@pytest.fixture
def mock_alert2():
    return LtAlertMock(type=2, name='mock_alert2', message='Alert 2')


class TestAlertManager:
    @pytest.fixture(autouse=True, params=[LtSessionMock, LtSessionNotifyMock])
    def set_up(self, component, request):
        self.core = Core()
        self.core.config.config['lsd'] = False
        self.am = component.get('AlertManager')
        self.am.session = request.param()

        pytest_twisted.blockon(component.start(['AlertManager']))

    def test_register_handler(self):
        def handler(alert): ...

        self.am.register_handler('dummy1', handler)
        self.am.register_handler('dummy2_alert', handler)
        assert self.am.handlers['dummy1'] == [handler]
        assert self.am.handlers['dummy2'] == [handler]

    async def test_pop_alert(self, mock_callback, mock_alert1, mock_alert2):
        self.am.register_handler('mock_alert1', mock_callback)

        self.am.session.push_alerts([mock_alert1, mock_alert2])

        await mock_callback.deferred

        mock_callback.assert_called_once_with(mock_alert1)

    async def test_pause_not_pop_alert(
        self, component, mock_alert1, mock_alert2, mock_callback
    ):
        await component.pause(['AlertManager'])

        self.am.register_handler('mock_alert1', mock_callback)
        self.am.session.push_alerts([mock_alert1, mock_alert2])

        await mock_callback.deferred

        mock_callback.assert_not_called()
        assert not self.am._active
        assert len(self.am.session.alerts) == 2

    async def test_alerts_left_while_paused_are_handled(
        self, component, mock_alert1, mock_callback
    ):
        """Alerts queued while paused are handled once resumed."""
        await component.pause(['AlertManager'])

        self.am.register_handler('mock_alert1', mock_callback)
        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)
        mock_callback.assert_not_called()

        await component.resume(['AlertManager'])
        await mock_callback.deferred

        mock_callback.assert_called_once_with(mock_alert1)
        assert self.am.session.alerts == []

    async def test_stop_while_paused_with_pending_alert(
        self, component, mock_alert1, mock_callback
    ):
        """Stopping while paused with pending alerts leaves no reader or timer active."""
        await component.pause(['AlertManager'])
        self.am.register_handler('mock_alert1', mock_callback)
        self.am.session.push_alerts([mock_alert1])

        await component.stop(['AlertManager'])

        assert not self.am._active
        assert self.am._reader not in reactor.getReaders()
        assert not (self.am._poll_loop and self.am._poll_loop.running)
        mock_callback.assert_not_called()

    async def test_delayed_calls_wait_before_next_pop(
        self, mock_alert1, mock_alert2, mock_callback
    ):
        """Next alert batch must not be popped while previous handlers are still running."""
        gate = defer.Deferred()
        handled = []

        def slow_handler(alert):
            handled.append(alert)
            return gate

        self.am.register_handler('mock_alert1', slow_handler)
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)
        assert handled == [mock_alert1]

        # Queue a second alert while slow_handler's Deferred has not yet fired.
        self.am.session.push_alerts([mock_alert2])
        await task.deferLater(reactor, 0.1, lambda: None)
        mock_callback.assert_not_called()
        assert self.am.session.alerts == [mock_alert2]

        # Completing slow_handler should immediately allow the next batch to be popped.
        gate.callback(None)
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    def test_deregister_handler(self):
        def handler(alert): ...

        self.am.register_handler('dummy1', handler)
        self.am.register_handler('dummy2_alert', handler)
        self.am.deregister_handler(handler)
        assert self.am.handlers['dummy1'] == []
        assert self.am.handlers['dummy2'] == []

    async def test_handler_exception_does_not_stop_alert_processing(
        self, mock_alert1, mock_alert2, mock_callback
    ):
        """A failing handler or one without __qualname__ must not break future alerts."""
        seen_partial = []

        def failing_handler(alert):
            raise RuntimeError('boom')

        def partial_target(prefix, alert):
            seen_partial.append((prefix, alert))

        self.am.register_handler('mock_alert1', failing_handler)
        self.am.register_handler('mock_alert1', partial(partial_target, 'ok'))
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)
        assert seen_partial == [('ok', mock_alert1)]

        self.am.session.push_alerts([mock_alert2])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    async def test_handler_timeout_resumes_alert_processing(
        self, mock_alert1, mock_alert2, mock_callback
    ):
        """After a slow handler times out, AlertManager resumes processing new alerts."""
        self.am.handlers_timeout_secs = 0.05

        def hung_handler(alert):
            return defer.Deferred()

        self.am.register_handler('mock_alert1', hung_handler)
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.01, lambda: None)

        self.am.session.push_alerts([mock_alert2])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    async def test_pause_while_delayed_calls_in_flight(
        self, component, mock_alert1, mock_alert2, mock_callback
    ):
        """Delayed calls completing while paused must not re-enable listening until resume."""
        gate = defer.Deferred()

        def slow_handler(alert):
            return gate

        self.am.register_handler('mock_alert1', slow_handler)
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)

        await component.pause(['AlertManager'])
        self.am.session.push_alerts([mock_alert2])

        # Finish the in-flight handler while still paused.
        gate.callback(None)
        await task.deferLater(reactor, 0.1, lambda: None)
        mock_callback.assert_not_called()
        assert self.am.session.alerts == [mock_alert2]

        # Resuming should now deliver mock_alert2.
        await component.resume(['AlertManager'])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    async def test_resume_while_delayed_calls_still_in_flight(
        self, component, mock_alert1, mock_alert2, mock_callback
    ):
        """Resuming while delayed calls are still pending must wait for them to finish."""
        gate = defer.Deferred()

        def slow_handler(alert):
            return gate

        self.am.register_handler('mock_alert1', slow_handler)
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)

        await component.pause(['AlertManager'])
        self.am.session.push_alerts([mock_alert2])
        await component.resume(['AlertManager'])
        await task.deferLater(reactor, 0.1, lambda: None)

        # Still blocked on gate.
        mock_callback.assert_not_called()
        assert self.am.session.alerts == [mock_alert2]

        gate.callback(None)
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    async def test_restart_handles_alerts_queued_while_stopped(
        self, component, mock_alert1, mock_callback
    ):
        """Alerts queued while stopped are delivered after AlertManager restarts."""
        self.am.register_handler('mock_alert1', mock_callback)

        await component.stop(['AlertManager'])
        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)
        mock_callback.assert_not_called()

        await component.start(['AlertManager'])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert1)

    async def test_socketpair_error_falls_back_to_polling(
        self, component, monkeypatch, mock_alert1, mock_callback
    ):
        """If socket.socketpair raises OSError, AlertManager falls back to LoopingCall."""
        await component.stop(['AlertManager'])
        self.am._alert_notify_session = None
        self.am.session = LtSessionNotifyMock()

        def fail_socketpair():
            raise OSError('socketpair unavailable')

        monkeypatch.setattr(socket, 'socketpair', fail_socketpair)
        await component.start(['AlertManager'])

        assert self.am._reader is None
        assert self.am._poll_loop is not None
        assert self.am._poll_loop.running

        self.am.register_handler('mock_alert1', mock_callback)
        self.am.session.push_alerts([mock_alert1])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert1)

    async def test_pop_alerts_error_keeps_listener_active(
        self, monkeypatch, mock_alert1, mock_alert2, mock_callback
    ):
        """An unexpected exception inside handle_alerts must not disconnect the listener."""
        # Let start()'s initial drain complete so the error occurs in doRead/_poll_alerts.
        await task.deferLater(reactor, 0.05, lambda: None)

        orig_pop = self.am.session.pop_alerts
        calls = 0

        def flaky_pop():
            nonlocal calls
            calls += 1
            alerts = orig_pop()
            if calls == 1:
                raise RuntimeError('transient handle_alerts error')
            return alerts

        monkeypatch.setattr(self.am.session, 'pop_alerts', flaky_pop)
        self.am.register_handler('mock_alert2', mock_callback)

        self.am.session.push_alerts([mock_alert1])
        await task.deferLater(reactor, 0.1, lambda: None)
        assert calls >= 1
        if self.am._reader is not None:
            assert self.am._reader in reactor.getReaders()
        else:
            assert self.am._poll_loop.running

        self.am.session.push_alerts([mock_alert2])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert2)

    async def test_socket_eof_falls_back_to_polling(self, mock_alert1, mock_callback):
        """Closing the notification socket must remove the reader and fall back to polling."""
        if self.am._alert_wsock is None:
            pytest.skip('Only applies to set_alert_fd mode')

        reader = self.am._reader
        self.am._alert_wsock.close()
        await task.deferLater(reactor, 0.1, lambda: None)

        assert reader not in reactor.getReaders()
        assert self.am._reader is None
        assert self.am._alert_rsock is None
        assert self.am._poll_loop is not None
        assert self.am._poll_loop.running

        self.am.register_handler('mock_alert1', mock_callback)
        self.am.session.push_alerts([mock_alert1])
        await mock_callback.deferred
        mock_callback.assert_called_once_with(mock_alert1)
