"""Intel HEX parsing, the identify template search and the hex check tool."""

import numpy as np
import pytest

from tests.helpers import BUILD_A, identify_bytes, image_data, write_hex
from xumer import hexfile


def test_round_trip():
    data = image_data()
    image = hexfile.parse(hexfile.dump(data))
    assert image.end == data.size
    assert np.array_equal(image.data[: data.size], data)
    assert (image.data[data.size :] == 0xFF).all()
    assert image.identity().build_id == BUILD_A


def rec(kind, address, payload):
    """One Intel HEX record line."""
    body = bytes([len(payload), address >> 8, address & 0xFF, kind]) + bytes(payload)
    return ":" + body.hex().upper() + f"{-sum(body) & 0xFF:02X}"


def test_extended_addresses():
    text = "\n".join(
        [
            rec(2, 0, b"\x10\x00"),
            rec(0, 0, b"\x42"),
            rec(4, 0, b"\x00\x00"),
            rec(0, 0x10, b"\x99"),
            rec(1, 0, b""),
        ]
    )
    image = hexfile.parse(text, limit=0x10020)
    assert image.data[0x10000] == 0x42
    assert image.data[0x10] == 0x99


@pytest.mark.parametrize(
    "text,message",
    [
        ("0100000042BD\n:00000001FF\n", "not an Intel HEX"),
        (":01000000ZZBD\n:00000001FF\n", "bad hex"),
        (":0200000042BD\n:00000001FF\n", "length"),
        (":0100000042BE\n:00000001FF\n", "checksum"),
        (":0100000042BD\n", "no end"),
        (":00000001FF\n:0100000042BD\n", "after the end"),
        (":0100000042BD\n:0100000042BD\n:00000001FF\n", "overlapping"),
        (rec(7, 0, b"\x42") + "\n:00000001FF\n", "unknown record"),
        (rec(0, 0x7000, b"\x42") + "\n:00000001FF\n", "outside"),
    ],
)
def test_rejects(text, message):
    with pytest.raises(hexfile.HexError, match=message):
        hexfile.parse(text)


def test_start_records_ignored():
    assert hexfile.parse(":0400000300000000F9\n:00000001FF\n").end == 0


def test_identity_search():
    data = image_data()
    data[100:104] = list(b"XUMR")
    assert hexfile.find_identity(data).build_id == BUILD_A
    two = np.concatenate([data, np.frombuffer(identify_bytes(), np.uint8)])
    with pytest.raises(hexfile.HexError, match="found 2"):
        hexfile.find_identity(two)
    wrong_board = bytearray(identify_bytes())
    wrong_board[21] = 9
    with pytest.raises(hexfile.HexError, match="found 0"):
        hexfile.find_identity(np.frombuffer(bytes(wrong_board), np.uint8))
    with pytest.raises(hexfile.HexError, match="too small"):
        hexfile.find_identity(np.zeros(10, np.uint8))


def test_load_errors(tmp_path):
    with pytest.raises(hexfile.HexError):
        hexfile.load(tmp_path / "missing.hex")


def test_main(tmp_path, capsys):
    path = write_hex(tmp_path / "a.hex", image_data())
    assert hexfile.main([str(path), "--kind", "minimal", "--build-id", BUILD_A.upper()]) == 0
    assert "kind minimal" in capsys.readouterr().out
    assert hexfile.main([str(path), "--kind", "full"]) == 1
    assert hexfile.main([str(path), "--build-id", "00" * 20]) == 1
    assert "build id" in capsys.readouterr().err
    assert hexfile.main([str(tmp_path / "none.hex")]) == 1
