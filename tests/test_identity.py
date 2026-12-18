"""Identify, status and abort block decoding."""

import pytest

from tests.helpers import BUILD_A, identify_bytes
from xumer.constants import Caps
from xumer.errors import ProtocolError
from xumer.identity import caps_names, parse_abort, parse_identify, parse_status


def test_identify_fields():
    raw = bytearray(identify_bytes(kind=1, caps=(1 << 0) | (1 << 4)))
    raw[59] = 0x08
    raw[60] = 1
    ident = parse_identify(bytes(raw), serial="S1")
    assert ident.protocol == (0, 1)
    assert ident.caps == Caps.dfu_entry | Caps.iec
    assert ident.build_id == BUILD_A
    assert ident.image_kind_name == "full"
    assert ident.clock_hz == 16_000_000
    assert ident.banks == (32, 32, 2)
    assert ident.reset_cause == 0x08
    assert ident.dirty
    fields = ident.as_dict()
    assert fields["caps"] == ["dfu_entry", "iec"]
    assert fields["serial"] == "S1"
    assert fields["reset_cause"] == "0x08"


def test_identify_unknown_kind_is_numbered():
    assert parse_identify(identify_bytes(kind=7)).image_kind_name == "7"


@pytest.mark.parametrize(
    "raw",
    [
        identify_bytes()[:63],
        b"XUMQ" + identify_bytes()[4:],
        identify_bytes()[:6] + (63).to_bytes(2, "little") + identify_bytes()[8:],
    ],
)
def test_identify_rejects(raw):
    with pytest.raises(ProtocolError):
        parse_identify(raw)


def test_status_and_abort():
    raw = b"XS" + bytes([0x26, 0x05, 0x34, 0x12, 1, 2]) + (7).to_bytes(4, "little") + b"\0" * 4
    status = parse_status(raw)
    assert (status.op, status.code, status.tag, status.count) == (0x26, 5, 0x1234, 7)
    assert status.name == "not_supported"
    assert parse_status(raw[:3] + b"\x77" + raw[4:]).name == "0x77"
    with pytest.raises(ProtocolError):
        parse_status(b"XQ" + raw[2:])
    with pytest.raises(ProtocolError):
        parse_status(raw[:15])
    abort = parse_abort(bytes([7, 0, 0x27, 1, 9, 0, 0, 0]))
    assert (abort.tag, abort.op, abort.was_running, abort.count) == (7, 0x27, True, 9)
    with pytest.raises(ProtocolError):
        parse_abort(b"\0" * 7)


def test_caps_names_order():
    assert caps_names(Caps.trace_sniff | Caps.echo) == ["echo", "trace_sniff"]
