#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import argparse
from unittest import mock

import pytest
from twisted.internet import defer

from deluge.ui.console.cmdline.commands import config as config_command
from deluge.ui.console.cmdline.commands.add import Command
from deluge.ui.console.cmdline.commands.config import json_eval
from deluge.ui.console.modes.preferences import preferences
from deluge.ui.console.modes.torrentdetail import TorrentDetail
from deluge.ui.console.widgets.fields import TextInput


class MockParent:
    def __init__(self):
        self.border_off_x = 1
        self.pane_width = 20
        self.encoding = 'utf8'


class TestUIConsoleField:
    @pytest.fixture(autouse=True)
    def set_up(self):
        self.parent = MockParent()

    def test_text_input(self):
        def move_func(self, r, c):
            self._cursor_row = r
            self._cursor_col = c

        t = TextInput(
            self.parent,
            'name',
            'message',
            move_func,
            20,
            '/text/field/file/path',
            complete=False,
        )
        assert t
        assert t.handle_read(33)


class TestUIConsoleTorrentDetail:
    def get_folder(self, sizes, progress, priorities):
        detail = TorrentDetail.__new__(TorrentDetail)
        detail.file_list = None
        detail.cols = 80
        detail.refresh = mock.Mock()
        detail.set_state(
            {
                'files': [
                    {'index': i, 'path': f'folder/{i}', 'size': size}
                    for i, size in enumerate(sizes)
                ],
                'file_progress': progress,
                'file_priorities': priorities,
            }
        )
        _name, _index, _size, _children, _expanded, progress, priority = (
            detail.file_list[0]
        )
        return progress, priority

    def test_folder_progress(self):
        assert self.get_folder([100, 300], [1.0, 0.0], [4, 4])[0] == '25%'

    def test_folder_progress_empty_files(self):
        assert self.get_folder([0], [0.0], [4])[0] == '100%'

    def test_folder_priority(self):
        assert self.get_folder([1, 1], [0.0, 0.0], [4, 4])[1] == 4
        assert self.get_folder([1, 1], [0.0, 0.0], [4, 0])[1] == -2


class TestUIConsoleCommands:
    def test_add_move_completed(self):
        completed_path = 'completed_path'
        parser = argparse.ArgumentParser()
        cmd = Command()
        cmd.add_arguments(parser)
        args = parser.parse_args(['torrent', '-m', completed_path])
        assert args.move_completed_path == completed_path
        args = parser.parse_args(['torrent', '--move-path', completed_path])
        assert args.move_completed_path == completed_path

    def test_config_json_eval(self):
        assert json_eval('/downloads') == '/downloads'
        assert json_eval('/dir/with space') == '/dir/with space'
        assert json_eval('c:\\\\downloads') == 'c:\\\\downloads'
        assert json_eval('c:/downloads') == 'c:/downloads'
        # Ensure newlines are split and only first setting is used.
        assert json_eval('setting\nwithneline') == 'setting'
        # Allow both parentheses and square brackets.
        assert json_eval('(8000, 8001)') == [8000, 8001]
        assert json_eval('[8000, 8001]') == [8000, 8001]
        assert json_eval('["abc", "def"]') == ['abc', 'def']
        assert json_eval('{"foo": "bar"}') == {'foo': 'bar'}
        assert json_eval('{"number": 1234}') == {'number': 1234}
        # Hex string for peer_tos.
        assert json_eval('0x00') == '0x00'
        assert json_eval('1000') == 1000
        assert json_eval('-6') == -6
        assert json_eval('10.5') == 10.5
        assert json_eval('True')
        assert not json_eval('false')
        assert json_eval('none') is None
        # Empty values to clear config key.
        assert json_eval('[]') == []
        assert json_eval('') == ''

    @pytest.mark.parametrize(
        'result, output',
        [
            ({'listen_interface': 'Invalid'}, '{!error!}Invalid'),
            ({}, '{!success!}Configuration value successfully updated.'),
            # Older daemons return None.
            (None, '{!success!}Configuration value successfully updated.'),
        ],
    )
    def test_config_set_result(self, result, output):
        components = {
            'ConsoleUI': mock.Mock(),
            'CoreConfig': {'listen_interface': ''},
        }
        options = argparse.Namespace(set='listen_interface', values=['nope0'])
        with (
            mock.patch.object(config_command.component, 'get', components.get),
            mock.patch.object(config_command, 'client') as client,
        ):
            client.core.set_config.return_value = defer.succeed(result)
            config_command.Command().handle(options)

        client.core.set_config.assert_called_once_with({'listen_interface': 'nope0'})
        components['ConsoleUI'].write.assert_called_with(output)


