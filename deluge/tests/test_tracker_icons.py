#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import functools
import os.path
import socket

import pytest
import pytest_twisted
import twisted.web.client
from twisted.internet import reactor
from twisted.web.client import Agent
from twisted.web.resource import Resource
from twisted.web.server import Site
from twisted.web.static import File

import deluge.component as component
import deluge.ui.client
import deluge.ui.tracker_icons
from deluge.conftest import BaseTestCase
from deluge.ui.tracker_icons import TrackerIcon, TrackerIcons

from . import common

common.disable_new_release_check()


class FaviconSite(Resource):
    def __init__(self, icon_path):
        super().__init__()
        self.putChild(b'deluge.png', File(icon_path))

    def getChild(self, path, request):  # NOQA: N802
        if not path:
            return self
        return super().getChild(path, request)

    def render_GET(self, request):  # NOQA: N802
        request.setHeader(b'Content-Type', b'text/html; charset=utf-8')
        return (
            b'<!doctype html><html><head>'
            b'<link rel="icon" href="/deluge.png" type="image/png">'
            b'</head><body></body></html>'
        )


class TestTrackerIcons(BaseTestCase):
    def set_up(self):
        # Disable resizing with Pillow for consistency.
        self.patch(deluge.ui.tracker_icons, 'Image', None)
        self.icons = TrackerIcons()

    def tear_down(self):
        return component.shutdown()

    async def test_get_deluge_png(self, mock_mkstemp):
        # Local server with a png favicon link
        icon_path = common.get_test_data_file('deluge.png')
        icon = TrackerIcon(icon_path)
        webserver = reactor.listenTCP(
            0, Site(FaviconSite(icon_path)), interface='127.0.0.1'
        )
        try:
            port = webserver.getHost().port
            self.patch(
                self.icons, 'host_to_url', lambda host: f'http://127.0.0.1:{port}/'
            )
            result = await self.icons.fetch('deluge-torrent.org')
            assert result == icon
            assert not os.path.isfile(mock_mkstemp[1])
        finally:
            await webserver.stopListening()

    @pytest.mark.internet
    async def test_get_google_ico(self):
        # Google doesn't have any icon links
        # So instead we'll grab its favicon.ico
        icon = TrackerIcon(common.get_test_data_file('google.ico'))
        result = await self.icons.fetch('www.google.com')
        assert result == icon

    @pytest.mark.internet
    async def test_get_google_ico_hebrew(self):
        """Test that Google.co.il page is read as UTF-8"""
        icon = TrackerIcon(common.get_test_data_file('google.ico'))
        result = await self.icons.fetch('www.google.co.il')
        assert result == icon

    @pytest.mark.internet
    async def test_get_google_ico_with_redirect(self):
        # google.com redirects to www.google.com
        icon = TrackerIcon(common.get_test_data_file('google.ico'))
        result = await self.icons.fetch('google.com')
        assert result == icon

    @pytest.mark.internet
    @pytest.mark.skip(reason='Site removed favicon, new SNI test will be needed')
    async def test_get_seo_svg_with_sni(self):
        # seo using certificates with SNI support only
        icon = TrackerIcon(common.get_test_data_file('seo.svg'))
        result = await self.icons.fetch('www.seo.com')
        assert result == icon

    async def test_get_empty_string_tracker(self):
        result = await self.icons.fetch('')
        assert result is None

    async def test_invalid_host(self, mock_mkstemp):
        """Test that TrackerIcon can handle invalid hostname"""
        result = await self.icons.fetch('deluge.example.com')
        assert not result
        assert not os.path.isfile(mock_mkstemp[1])


# Content that is not valid UTF-8, to check it arrives unchanged.
ICON_CONTENT = b'\x89PNG\r\n\x1a\n\xff\xfe icon'
DAEMON_IP = '127.0.0.1'
CLIENT_IP = '127.0.0.2'


class SourceIPResource(Resource):
    """Records the source IP of each request."""

    def __init__(self):
        super().__init__()
        self.hosts = []

    def render(self, request):
        self.hosts.append(request.getClientAddress().host)
        request.setHeader(b'Content-Type', b'image/png')
        return ICON_CONTENT


@pytest.mark.usefixtures('daemon', 'client')
class TestTrackerIconsDaemonDownload:
    """Check tracker icons are downloaded by the daemon, not the client.

    The client (this process) connects from CLIENT_IP, while the daemon process
    connects from DAEMON_IP, so the web server sees who made the request.
    """

    @pytest.fixture(autouse=True)
    def client_source_ip(self, monkeypatch):
        sock = socket.socket()
        try:
            sock.bind((CLIENT_IP, 0))
        except OSError:
            pytest.skip(f'Cannot bind to {CLIENT_IP}')
        finally:
            sock.close()

        monkeypatch.setattr(
            twisted.web.client,
            'Agent',
            functools.partial(Agent, bindAddress=(CLIENT_IP, 0)),
        )

    @pytest_twisted.async_yield_fixture
    async def webserver(self):
        resource = SourceIPResource()
        root = Resource()
        root.putChild(b'favicon.png', resource)
        port = reactor.listenTCP(0, Site(root), interface=DAEMON_IP)
        url = f'http://{DAEMON_IP}:{port.getHost().port}/favicon.png'
        yield url, resource.hosts
        await port.stopListening()

    @pytest.fixture
    def icons(self, component):
        return TrackerIcons()

    async def test_download_through_daemon(
        self, webserver, icons, monkeypatch, tmp_path
    ):
        url, hosts = webserver
        # The server is on loopback, which is always downloaded by the client.
        # raising=False so the test fails on the source IP, not here, when the
        # daemon download is missing.
        monkeypatch.setattr(
            deluge.ui.client, '_is_loopback_url', lambda url: False, raising=False
        )
        filename = str(tmp_path / 'icon.png')

        result = await icons.download_page('tracker', filename, url)

        assert result == filename
        assert hosts == [DAEMON_IP]
        with open(filename, 'rb') as _file:
            assert _file.read() == ICON_CONTENT

    async def test_download_on_client_control(self, webserver, icons, tmp_path):
        """The client binds to CLIENT_IP, so the test can tell the two apart."""
        url, hosts = webserver
        filename = str(tmp_path / 'icon.png')

        result = await icons.download_page('tracker', filename, url)

        assert result == filename
        assert hosts == [CLIENT_IP]
        with open(filename, 'rb') as _file:
            assert _file.read() == ICON_CONTENT
