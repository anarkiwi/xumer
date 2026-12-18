"""A fake USB layer: a simulated ZoomFloppy with xumer's minimal image, the DFU
bootloader and the upstream firmware, on a virtual clock, with fault injection.
"""

import struct

import numpy as np

from xumer import hexfile
from xumer.backend import Backend, DeviceInfo, Handle
from xumer.constants import (
    APP_MAX_BYTES,
    COMMAND_MAGIC,
    DFU_PID,
    DFU_VID,
    EP_IN,
    EP_OUT,
    IDENTIFY_BYTES,
    PID,
    PRODUCT,
    REQUESTS,
    STATUS_MAGIC,
    TIMING,
    UPSTREAM_PID,
    UPSTREAM_VID,
    VENDOR_IN,
    VENDOR_OUT,
    VID,
    Status,
)
from xumer.dfu import COMMAND_FRAME, SUFFIX_BYTES, DfuState, DfuStatus, Request
from xumer.errors import Disconnected, Stalled, XumerTimeout

WDRF = 0x08
PORF = 0x01
COMMAND = struct.Struct("<HBBHBBIII")
STATUS = struct.Struct("<HBBHBBII")
ENUMERATION_GUARD_S = TIMING["enumeration_guard_ms"] / 1000


class FakeClock:
    """Virtual time: sleep advances it."""

    def __init__(self, start=1000.0):
        self.now = start

    def monotonic(self):
        """Current virtual time."""
        return self.now

    def sleep(self, seconds):
        """Advance virtual time."""
        self.now += max(seconds, 0.0)


class FakeApp:
    """xumer's minimal image as the host sees it."""

    def __init__(self, board, identify, reset_cause):
        self.board = board
        self.vid, self.pid = VID, PID
        self.product = board.product
        self.serial = board.serial
        block = bytearray(identify)
        block[59] = reset_cause
        self.identify_block = bytes(block)
        self.identified = False
        self.version_ok = False
        self.queue = []

    def control_in(self, request_type, request, value, length):
        """Vendor IN requests."""
        faults = self.board.faults
        if request_type == VENDOR_IN and request == REQUESTS["identify"] and length == 64:
            if "identify_stall" in faults:
                raise Stalled("identify stalled")
            self.identified = True
            self.version_ok = value >> 8 == self.identify_block[4]
            block = self.identify_block
            if "bad_magic" in faults:
                block = b"NOPE" + block[4:]
            return block
        if request_type == VENDOR_IN and request == REQUESTS["abort"] and length == 8:
            running = bool(self.queue)
            self.queue.clear()
            return struct.pack("<HBBI", 0, 0, int(running), 0)
        raise Stalled(f"request 0x{request:02x} stalled")

    def control_out(self, request_type, request, value, data):
        """Vendor OUT requests and CLEAR_FEATURE."""
        if request_type == 0x02 and request == 0x01:
            return 0
        if request_type != VENDOR_OUT or data:
            raise Stalled("stalled")
        if request == REQUESTS["enter_dfu"] and value == REQUESTS["dfu_magic"]:
            if "no_enter" not in self.board.faults:
                self.board.switch("bootloader", self.board.dfu_delay)
            return 0
        if request == REQUESTS["reboot"] and value == REQUESTS["reboot_magic"]:
            self.board.switch("app", self.board.reboot_delay, reset_cause=WDRF)
            return 0
        raise Stalled("stalled")

    def bulk_out(self, endpoint, data):
        """A command header (OUT data is discarded as the firmware does)."""
        if endpoint != EP_OUT:
            raise Stalled("no such endpoint")
        if len(data) < COMMAND.size:
            return len(data)
        magic, op, _, tag, _, _, _, in_len, _ = COMMAND.unpack_from(data)
        if magic != COMMAND_MAGIC:
            code = Status.bad_request
        elif not self.identified:
            code = Status.not_identified
        elif not self.version_ok:
            code = Status.version
        else:
            code = Status.not_supported
        if "drop_status" in self.board.faults:
            return len(data)
        if in_len:
            self.queue.append(b"")
        self.queue.append(STATUS.pack(STATUS_MAGIC, op, code, tag, 0, 0, 0, 0))
        return len(data)

    def bulk_in(self, endpoint, length):
        """The next queued IN packet."""
        if endpoint != EP_IN:
            raise Stalled("no such endpoint")
        if not self.queue:
            raise XumerTimeout("no IN data")
        return self.queue.pop(0)[:length]


