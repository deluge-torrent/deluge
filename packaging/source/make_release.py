#!/usr/bin/env python
#
# Copyright 2014 Calum Lind <calumlind@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import lzma
import os.path
import sys
from hashlib import sha256
from subprocess import check_output, run

sdist_formats = 'xztar'

version = check_output([sys.executable, '-m', 'setuptools_scm']).strip().decode()

# Create release archive
release_dir = f'dist/release-{version}'
print(f'Creating release archive for {version}')

run(
    [
        sys.executable,
        'setup.py',
        '--quiet',
        'egg_info',
        '--egg-base',
        '/tmp',
        'sdist',
        f'--formats={sdist_formats}',
        f'--dist-dir={release_dir}',
    ],
    check=True,
)


if sdist_formats == 'xztar':
    tarxz_path = os.path.join(release_dir, f'deluge-{version}.tar.xz')
else:
    # Compress release archive with xz
    tar_path = os.path.join(release_dir, f'deluge-{version}.tar')
    tarxz_path = tar_path + '.xz'
    print(f'Compressing tar ({tar_path}) with xz')
    with open(tar_path, 'rb') as tar_file, open(tarxz_path, 'wb') as xz_file:
        xz_file.write(lzma.compress(tar_file.read(), preset=9 | lzma.PRESET_EXTREME))

# Calculate shasum and add to sha256sums.txt
with open(tarxz_path, 'rb') as _file:
    sha256sum = f'{sha256(_file.read()).hexdigest()} {os.path.basename(tarxz_path)}'
with open(os.path.join(release_dir, 'sha256sums.txt'), 'w', encoding='utf-8') as _file:
    _file.write(sha256sum + '\n')

print(f'Complete: {release_dir}')
