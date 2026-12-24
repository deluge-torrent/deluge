#
# Copyright (C) 2008 Andrew Resch <andrewresch@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import html
import logging
import webbrowser

from gi.repository.Gdk import EventType
from gi.repository.Gtk import (
    CellRendererText,
    ListStore,
    SortType,
    TreeView,
    TreeViewColumn,
)
from gi.repository.Pango import SCALE

import deluge.component as component
from deluge.common import anchorify_urls, get_url_at, is_url
from deluge.decorators import maybe_coroutine
from deluge.ui.client import client

from .tab_data_funcs import ftranslate
from .torrentdetails import Tab

log = logging.getLogger(__name__)


class TrackersTab(Tab):
    def __init__(self):
        super().__init__('Trackers', 'trackers_tab', 'trackers_tab_label')

        self.trackers_menu = self.main_builder.get_object('menu_trackers_tab')
        component.get('MainWindow').connect_signals(self)

        self.listview: TreeView = self.main_builder.get_object('trackers_listview')
        self.listview.props.has_tooltip = True
        self.listview.connect('button-press-event', self._on_button_press_event)

        # url, status, peers, message
        self.liststore = ListStore(str, str, int, str)

        # (column, renderer, model column) of the columns with markup that can hold links
        self._link_columns = []

        # key is url, item is row iter
        self.trackers = {}

        # self.treeview.append_column(
        #     Gtk.TreeViewColumn(_('Tier'), Gtk.CellRendererText(), text=0)
        # )
        column = TreeViewColumn(_('Tracker'))
        render = CellRendererText()
        column.pack_start(render, False)
        column.add_attribute(render, 'text', 0)
        column.set_clickable(True)
        column.set_resizable(True)
        column.set_expand(False)
        column.set_min_width(150)
        column.set_reorderable(True)
        self.listview.append_column(column)

        column = TreeViewColumn(_('Status'))
        render = CellRendererText()
        column.pack_start(render, False)
        column.add_attribute(render, 'markup', 1)
        column.set_clickable(True)
        column.set_resizable(True)
        column.set_expand(False)
        column.set_min_width(50)
        column.set_reorderable(True)
        self.listview.append_column(column)
        self._link_columns.append((column, render, 1))

        column = TreeViewColumn(_('Peers'))
        render = CellRendererText()
        column.pack_start(render, False)
        column.add_attribute(render, 'text', 2)
        column.set_clickable(True)
        column.set_resizable(True)
        column.set_expand(False)
        column.set_min_width(50)
        column.set_reorderable(True)
        self.listview.append_column(column)

        column = TreeViewColumn(_('Message'))
        render = CellRendererText()
        column.pack_start(render, False)
        column.add_attribute(render, 'markup', 3)
        column.set_clickable(True)
        column.set_resizable(True)
        column.set_expand(False)
        column.set_min_width(100)
        column.set_reorderable(True)
        self.listview.append_column(column)
        self._link_columns.append((column, render, 3))

        self.listview.set_model(self.liststore)
        self.liststore.set_sort_column_id(0, SortType.ASCENDING)

        self.torrent_id = None

    def update(self):
        self.do_update()

    @maybe_coroutine
    async def do_update(self):
        # Get the first selected torrent
        torrent_id = component.get('TorrentView').get_selected_torrents()

        # Only use the first torrent in the list or return if None selected
        if torrent_id:
            torrent_id = torrent_id[0]
        else:
            self.liststore.clear()
            return

        if torrent_id != self.torrent_id:
            # We only want to do this if the torrent_id has changed
            self.liststore.clear()
            self.trackers = {}
            self.torrent_id = torrent_id

        session = component.get('SessionProxy')

        # Ask for the new keys and the legacy ones. A daemon that doesn't know the
        # new keys just leaves them out and we fall back to the legacy keys.
        tracker_keys = [
            'trackers',
            'trackers_status',
            'trackers_peers',
            'tracker_host',
            'tracker_status',
        ]

        status = await session.get_torrent_status(torrent_id, tracker_keys)
        self._on_get_torrent_tracker_status(status)

    def _on_get_torrent_tracker_status(self, status):
        # Check to see if we got valid data from the core
        if not status:
            return

        if 'trackers' not in status or 'trackers_status' not in status:
            # Daemon without per-tracker status, use the legacy keys.
            if 'tracker_host' not in status:
                return
            status['trackers'] = [{'url': status['tracker_host'], 'message': ''}]
            status['trackers_status'] = {
                status['tracker_host']: {
                    'status': status.get('tracker_status', ''),
                    'message': '',
                }
            }
            status['trackers_peers'] = {}

        new_trackers = set()
        for tracker in status['trackers']:
            new_trackers.add(tracker['url'])
            tracker_url = tracker['url']
            stacker_status_dict = status['trackers_status'].get(tracker_url, {})
            # Text from trackers is shown as markup, so escape it before adding links.
            tracker_status = ftranslate(stacker_status_dict.get('status', ''))
            tracker_status = anchorify_urls(
                tracker_status, as_hyperlink=False, escape=True
            )
            tracker_status_message = ftranslate(stacker_status_dict.get('message', ''))
            tracker_status_message = anchorify_urls(
                tracker_status_message, as_hyperlink=False, escape=True
            )
            tracker_peers = status.get('trackers_peers', {}).get(tracker_url, 0)
            tracker_message = html.escape(tracker.get('message') or '', quote=False)
            if not tracker_message and tracker_status_message:
                tracker_message = tracker_status_message
            if tracker_url in self.trackers:
                row = self.trackers[tracker_url]
                if not self.liststore.iter_is_valid(row):
                    # This iter is invalid, delete it and continue to next iteration
                    del self.trackers[tracker_url]
                    continue
                values = self.liststore.get(row, 1, 2, 3)
                if tracker_status != values[0]:
                    self.liststore.set_value(row, 1, tracker_status)
                if tracker_peers != values[1]:
                    self.liststore.set_value(row, 2, tracker_peers)
                if tracker_message != values[2]:
                    self.liststore.set_value(row, 3, tracker_message)
            else:
                row = self.liststore.append(
                    [
                        tracker_url,
                        tracker_status,
                        tracker_peers,
                        tracker_message,
                    ]
                )

                self.trackers[tracker_url] = row

        # Now we need to remove any tracker that were not in status['trackers'] list
        for tracker in set(self.trackers).difference(new_trackers):
            self.liststore.remove(self.trackers[tracker])
            del self.trackers[tracker]

    def clear(self):
        self.liststore.clear()

    def _on_button_press_event(self, widget, event):
        """This is a callback for handling click events."""
        log.debug('on_button_press_event')
        if event.button == 3:
            self.trackers_menu.popup(None, None, None, None, event.button, event.time)
            return True
        elif event.type == EventType.DOUBLE_BUTTON_PRESS:
            self.on_menuitem_edit_trackers_activate(event.button)
        elif event.button == 1 and event.type == EventType.BUTTON_PRESS:
            url = self._get_link_at(event.x, event.y)
            if url and is_url(url):
                webbrowser.open_new(url)

    def _get_link_at(self, x, y):
        """Get the link under a click, only when the click is on the link text.

        Args:
            x (float): The x coordinate of the click in the widget.
            y (float): The y coordinate of the click in the widget.

        Returns:
            str: The URL under the click, or None if the click is not on a link.
        """
        bin_x, bin_y = self.listview.convert_widget_to_bin_window_coords(x, y)
        hit = self.listview.get_path_at_pos(int(bin_x), int(bin_y))
        if not hit:
            return None
        path, clicked_column = hit[0], hit[1]

        # Only the markup columns can have links. The columns can be reordered,
        # so use the clicked column and not its position.
        for column, renderer, model_column in self._link_columns:
            if column == clicked_column:
                break
        else:
            return None

        # Position of the click relative to the cell text.
        area = self.listview.get_cell_area(path, column)
        xpad, ypad = renderer.get_padding()
        text_x = bin_x - area.x - xpad
        text_y = bin_y - area.y - ypad
        if text_x < 0 or text_y < 0:
            return None

        markup = self.liststore.get_value(self.liststore.get_iter(path), model_column)
        layout = self.listview.create_pango_layout('')
        layout.set_markup(markup, -1)
        inside, byte_index, _trailing = layout.xy_to_index(
            int(text_x * SCALE), int(text_y * SCALE)
        )
        if not inside:
            return None

        # Pango gives a byte index in the UTF-8 text without the markup.
        text = layout.get_text()
        index = len(text.encode()[:byte_index].decode(errors='ignore'))
        return get_url_at(text, index)

    def on_menuitem_edit_trackers_activate(self, button):
        torrent_id = component.get('TorrentView').get_selected_torrent()
        if torrent_id:
            from .edittrackersdialog import EditTrackersDialog

            dialog = EditTrackersDialog(torrent_id, component.get('MainWindow').window)
            dialog.run()

    def on_menuitem_update_tracker_activate(self, button):
        log.debug('on_menuitem_update_tracker_activate')
        client.core.force_reannounce(
            component.get('TorrentView').get_selected_torrents()
        )
