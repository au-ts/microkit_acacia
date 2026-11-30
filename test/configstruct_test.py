# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import pytest

from acacia import ConfigStruct


class TestValidConfigStructTopLevel:
    """
    Make sure that the ConfigStruct class behaves as expected, before
    any resolution happens.
    """

    def test_empty_rejects_fields(self):
        with pytest.raises(ValueError, match="Empty config"):
            ConfigStruct({"foo": "bar"}, empty=True)

    bad_complex = ("🥹 oh no", "über", "🍝", "👩🏻‍⚖️", "⍗⌃")
    many_bad_utf16 = (chr(i) for i in range(256, 0x100000, 10))

    def test_nonascii_str_value_rejected_complex(self):
        for bad in self.bad_complex:
            with pytest.raises(ValueError, match="Config struct strings"):
                ConfigStruct({"An invalid value is": bad})

    def test_nonascii_str_key_rejected_complex(self):
        for bad in self.bad_complex:
            with pytest.raises(ValueError, match="Struct field names"):
                ConfigStruct({bad: "is an invalid key"})

    def test_nonascii_str_value_rejected_utf16(self):
        for bad in self.many_bad_utf16:
            with pytest.raises(ValueError, match="Config struct strings"):
                ConfigStruct({"An invalid value is": bad})

    def test_nonascii_str_key_rejected_utf16(self):
        for bad in self.many_bad_utf16:
            with pytest.raises(ValueError, match="Struct field names"):
                ConfigStruct({bad: "is an invalid key"})
