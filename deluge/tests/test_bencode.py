#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

import pytest

from deluge import bencode

from . import common


class TestBencode:
    def test_bencode_unicode_metainfo(self):
        filename = common.get_test_data_file('test.torrent')
        with open(filename, 'rb') as _file:
            metainfo = bencode.bdecode(_file.read())[b'info']
        bencode.bencode({b'info': metainfo})

    def test_bencode_unicode_value(self):
        assert bencode.bencode(b'abc') == b'3:abc'
        assert bencode.bencode('abc') == b'3:abc'

    def test_bdecode(self):
        assert bencode.bdecode(b'3:dEf') == b'dEf'
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode('dEf')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'dEf')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode({'dEf': 123})

    def test_bdecode_negative(self):
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd-4:e')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd-0:i1ee')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd-1:i1ee')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b' 3:abc')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b' +3:abc')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd 3:abci1ee')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd+3:abci1ee')

    def test_bdecode_truncated_string(self):
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'5:ab')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'l5:abe')

    def test_bdecode_trailing_data(self):
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'i1eXYZ')
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(b'd3:foo3:bareXYZ')

    def test_bencode_recursion_decode(self):
        nesting_level = 200
        data = b'l' * nesting_level + b'i1e' + b'e' * nesting_level
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(data)
        dict_data = b'd1:a' * nesting_level + b'i1e' + b'e' * nesting_level
        with pytest.raises(bencode.BTFailure):
            bencode.bdecode(dict_data)

    def test_bencode_recursion_encode(self):
        obj = 'a'
        for _ in range(200):
            obj = [obj]
        with pytest.raises(bencode.BTFailure):
            bencode.bencode(obj)
        dict_obj = 'a'
        for _ in range(200):
            dict_obj = {'a': dict_obj}
        with pytest.raises(bencode.BTFailure):
            bencode.bencode(dict_obj)
