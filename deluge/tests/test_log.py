#
# Copyright (C) 2015 Calum Lind <calumlind@gmail.com>
# Copyright (C) 2010 Pedro Algarvio <ufs@ufsoft.org>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import logging
import warnings

import pytest

from deluge.conftest import BaseTestCase
from deluge.decorators import DelugeDeprecationWarning, deprecated
from deluge.log import setup_logger


class TestLog(BaseTestCase):
    def set_up(self):
        setup_logger(logging.DEBUG)

    def tear_down(self):
        setup_logger('none')

    def test_old_log_deprecation_warning(self):
        from deluge.log import LOG

        with warnings.catch_warnings(record=True) as w:
            # Cause all warnings to always be triggered.
            warnings.simplefilter('always')
            LOG.debug('foo')
            assert w[-1].category is DelugeDeprecationWarning

    # def test_twisted_error_log(self):
    #    from twisted.internet import defer
    #    import deluge.component as component
    #    from deluge.core.eventmanager import EventManager
    #    EventManager()
    #
    #    d = component.start()
    #
    #    @defer.inlineCallbacks
    #    def call(*args):
    #        yield component.pause(["EventManager"])
    #        yield component.start(["EventManager"])
    #
    #    d.addCallback(call)
    #    return d


@pytest.fixture()
def warnings_log(caplog):
    """Reset captureWarnings so it reinstalls over pytest's per-test recorder."""
    logging.captureWarnings(False)
    setup_logger('warning')
    return caplog


@pytest.mark.parametrize('category', [UserWarning, DelugeDeprecationWarning])
def test_warning_logged(warnings_log, category):
    warnings.warn('some warning', category)
    assert 'some warning' in warnings_log.text


def test_deprecated_logged_once_per_call_site(warnings_log):
    @deprecated
    def old():
        pass

    for _ in range(3):
        old()
    assert warnings_log.text.count('Call to deprecated function old.') == 1
