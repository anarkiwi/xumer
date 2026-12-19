"""Test helpers: identify blocks and application images laid out from the spec."""

import hashlib

import numpy as np

from xumer import hexfile
from xumer.fake import FakeBoard
from xumer.spec import SPEC_DIGEST

BUILD_A = "aa" * 20
BUILD_B = "bb" * 20
FULL_CAPS = 0x71F


def identify_bytes(build_id=BUILD_A, kind=0, caps=1, major=0, minor=1, digest=SPEC_DIGEST):
    """An identify block laid out as docs/spec/usb.md gives it, byte by byte."""
    block = bytearray(64)
    block[0:4] = b"XUMR"
    block[4], block[5] = major, minor
    block[6:8] = (64).to_bytes(2, "little")
    block[8:16] = caps.to_bytes(8, "little")
    block[16], block[17] = 0, 1
    block[18:20] = (0).to_bytes(2, "little")
    block[20] = kind
    block[21] = 1
    block[24:28] = (16_000_000).to_bytes(4, "little")
    block[28:48] = bytes.fromhex(build_id)
    block[48:56] = digest
    block[56], block[57], block[58] = 32, 32, 2
    return bytes(block)


def image_data(build_id=BUILD_A, size=1500, offset=700, **kwargs):
    """Application bytes with code-like filler and an identify block at offset."""
    seed = int.from_bytes(hashlib.sha256(build_id.encode()).digest()[:4], "little")
    data = np.random.default_rng(seed).integers(0, 255, size, dtype=np.uint8)
    data[data == ord("X")] = 0
    data[offset : offset + 64] = np.frombuffer(identify_bytes(build_id, **kwargs), np.uint8)
    return data


def write_hex(path, data):
    """Write data at address 0 as an Intel HEX file."""
    path.write_text(hexfile.dump(data), encoding="ascii")
    return path


def full_board(clock, build_id=BUILD_A, **iec):
    """A board running the full image of build_id, its IEC bus set from iec."""
    board = FakeBoard(clock, image=hexfile.parse(hexfile.dump(full_data(build_id))))
    for name, value in iec.items():
        setattr(board.iec, name, value)
    return board


def full_data(build_id=BUILD_A):
    """Application bytes of a full image."""
    return image_data(build_id, kind=1, caps=FULL_CAPS)


def drive_board(clock, drives=None, **iec):
    """A powered full-image board with FakeDrives, by device number and model."""
    from xumer.fakedrive import FakeDrive  # pylint: disable=import-outside-toplevel

    iec.setdefault("powered", True)
    board = full_board(clock, **iec)
    drives = {8: "1571", 9: "1581", 10: "1541"} if drives is None else drives
    board.iec.devices = {dev: FakeDrive(model) for dev, model in drives.items()}
    return board
