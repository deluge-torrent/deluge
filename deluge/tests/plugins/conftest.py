# SPDX-License-Identifier: GPL-3.0-or-later WITH GPL-3.0-linking-exception

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import deluge.common
from deluge.pluginmanagerbase import _extract_archive, _PluginDirFinder


@pytest.fixture(scope='session')
def builtin_dist_info_dir(tmp_path_factory):
    """Session-scoped: build wheels for all built-in plugins into a tmp dir.

    Runs ``setuptools.build_meta.build_wheel`` for each built-in plugin
    so the plugin scanner can discover them without polluting the source tree.

    Returns the plugins/ Path containing all built .whl files.
    """
    plugins_dir = tmp_path_factory.mktemp('builtin_plugins')
    code = (
        'import sys, setuptools.build_meta; '
        'setuptools.build_meta.build_wheel(sys.argv[1])'
    )

    plugin_src_root = Path(deluge.common.resource_filename('deluge', 'plugins'))
    for plugin_dir in sorted(plugin_src_root.iterdir()):
        if not (plugin_dir / 'pyproject.toml').is_file():
            continue

        subprocess.run(
            [sys.executable, '-c', code, str(plugins_dir)],
            cwd=str(plugin_dir),
            check=True,
            capture_output=True,
        )
    return plugins_dir


@pytest.fixture()
def fake_whl(tmp_path):
    """Create a minimal .whl zip in a plugins directory.

    Includes a Python module (fake_plugin) with a resource file (config.ui)
    and entry points, so it can be used for both discovery and resource tests.

    Returns:
        plugins_dir, whl_path
    """
    metadata = (
        'Metadata-Version: 2.4\n'
        'Name: FakePlugin\n'
        'Version: 0.1\n'
        'Summary: A fake wheel plugin\n'
        'Author-email: Jane Doe <jane@example.com>\n'
        'License-Expression: GPL-3.0-or-later\n'
        'Project-URL: Homepage, https://example.com/fakeplugin\n'
        '\n'
        'Long description of FakePlugin.\n'
    )
    ep_txt = '[deluge.plugin.core]\nFakePlugin = fake_plugin:CorePlugin\n'
    plugins_dir = tmp_path / 'plugins'
    plugins_dir.mkdir()
    whl_path = plugins_dir / 'fakeplugin-0.1-py3-none-any.whl'

    with zipfile.ZipFile(whl_path, 'w') as zf:
        zf.writestr('fakeplugin-0.1.dist-info/METADATA', metadata)
        zf.writestr('fakeplugin-0.1.dist-info/entry_points.txt', ep_txt)
        zf.writestr('fake_plugin/__init__.py', '')
        zf.writestr('fake_plugin/config.ui', '<ui/>')
        zf.writestr('fake_plugin/data/script.js', 'console.log("test");')

    return plugins_dir, whl_path


@pytest.fixture()
def fake_egg(tmp_path):
    """Create a minimal bdist_egg zip in a plugins directory.

    Includes a Python module (fake_plugin) with a resource file (config.ui)
    and entry points, so it can be used for both discovery and resource tests.

    Returns:
        plugins_dir, egg_path
    """
    pkg_info = 'Metadata-Version: 1.0\nName: FakePlugin\nVersion: 0.1\n'
    ep_txt = '[deluge.plugin.core]\nFakePlugin = fake_plugin:CorePlugin\n'
    plugins_dir = tmp_path / 'plugins'
    plugins_dir.mkdir()
    egg_path = plugins_dir / 'FakePlugin-0.1-py3.egg'

    with zipfile.ZipFile(egg_path, 'w') as zf:
        zf.writestr('EGG-INFO/PKG-INFO', pkg_info)
        zf.writestr('EGG-INFO/entry_points.txt', ep_txt)
        zf.writestr('fake_plugin/__init__.py', '')
        zf.writestr('fake_plugin/config.ui', '<ui/>')
        zf.writestr('fake_plugin/data/script.js', 'console.log("test");')

    return plugins_dir, egg_path


@pytest.fixture()
def installed_fake_plugin(fake_egg, tmp_path):
    """Extract fake_egg and register it via _PluginDirFinder on sys.meta_path.

    Yields with fake_plugin importable via importlib.resources, then cleans up.
    """
    _, egg_path = fake_egg
    dest = tmp_path / 'extracted'
    _extract_archive(egg_path, dest)

    finder = _PluginDirFinder(dest)
    sys.meta_path.insert(0, finder)
    # Evict any cached module so the import goes through our finder
    sys.modules.pop('fake_plugin', None)
    yield
    sys.meta_path.remove(finder)
    sys.modules.pop('fake_plugin', None)
