#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import sys
from unittest import mock

import pytest
from twisted.internet import defer

from deluge.i18n import setup_translation

libs_available = True
# Allow running other tests without GTKUI dependencies available
try:
    import gi

    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gtk

    from deluge.ui.gtk3 import preferences
    from deluge.ui.gtk3.dialogs import AccountDialog
except (ImportError, ValueError):
    # gi.require_version gives ValueError if library not available
    libs_available = False

setup_translation()


@pytest.mark.gtkui
class TestGTK3Common:
    @pytest.fixture(autouse=True)
    def mock_gi(self, monkeypatch):
        for mod in (
            'gi',
            'gi.repository',
            'gi.repository.Gdk',
            'gi.repository.GdkPixbuf',
            'gi.repository.GLib',
            'gi.repository.Gtk',
        ):
            monkeypatch.setitem(sys.modules, mod, mock.MagicMock())

    def test_cmp(self):
        from deluge.ui.gtk3.common import cmp

        assert cmp(None, None) == 0
        assert cmp(1, None) == 1
        assert cmp(0, None) == 1
        assert cmp(None, 7) == -1
        assert cmp(None, 'bar') == -1
        assert cmp('foo', None) == 1
        assert cmp('', None) == 1


@pytest.mark.gtkui
@pytest.mark.skipif(not libs_available, reason='GTKUI dependencies not available')
class TestEditAccount:
    LEVELS = {'NORMAL': 5, 'ADMIN': 10}

    def test_dialog_password_starts_blank(self):
        dialog = AccountDialog(
            'bob', 'NORMAL', levels_mapping=self.LEVELS, parent=Gtk.Window()
        )
        assert dialog.username_entry.get_text() == 'bob'
        assert dialog.authlevel_combo.get_active_text() == 'NORMAL'
        assert dialog.password_entry.get_text() == ''
        dialog.destroy()

    @pytest.mark.parametrize(
        ('known', 'typed', 'sent'),
        [
            pytest.param('', '', '', id='blank'),
            pytest.param('', 'newpass', 'newpass', id='changed'),
            pytest.param('oldpass', '', 'oldpass', id='blank-old-daemon'),
            pytest.param('oldpass', 'newpass', 'newpass', id='changed-old-daemon'),
        ],
    )
    def test_password_sent(self, monkeypatch, known, typed, sent):
        """The username must never be sent, or kept, as the password."""
        model = Gtk.ListStore(str, str, str, int)
        itr = model.append(['bob', 'NORMAL', known, 0])
        prefs = mock.Mock(pref_dialog=Gtk.Window())
        prefs.accounts_listview.get_selection().get_selected.return_value = (model, itr)
        client = mock.Mock(auth_levels_mapping=self.LEVELS)
        client.core.update_account.return_value = defer.succeed(True)
        monkeypatch.setattr(preferences, 'client', client)

        def run(dialog):
            dialog.deferred = defer.Deferred()
            dialog.password_entry.set_text(typed or dialog.password_entry.get_text())
            dialog.authlevel_combo.set_active(1)
            dialog.response(Gtk.ResponseType.OK)
            return dialog.deferred

        monkeypatch.setattr(AccountDialog, 'run', run)

        preferences.Preferences.on_accounts_edit_clicked(prefs, None)

        client.core.update_account.assert_called_once_with('bob', sent, 'ADMIN')
        assert list(model[itr])[:3] == ['bob', 'ADMIN', sent]
