"""Test helpers: identify blocks and application images laid out from the spec."""

import hashlib
import types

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


class USBError(Exception):
    """Stand-in libusb error."""


USB1 = types.SimpleNamespace(
    USBError=USBError,
    TRANSFER_COMPLETED=0,
    TRANSFER_ERROR=1,
    TRANSFER_TIMED_OUT=2,
    TRANSFER_CANCELLED=3,
    TRANSFER_STALL=4,
    TRANSFER_NO_DEVICE=5,
)


class Wire:
    """libusb's side: submitted transfers complete in order with scripted replies.

    Without a reply an OUT transfer sends all its bytes and an IN transfer
    gets default. hang leaves transfers pending; stuck also ignores cancels.
    mute leaves only IN transfers pending, timed out at their libusb timeout
    unless stuck; control reads get control.
    """

    def __init__(
        self, replies=(), *, default=None, hang=False, stuck=False, mute=False, control=b""
    ):  # pylint: disable=too-many-arguments
        self.replies, self.default, self.control = list(replies), default, control
        self.hang, self.stuck, self.mute = hang or (stuck and not mute), stuck, mute
        self.pending, self.cancelled, self.most, self.now = [], 0, 0, 0.0

    def clock(self):
        """The wire's time, advanced by event handling."""
        return self.now

    def getTransfer(self):  # pylint: disable=invalid-name
        return Transfer(self)

    def controlRead(self, *args):  # pylint: disable=invalid-name
        del args
        return self.control

    def clearHalt(self, endpoint):  # pylint: disable=invalid-name
        del endpoint

    def handleEventsTimeout(self, tv):  # pylint: disable=invalid-name
        assert tv > 0
        self.now += tv
        if self.hang or not self.pending:
            return
        transfer = self.pending[0]
        if self.mute and transfer.out is None:
            if not self.stuck and self.now >= transfer.due:
                self.pending.pop(0)
                transfer.status, transfer.submitted = USB1.TRANSFER_TIMED_OUT, False
            return
        self.pending.pop(0)
        if self.replies:
            transfer.status, data = self.replies.pop(0)
        elif transfer.out is not None:
            transfer.status, data = USB1.TRANSFER_COMPLETED, transfer.out
        else:
            transfer.status, data = self.default or (USB1.TRANSFER_CANCELLED, b"")
        transfer.data = data[: transfer.size]
        transfer.submitted = False


class Transfer:
    """One libusb transfer."""

    def __init__(self, wire):
        self.wire, self.size, self.submitted, self.status, self.data = wire, 0, False, None, b""
        self.endpoint, self.out, self.timeout, self.due = None, None, 0.0, 0.0

    def setBulk(self, endpoint, size, timeout):  # pylint: disable=invalid-name
        assert timeout > 0
        self.endpoint, self.timeout = endpoint, timeout / 1000
        if isinstance(size, bytes):
            self.out, size = size, len(size)
        self.size = size

    def submit(self):
        self.submitted, self.due = True, self.wire.now + self.timeout
        self.wire.pending.append(self)
        self.wire.most = max(self.wire.most, len(self.wire.pending))

    def isSubmitted(self):  # pylint: disable=invalid-name
        return self.submitted

    def getStatus(self):  # pylint: disable=invalid-name
        return self.status

    def getActualLength(self):  # pylint: disable=invalid-name
        return len(self.data)

    def getBuffer(self):  # pylint: disable=invalid-name
        return bytearray(self.data) + bytearray(self.size - len(self.data))

    def cancel(self):
        self.wire.cancelled += 1
        if self.wire.stuck:
            return
        if self.wire.cancelled > 2 and not self.wire.hang:
            raise USBError("already done")
        self.wire.pending.remove(self)
        self.submitted, self.status = False, USB1.TRANSFER_CANCELLED
