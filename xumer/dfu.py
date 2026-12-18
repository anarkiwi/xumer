"""The Atmel USB DFU bootloader protocol (Atmel doc 7618, section 4) over a Handle."""

import enum

import numpy as np

from xumer.errors import DfuError, Stalled, XumerError

CLASS_OUT = 0x21
CLASS_IN = 0xA1
INTERFACE = 0
COMMAND_FRAME = 32
SUFFIX_BYTES = 16
STATUS_BYTES = 6
BLOCK_BYTES = 256
ERASE_TIMEOUT_S = 10.0


class Request(enum.IntEnum):
    """DFU class requests (doc 7618 Table 4-1)."""

    DETACH = 0
    DNLOAD = 1
    UPLOAD = 2
    GETSTATUS = 3
    CLRSTATUS = 4
    GETSTATE = 5
    ABORT = 6


class DfuStatus(enum.IntEnum):
    """bStatus values (doc 7618 Table 4-5; errX there is ERR_X here)."""

    OK = 0x00
    ERR_TARGET = 0x01
    ERR_FILE = 0x02
    ERR_WRITE = 0x03
    ERR_ERASE = 0x04
    ERR_CHECK_ERASED = 0x05
    ERR_PROG = 0x06
    ERR_VERIFY = 0x07
    ERR_ADDRESS = 0x08
    ERR_NOTDONE = 0x09
    ERR_FIRMWARE = 0x0A
    ERR_VENDOR = 0x0B
    ERR_USBR = 0x0C
    ERR_POR = 0x0D
    ERR_UNKNOWN = 0x0E
    ERR_STALLEDPK = 0x0F


class DfuState(enum.IntEnum):
    """bState values (doc 7618 Table 4-6; dfuX-Y there is DFU_X_Y here)."""

    APP_IDLE = 0
    APP_DETACH = 1
    DFU_IDLE = 2
    DFU_DNLOAD_SYNC = 3
    DFU_DNBUSY = 4
    DFU_DNLOAD_IDLE = 5
    DFU_MANIFEST_SYNC = 6
    DFU_MANIFEST = 7
    DFU_MANIFEST_WAIT_RESET = 8
    DFU_UPLOAD_IDLE = 9
    DFU_ERROR = 10


def _name(cls, value):
    try:
        return cls(value).name
    except ValueError:
        return f"0x{value:02x}"


def _address_range(start, end):
    """start and end (inclusive) as sent in commands: high byte first."""
    return bytes([start >> 8, start & 0xFF, end >> 8, end & 0xFF])


def prog_start(start, end):
    """Id_prog_start for flash (doc 7618 4.6.1.1)."""
    return bytes([0x01, 0x00]) + _address_range(start, end)


def display(start, end, blank_check=False):
    """Id_display_data: read flash, or blank check (doc 7618 4.7)."""
    return bytes([0x03, 0x01 if blank_check else 0x00]) + _address_range(start, end)


CHIP_ERASE = bytes([0x04, 0x00, 0xFF])
START_JUMP_0 = bytes([0x04, 0x03, 0x01, 0x00, 0x00])


def program_payload(start, data):
    """DNLOAD data for one block: command frame, page alignment, data, suffix."""
    frame = prog_start(start, start + len(data) - 1).ljust(COMMAND_FRAME, b"\0")
    return frame + bytes(start % COMMAND_FRAME) + bytes(data) + bytes(SUFFIX_BYTES)


class Dfu:
    """Talks to the bootloader on an open handle."""

    def __init__(self, handle, clock, timeout):
        self.handle = handle
        self.clock = clock
        self.timeout = timeout
        self._block = 0

    def _dnload(self, data, timeout=None):
        block = self._block
        self._block = (self._block + 1) & 0xFFFF
        self.handle.control_out(
            CLASS_OUT, Request.DNLOAD, block, INTERFACE, bytes(data), timeout or self.timeout
        )

    def _upload(self, length):
        return self.handle.control_in(CLASS_IN, Request.UPLOAD, 0, INTERFACE, length, self.timeout)

    def get_status(self, timeout=None):
        """(bStatus, bwPollTimeOut ms, bState)."""
        raw = self.handle.control_in(
            CLASS_IN, Request.GETSTATUS, 0, INTERFACE, STATUS_BYTES, timeout or self.timeout
        )
        if len(raw) != STATUS_BYTES:
            raise DfuError(f"GETSTATUS returned {len(raw)} bytes")
        return raw[0], raw[1] | raw[2] << 8 | raw[3] << 16, raw[4]

    def clear_status(self):
        """DFU_CLRSTATUS: leave DFU_ERROR."""
        self.handle.control_out(CLASS_OUT, Request.CLRSTATUS, 0, INTERFACE, b"", self.timeout)

    def abort(self):
        """DFU_ABORT: back to DFU_IDLE."""
        self.handle.control_out(CLASS_OUT, Request.ABORT, 0, INTERFACE, b"", self.timeout)

    def wait_status(self, what, timeout=None, allowed=(DfuStatus.OK,)):
        """Poll GETSTATUS until the device is not busy; DfuError on an error status."""
        limit = self.clock.monotonic() + (timeout or self.timeout)
        while True:
            status, poll_ms, state = self.get_status(timeout)
            if state != DfuState.DFU_DNBUSY:
                break
            if self.clock.monotonic() >= limit:
                raise DfuError(f"{what}: still busy", status=status)
            self.clock.sleep(poll_ms / 1000)
        if status not in allowed:
            self.clear_status()
            raise DfuError(
                f"{what}: {_name(DfuStatus, status)} in {_name(DfuState, state)}", status=status
            )
        return status

    def erase(self):
        """Full chip erase (doc 7618 4.9); the only command allowed at first."""
        self._dnload(CHIP_ERASE)
        self.wait_status("erase", timeout=ERASE_TIMEOUT_S)

    def blank_check(self, start, end):
        """True when start..end (inclusive) reads erased."""
        self._dnload(display(start, end, blank_check=True))
        status = self.wait_status("blank check", allowed=(DfuStatus.OK, DfuStatus.ERR_CHECK_ERASED))
        if status == DfuStatus.ERR_CHECK_ERASED:
            self.clear_status()
            return False
        return True

    def program(self, start, data):
        """Write one block of at most BLOCK_BYTES at start."""
        self._dnload(program_payload(start, data))
        self.wait_status(f"program 0x{start:04x}")

    def read(self, start, length):
        """Read length bytes of flash from start."""
        self._dnload(display(start, start + length - 1))
        try:
            data = self._upload(length)
        except Stalled:
            self.wait_status(f"read 0x{start:04x}")
            raise
        if len(data) != length:
            raise DfuError(f"read 0x{start:04x}: {len(data)} of {length} bytes")
        self.wait_status(f"read 0x{start:04x}")
        return np.frombuffer(data, dtype=np.uint8)

    def start_application(self):
        """Start the application by a jump to 0 (doc 7618 4.10); the device leaves."""
        self._dnload(START_JUMP_0)
        try:
            self._dnload(b"")
        except XumerError:
            pass