class FakeBootloader:
    """The factory DFU bootloader (doc 7618) over the board's flash."""

    def __init__(self, board):
        self.board = board
        self.vid, self.pid = DFU_VID, DFU_PID
        self.product = None
        self.serial = None
        self.secure = True
        self.status = DfuStatus.OK
        self.state = DfuState.DFU_IDLE
        self.upload = None
        self.start = False
        self.busy = 1 if "busy_once" in board.faults else 0

    def _fail(self, status):
        self.status = status
        self.state = DfuState.DFU_ERROR

    def control_out(self, request_type, request, value, data):
        """DNLOAD, CLRSTATUS and ABORT."""
        del value
        if request_type != 0x21:
            raise Stalled("not a DFU class request")
        if request in (Request.CLRSTATUS, Request.ABORT):
            self.status, self.state = DfuStatus.OK, DfuState.DFU_IDLE
            return 0
        if request != Request.DNLOAD:
            raise Stalled("unsupported DFU request")
        data = bytes(data)
        if not data:
            if self.start and "no_start" not in self.board.faults:
                self.board.switch("app", self.board.start_delay, reset_cause=0)
            return 0
        self._command(data)
        return len(data)

    def _command(self, data):
        faults = self.board.faults
        if data[:3] == b"\x04\x00\xff":
            if "erase_fails" in faults:
                self._fail(DfuStatus.ERR_ERASE)
                return
            self.board.flash[:] = 0xFF
            self.secure = False
            return
        if data[:2] == b"\x04\x03":
            self.start = True
            return
        if self.secure:
            self._fail(DfuStatus.ERR_WRITE)
            return
        start, end = (data[2] << 8) | data[3], (data[4] << 8) | data[5]
        if end < start or end >= APP_MAX_BYTES:
            self._fail(DfuStatus.ERR_ADDRESS)
            return
        if data[:2] == b"\x01\x00":
            offset = COMMAND_FRAME + start % COMMAND_FRAME
            payload = np.frombuffer(data[offset : len(data) - SUFFIX_BYTES], dtype=np.uint8)
            if payload.size != end - start + 1:
                self._fail(DfuStatus.ERR_FILE)
                return
            self.board.flash[start : end + 1] = payload
            if "corrupt_write" in faults:
                self.board.flash[start] ^= 0x01
            return
        if data[:2] == b"\x03\x00":
            self.upload = (start, end)
            return
        if data[:2] == b"\x03\x01":
            if "blank_fails" in faults or (self.board.flash[start : end + 1] != 0xFF).any():
                self._fail(DfuStatus.ERR_CHECK_ERASED)
            return
        raise Stalled("unknown command")

    def control_in(self, request_type, request, value, length):
        """GETSTATUS, GETSTATE and UPLOAD."""
        del value
        if request_type != 0xA1:
            raise Stalled("not a DFU class request")
        if request == Request.GETSTATUS:
            if self.busy:
                self.busy -= 1
                return bytes([DfuStatus.OK, 5, 0, 0, DfuState.DFU_DNBUSY, 0])[:length]
            return bytes([self.status, 0, 0, 0, self.state, 0])[:length]
        if request == Request.GETSTATE:
            return bytes([self.state])[:length]
        if request == Request.UPLOAD and self.upload is not None:
            start, end = self.upload
            self.upload = None
            return self.board.flash[start : end + 1].tobytes()[:length]
        raise Stalled("unsupported DFU request")

    def bulk_out(self, endpoint, data):
        """The bootloader has no bulk endpoints."""
        raise Stalled(f"no endpoint 0x{endpoint:02x} ({len(data)} bytes)")

    def bulk_in(self, endpoint, length):
        """The bootloader has no bulk endpoints."""
        raise Stalled(f"no endpoint 0x{endpoint:02x} ({length} bytes)")


class FakeUpstream(FakeBootloader):
    """Other firmware with the upstream ID: it answers nothing xumer asks."""

    def __init__(self, board):
        super().__init__(board)
        self.vid, self.pid = UPSTREAM_VID, UPSTREAM_PID
        self.product = "upstream"

    def control_out(self, request_type, request, value, data):
        raise Stalled("stalled")

    def control_in(self, request_type, request, value, length):
        raise Stalled("stalled")