class TestUIConsolePreferences:
    @pytest.fixture(autouse=True)
    def set_up(self, monkeypatch):
        self.client = mock.Mock()
        self.client.connected.return_value = True
        self.consoleui = mock.Mock()
        monkeypatch.setattr(preferences, 'client', self.client)
        monkeypatch.setattr(
            preferences.component, 'get', {'ConsoleUI': self.consoleui}.get
        )

        # Skip init since it requires a curses screen.
        self.prefs = preferences.Preferences.__new__(preferences.Preferences)
        self.prefs.core_config = {'listen_interface': '', 'dht': True}
        self.prefs.parent_mode = mock.Mock()
        self.prefs.panes = [mock.Mock()]
        self.prefs.report_message = mock.Mock()
        self.prefs.refresh = mock.Mock()

    def apply_prefs(self, config, result=None):
        self.client.core.set_config.return_value = defer.succeed(result)
        self.prefs.panes[0].add_config_values = lambda conf: conf.update(config)
        return self.prefs._apply_prefs()

    def test_apply_malformed_interface(self):
        assert not self.apply_prefs({'listen_interface': '127.', 'dht': False})

        self.client.core.set_config.assert_not_called()
        self.prefs.report_message.assert_called_once()
        assert self.prefs.core_config == {'listen_interface': '', 'dht': True}

    def test_apply_unchanged_malformed_interface(self):
        """Ensure an existing malformed value does not stop others being applied."""
        self.prefs.core_config['listen_interface'] = '127.'
        assert self.apply_prefs({'listen_interface': '127.', 'dht': False})
        self.client.core.set_config.assert_called_once_with({'dht': False})

    def test_apply_unsupported_key(self):
        """Ensure a key the daemon does not have is not sent and others are applied."""
        assert self.apply_prefs({'announce_to_all_tiers': False, 'dht': False})

        self.client.core.set_config.assert_called_once_with({'dht': False})
        assert self.prefs.core_config == {'listen_interface': '', 'dht': False}

    @pytest.mark.parametrize('is_active', [True, False])
    def test_apply_interface_rejected_by_daemon(self, is_active):
        self.consoleui.is_active_mode.return_value = is_active
        assert self.apply_prefs(
            {'listen_interface': 'nope0', 'dht': False},
            result={'listen_interface': 'Invalid'},
        )

        expected = {'listen_interface': '', 'dht': False}
        assert self.prefs.core_config == expected
        self.prefs.panes[0].update_values.assert_called_once_with(expected)
        # The mode on screen has to be the one to show the error.
        shown, hidden = self.prefs, self.prefs.parent_mode
        if not is_active:
            shown, hidden = hidden, shown
        assert shown.report_message.call_args.args[1] == 'Invalid'
        hidden.report_message.assert_not_called()

    @pytest.mark.parametrize('result', [{}, None])
    def test_apply_valid_interface(self, result):
        config = {'listen_interface': 'eth0', 'dht': True}
        assert self.apply_prefs(config, result=result)

        self.client.core.set_config.assert_called_once_with(
            {'listen_interface': 'eth0'}
        )
        self.prefs.report_message.assert_not_called()
        assert self.prefs.core_config == config
