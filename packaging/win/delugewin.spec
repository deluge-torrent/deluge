# -*- mode: python -*-
import os

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

datas = []
binaries = []
hiddenimports = ['pygame', 'ifaddr']

# Collect Meta Data
datas += copy_metadata('deluge', recursive=True)
datas += copy_metadata('service-identity', recursive=True)

# Add Deluge Hidden Imports
hiddenimports += collect_submodules('deluge')

# attrs 26.2 imports its submodules on first use, which PyInstaller cannot detect.
# Twisted needs them to start.
hiddenimports += collect_submodules('attr')
hiddenimports += collect_submodules('attrs')

# Add stdlib as Hidden Imports.
# This is filtered list that excludes some common examples or stuff not useful in
# plugins (such as tty, mailbox, turtledemo etc.).
# It is safe to assume that 90% of that list would already be included anyway.
stdlib = [
    'string',
    're',
    'unicodedata',
    'struct',
    'codecs',
    'datetime',
    'zoneinfo',
    'calendar',
    'collections',
    'array',
    'weakref',
    'types',
    'copy',
    'enum',
    'numbers',
    'math',
    'cmath',
    'decimal',
    'fractions',
    'random',
    'statistics',
    'itertools',
    'functools',
    'operator',
    'pathlib',
    'fileinput',
    'stat',
    'tempfile',
    'glob',
    'fnmatch',
    'shutil',
    'pickle',
    'copyreg',
    'shelve',
    'marshal',
    'dom',
    'sqlite3',
    'zlib',
    'gzip',
    'bz2',
    'lzma',
    'csv',
    'hashlib',
    'hmac',
    'secrets',
    'os',
    'io',
    'time',
    'logging',
    'platform',
    'errno',
    'queue',
    'socket',
    'ssl',
    'email',
    'json',
    'mimetypes',
    'base64',
    'binhex',
    'binascii',
    'quopri',
    'uu',
    'html',
    'xml',
    'urllib',
    'http',
    'ftplib',
    'smtplib',
    'uuid',
    'xmlrpc.client',
    'ipaddress',
    'locale',
    'sys',
]
for module in stdlib:
    hiddenimports += collect_submodules(module, filter=lambda name: 'test' not in name)

# Add Hidden Imports for Plugins
hiddenimports += collect_submodules('twisted', filter=lambda name: 'test' not in name)
datas += copy_metadata('twisted', recursive=True)

# Copy UI/Plugin and translation files to where pyinstaller expects
package_data = collect_data_files('deluge')
datas += package_data
# Workaround for Console UI files not being included in package data
datas += [('../../deluge/ui/console', 'deluge/ui/console')]

icon = [src for src, dest in package_data if src.endswith('deluge.ico')][0]

# List of executables to produce
executables = [
    {
        'name': 'deluge',
        'entry_point': 'deluge.ui.ui_entry:start_ui',
        'console': False,
        'gtk': True,
    },
    {
        'name': 'deluge-gtk',
        'entry_point': 'deluge.ui.gtk3:start',
        'console': False,
        'gtk': True,
    },
    {
        'name': 'deluge-debug',
        'entry_point': 'deluge.ui.ui_entry:start_ui',
        'console': True,
        'gtk': True,
    },
    {
        'name': 'deluge-console',
        'entry_point': 'deluge.ui.console:start',
        'console': True,
        'gtk': False,
    },
    {
        'name': 'deluged',
        'entry_point': 'deluge.core.daemon_entry:start_daemon',
        'console': False,
        'gtk': False,
    },
    {
        'name': 'deluged-debug',
        'entry_point': 'deluge.core.daemon_entry:start_daemon',
        'console': True,
        'gtk': False,
    },
    {
        'name': 'deluge-web-debug',
        'entry_point': 'deluge.ui.web:start',
        'console': True,
        'gtk': False,
    },
    {
        'name': 'deluge-web',
        'entry_point': 'deluge.ui.web:start',
        'console': False,
        'gtk': False,
    },
]

entrypoint_dir = os.path.join(workpath, 'entrypoints')
os.makedirs(entrypoint_dir, exist_ok=True)

analysis = {}
exe = {}
coll = []

# Perform analysis
for d in executables:
    name = d['name']
    module, func = d['entry_point'].split(':')
    ext = '.py' if d['console'] else '.pyw'
    script_path = os.path.join(entrypoint_dir, f'{name}-script{ext}')
    with open(script_path, 'w', encoding='utf-8') as f:
        f.write(
            'import re\n'
            'import sys\n'
            f'from {module} import {func}\n'
            '\n'
            "if __name__ == '__main__':\n"
            "    sys.argv[0] = re.sub(r'(-script\\.pyw?|\\.exe)?$', '', sys.argv[0])\n"
            f'    sys.exit({func}())\n'
        )

    runtime_hooks = []
    if d['gtk']:
        runtime_hooks += [os.path.join(SPECPATH, 'pyi_rth_gtk_csd.py')]

    analysis[name] = Analysis(
        [script_path],
        pathex=[],
        binaries=binaries,
        datas=datas,
        hiddenimports=hiddenimports,
        hookspath=[],
        hooksconfig={},
        runtime_hooks=runtime_hooks,
        excludes=[],
        win_no_prefer_redirects=False,
        win_private_assemblies=False,
        cipher=None,
        noarchive=False,
    )

# Executable
for d in executables:
    name = d['name']
    exe[name] = EXE(
        PYZ(analysis[name].pure, analysis[name].zipped_data, cipher=None),
        analysis[name].scripts,
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        icon=icon,
        console=d['console'],
        disable_windowed_traceback=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )

# Collect
for d in executables:
    name = d['name']
    coll += (
        exe[name],
        analysis[name].binaries,
        analysis[name].zipfiles,
        analysis[name].datas,
    )

COLLECT(*coll, strip=False, upx=True, upx_exclude=[], name='Deluge')