class FakeBoard:
    """One adapter: its flash, and which program is on the bus."""

    def __init__(self, clock, *, mode="app", image=None, serial="0123456789ABCDEF0123", bus=1):
        self.clock = clock
        self.serial = serial
        self.product = PRODUCT
        self.bus = bus
        self.address = 1
        self.flash = np.full(APP_MAX_BYTES, 0xFF, dtype=np.uint8)
        if image is not None:
            self.flash[:] = image.data
        self.faults = set()
        self.dfu_delay = 1.0
        self.start_delay = 1.0
        self.reboot_delay = 1.0
        self.authorized = True
        self.waiting = None
        self.device = None
        self._pending = None
        self._become(mode, PORF)

    def _become(self, mode, reset_cause):
        self.address += 1
        self.waiting = None
        if mode == "app":
            try:
                identify = hexfile.find_identity(self.flash).raw
            except hexfile.HexError:
                identify = None
            if identify is None or "app_hangs" in self.faults:
                self.device = None
                return
            if not self.authorized:
                self.device = None
                self.waiting = mode
                self._pending = (self.clock.now + ENUMERATION_GUARD_S, "bootloader", 0)
                return
            self.device = FakeApp(self, identify[:IDENTIFY_BYTES], reset_cause)
        elif mode == "bootloader":
            self.device = FakeBootloader(self) if self.authorized else None
            self.waiting = None if self.authorized else mode
        elif mode == "upstream":
            self.device = FakeUpstream(self)
        else:
            self.device = None

    def switch(self, mode, delay, reset_cause=0):
        """Leave the bus now and come back as mode after delay seconds."""
        self.device = None
        self._pending = (self.clock.now + delay, mode, reset_cause)

    def authorize(self):
        """Let the device that came up unauthorized be used."""
        waiting = self.waiting
        self.authorized = True
        if waiting is not None:
            self._pending = None
            self._become(waiting, 0)

    def present(self):
        """The device on the bus now, after any due transition."""
        if self._pending is not None and self.clock.now >= self._pending[0]:
            _, mode, cause = self._pending
            self._pending = None
            self._become(mode, cause)
            self.present()
        return self.device

    def info(self):
        """DeviceInfo of the device on the bus, or None."""
        device = self.present()
        if device is None:
            return None
        return DeviceInfo(device.vid, device.pid, self.bus, self.address)


class FakeHandle(Handle):
    """An open fake device; Disconnected once it has left the bus."""

    def __init__(self, board, device, info):
        self.board = board
        self.device = device
        self.info = info
        self.claimed = set()
        self.closed = False

    def _live(self):
        if self.closed:
            raise Disconnected("handle closed")
        if self.board.present() is not self.device:
            raise Disconnected(f"{self.info.ident} left the bus")
        return self.device

    def product(self):
        return self._live().product

    def serial(self):
        return self._live().serial

    def claim(self, interface=0):
        self._live()
        self.claimed.add(interface)

    def release(self, interface=0):
        self.claimed.discard(interface)

    def control_in(self, request_type, request, value, index, length, timeout):
        del index, timeout
        return bytes(self._live().control_in(request_type, request, value, length))

    def control_out(self, request_type, request, value, index, data, timeout):
        del index, timeout
        return self._live().control_out(request_type, request, value, bytes(data))

    def bulk_in(self, endpoint, length, timeout):
        del timeout
        return bytes(self._live().bulk_in(endpoint, length))

    def bulk_out(self, endpoint, data, timeout):
        del timeout
        return self._live().bulk_out(endpoint, bytes(data))

    def close(self):
        self.closed = True


class FakeBackend(Backend):
    """Fake boards on a fake bus."""

    def __init__(self, clock, boards=()):
        self.clock = clock
        self.boards = list(boards)
        self.opened = []
        self.closed = False

    def devices(self):
        return [info for info in (board.info() for board in self.boards) if info is not None]

    def open(self, info):
        for board in self.boards:
            if board.info() == info:
                handle = FakeHandle(board, board.present(), info)
                self.opened.append(handle)
                return handle
        raise Disconnected(f"{info.ident} is gone")

    def close(self):
        self.closed = True
