#
# Copyright (C) 2007-2009 Andrew Resch <andrewresch@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

"""

The AlertManager handles all the libtorrent alerts.

This should typically only be used by the Core. Plugins should utilize the
`:mod:EventManager` for similar functionality.

"""

import contextlib
import logging
import socket
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import Any

from twisted.internet import defer, reactor, task
from twisted.internet.interfaces import IReactorFDSet, IReadDescriptor
from zope.interface import implementer

import deluge.component as component
from deluge._libtorrent import lt
from deluge.common import decode_bytes

log = logging.getLogger(__name__)


@implementer(IReadDescriptor)
class _AlertFDReader:
    """Twisted IReadDescriptor wrapping the read end of the alert notification socket."""

    def __init__(self, sock: socket.socket, callback: Callable[[], None]):
        self._sock = sock
        self._callback = callback

    def fileno(self) -> int:
        return self._sock.fileno()

    def doRead(self) -> None:  # noqa: N802
        try:
            self._callback()
        except Exception:
            log.exception('Unhandled error while processing libtorrent alerts')

    def connectionLost(self, reason) -> None:  # noqa: N802
        log.debug('Alert notification socket reader removed: %s', reason)

    def logPrefix(self) -> str:  # noqa: N802
        return 'AlertManager'


class AlertManager(component.Component):
    """AlertManager fetches and processes libtorrent alerts"""

    # Polling interval (seconds) used only if libtorrent lacks set_alert_fd.
    FALLBACK_POLL_INTERVAL = 0.05

    def __init__(self):
        log.debug('AlertManager init...')
        component.Component.__init__(self, 'AlertManager')
        self.session = component.get('Core').session

        # Increase the alert queue size so that alerts don't get lost.
        self.alert_queue_size = 10000
        self.set_alert_queue_size(self.alert_queue_size)

        alert_mask = (
            lt.alert.category_t.error_notification
            | lt.alert.category_t.port_mapping_notification
            | lt.alert.category_t.storage_notification
            | lt.alert.category_t.tracker_notification
            | lt.alert.category_t.status_notification
            | lt.alert.category_t.ip_block_notification
            | lt.alert.category_t.performance_warning
            | lt.alert.category_t.file_progress_notification
        )

        self.session.apply_settings({'alert_mask': alert_mask})

        # handlers is a dictionary of lists {"alert_type": [handler1,h2,..]}
        self.handlers = defaultdict(list)
        self.handlers_timeout_secs = 2
        self.delayed_calls = []

        # Alert notification state; _alert_wsock is kept alive for the session's lifetime
        # because libtorrent holds its raw FD and cannot safely unregister it on Windows.
        self._alert_rsock: socket.socket | None = None
        self._alert_wsock: socket.socket | None = None
        self._alert_notify_session = None
        self._reader: _AlertFDReader | None = None
        self._poll_loop: task.LoopingCall | None = None
        self._start_call = None
        self._active = False

    def update(self):
        pass

    def start(self):
        self._setup_alert_notify()
        self._active = True
        self._start_listening()
        # Drain any alerts already queued before start() registered the listener.
        self._start_call = reactor.callLater(0, self.maybe_handle_alerts)

    def stop(self):
        self._active = False
        if self._start_call is not None and self._start_call.active():
            self._start_call.cancel()
        self._start_call = None
        self._stop_listening()
        self.cancel_delayed_calls()

    def pause(self):
        self._active = False
        self._stop_listening()

    def resume(self):
        self._active = True
        if not self.check_delayed_calls():
            self._start_listening()

    def _setup_alert_notify(self):
        """Have libtorrent signal pending alerts on a non-blocking socket.

        We avoid ``session.wait_for_alert()`` because in libtorrent 1.2/2.0 its
        Python binding returns a raw pointer into the alert queue that can be
        invalidated by queue growth before the GIL is re-acquired and the
        pointer is wrapped, causing a SIGSEGV (arvidn/libtorrent#8312).

        We also avoid ``set_alert_notify()`` with a Python callable because
        acquiring the GIL inside libtorrent's thread can deadlock
        (arvidn/libtorrent#4638).

        With ``set_alert_fd()``, libtorrent writes 1 byte to a non-blocking
        socket when the alert queue becomes non-empty, and Twisted's reactor
        watches the read end directly without a background thread.
        """
        if self._alert_notify_session is self.session:
            return

        self._stop_listening()
        self._alert_rsock = None
        self._reader = None
        self._poll_loop = None
        self._alert_notify_session = self.session

        if hasattr(self.session, 'set_alert_fd') and IReactorFDSet.providedBy(reactor):
            rsock = wsock = None
            try:
                rsock, wsock = socket.socketpair()
                rsock.setblocking(False)
                # libtorrent must never block writing the notification.
                wsock.setblocking(False)
                self.session.set_alert_fd(wsock.fileno())
            except OSError as ex:
                for sock in (rsock, wsock):
                    if sock is not None:
                        with contextlib.suppress(OSError):
                            sock.close()
                log.warning(
                    'Failed to set up alert notification socket (%s); '
                    'falling back to periodic alert polling.',
                    ex,
                )
            else:
                self._alert_rsock = rsock
                self._alert_wsock = wsock
                self._reader = _AlertFDReader(rsock, self.maybe_handle_alerts)
                return

        self._poll_loop = task.LoopingCall(self._poll_alerts)

    def _start_listening(self):
        if self._reader is not None:
            reactor.addReader(self._reader)
        elif self._poll_loop is not None and not self._poll_loop.running:
            self._poll_loop.start(self.FALLBACK_POLL_INTERVAL, now=False)

    def _stop_listening(self):
        if self._reader is not None:
            reactor.removeReader(self._reader)
        if self._poll_loop is not None and self._poll_loop.running:
            self._poll_loop.stop()

    def _poll_alerts(self):
        if not self.check_delayed_calls():
            try:
                self.maybe_handle_alerts()
            except Exception:
                log.exception('Unhandled error while processing libtorrent alerts')

    def _fallback_to_polling(self, reason) -> None:
        log.warning(
            'Alert notification socket failed (%s); '
            'falling back to periodic alert polling.',
            reason,
        )
        self._stop_listening()
        self._reader = None
        if self._alert_rsock is not None:
            with contextlib.suppress(OSError):
                self._alert_rsock.close()
            self._alert_rsock = None
        if self._poll_loop is None:
            self._poll_loop = task.LoopingCall(self._poll_alerts)
        if self._active and not self.check_delayed_calls():
            self._start_listening()

    def _clear_alert_notify(self):
        """Drain pending notification bytes before popping alerts."""
        if self._alert_rsock is None:
            return

        while True:
            try:
                if not self._alert_rsock.recv(4096):
                    self._fallback_to_polling('socket closed')
                    break
            except InterruptedError:
                continue
            except BlockingIOError:
                break
            except OSError as ex:
                self._fallback_to_polling(ex)
                break

    def _on_delayed_calls_done(self, _results):
        self.check_delayed_calls()
        if self._active and not self.delayed_calls:
            self._start_listening()

    def on_delayed_call_timeout(self, result, timeout, **kwargs):
        log.warning('Alert handler was timed-out before being called %s', kwargs)

    def cancel_delayed_calls(self):
        """Cancel all delayed handlers."""
        for delayed_call in self.delayed_calls:
            delayed_call.cancel()
        self.delayed_calls = []

    def check_delayed_calls(self) -> bool:
        """Returns True if any handler calls are delayed."""
        self.delayed_calls = [
            dc for dc in self.delayed_calls if not dc.called or dc.paused
        ]
        return len(self.delayed_calls) > 0

    def maybe_handle_alerts(self) -> None:
        if self._component_state == 'Starting':
            return
        if self._component_state != 'Started' or self.check_delayed_calls():
            self._stop_listening()
            return

        self.handle_alerts()

    def register_handler(self, alert_type: str, handler: Callable[[Any], None]) -> None:
        """
        Registers a function that will be called when 'alert_type' is pop'd
        in handle_alerts.  The handler function should look like: handler(alert)
        Where 'alert' is the actual alert object from libtorrent.

        Args:
            alert_type: String representation of the libtorrent alert name.
                Can be supplied with or without `_alert` suffix.
            handler: Callback function when the alert is raised.
        """
        if alert_type and alert_type.endswith('_alert'):
            alert_type = alert_type[: -len('_alert')]

        self.handlers[alert_type].append(handler)
        log.debug('Registered handler for alert %s', alert_type)

    def deregister_handler(self, handler: Callable[[Any], None]):
        """
        De-registers the `handler` function from all alert types.

        Args:
            handler: The handler function to deregister.
        """
        for alert_type_handlers in self.handlers.values():
            with contextlib.suppress(ValueError):
                alert_type_handlers.remove(handler)

    def handle_alerts(self):
        """
        Pops all libtorrent alerts in the session queue and handles them appropriately.
        """
        # Drain the notification before popping so alerts arriving while paused
        # or right after pop_alerts() are never missed.
        self._clear_alert_notify()
        alerts = self.session.pop_alerts()
        if not alerts:
            return

        num_alerts = len(alerts)
        if log.isEnabledFor(logging.DEBUG):
            log.debug('Alerts queued: %s', num_alerts)
        if num_alerts > 0.9 * self.alert_queue_size:
            log.warning(
                'Warning total alerts queued, %s, passes 90%% of queue size.',
                num_alerts,
            )

        try:
            for alert in alerts:
                alert_type = alert.what()

                # Display the alert message
                if log.isEnabledFor(logging.DEBUG):
                    log.debug('%s: %s', alert_type, decode_bytes(alert.message()))

                if alert_type not in self.handlers:
                    continue

                # Call any handlers for this alert type
                for handler in self.handlers[alert_type]:
                    if log.isEnabledFor(logging.DEBUG):
                        log.debug('Handling alert: %s', alert_type)
                    d = task.deferLater(reactor, 0, handler, alert)
                    on_handler_timeout = partial(
                        self.on_delayed_call_timeout,
                        handler=getattr(handler, '__qualname__', repr(handler)),
                        alert_type=alert_type,
                    )
                    d.addTimeout(
                        self.handlers_timeout_secs,
                        reactor,
                        onTimeoutCancel=on_handler_timeout,
                    )
                    self.delayed_calls.append(d)
        finally:
            # Pause listening until all handlers for this batch complete or time out,
            # because a subsequent pop_alerts() invalidates previous alert objects.
            if self.delayed_calls:
                self._stop_listening()
                defer.DeferredList(list(self.delayed_calls)).addCallback(
                    self._on_delayed_calls_done
                )

    def set_alert_queue_size(self, queue_size):
        """Sets the maximum size of the libtorrent alert queue"""
        log.info('Alert Queue Size set to %s', queue_size)
        self.alert_queue_size = queue_size
        component.get('Core').apply_session_setting(
            'alert_queue_size', self.alert_queue_size
        )
