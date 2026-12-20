"""Run portable firmware against host packets and optional shared IEC drives."""

import ctypes as ct
import pathlib
import shutil
import tempfile

from xumer.adapter import Adapter
from xumer.constants import (
    ABORT_REPLY_BYTES,
    BANK_BYTES,
    CLOCK_HZ,
    EP_IN,
    EP_OUT,
    REQUESTS,
    VENDOR_IN,
    Caps,
)
from xumer.emubus import CLOCKS_PER_US, R
from xumer.errors import Stalled, XumerTimeout
from xumer.fake import PORF, FakeApp, FakeBackend, FakeBoard, full_identity
from xumer.models import FakeClock

SAMPLE = ct.CFUNCTYPE(ct.c_uint8, ct.c_uint64, ct.c_uint8, ct.c_uint8)
LIBRARY = pathlib.Path(__file__).resolve().parents[1] / "firmware/build/host/engine.so"


def library():
    """Give each board its own C globals."""
    with tempfile.TemporaryDirectory() as folder:
        lib = ct.CDLL(shutil.copy(LIBRARY, folder))
    lib.bridge_poll.argtypes = [ct.c_uint64]
    lib.bridge_poll.restype = ct.c_uint64
    lib.bridge_init.argtypes = [ct.c_uint32, SAMPLE]
    lib.bridge_identify.argtypes = [ct.c_uint16]
    lib.bridge_out.argtypes = [ct.c_char_p, ct.c_uint]
    for func in (lib.bridge_in, lib.bridge_lines, lib.bridge_abort):
        func.argtypes = [ct.POINTER(ct.c_char)]
    for func in (lib.bridge_init, lib.bridge_identify, lib.bridge_lines, lib.bridge_abort):
        func.restype = None
    return lib


class PortableApp(FakeApp):  # pylint: disable=too-many-instance-attributes
    """One engine poll per virtual timer tick or packet, plus firmware fine time."""

    @property
    def caps(self):
        return Caps.raw | Caps.echo | Caps.iec | Caps.bus_reset

    def __init__(self, board, identify, reset_cause):
        super().__init__(board, identify, reset_cause)
        bus = board.emu
        self.origin = self.clock.now
        self.error = None
        self.lib = library()
        self.emu = bus
        self.start_us = bus.t if bus else 0
        self.callback = SAMPLE(self.sample) if bus else SAMPLE()
        self.lib.bridge_init(self.caps, self.callback)
        self.check()

    def sample(self, clocks, outputs, read):
        if self.error is None:
            try:
                bus = self.emu
                bus.t = self.start_us + clocks / CLOCKS_PER_US
                if bus.out != outputs:
                    if bus.out & R and not outputs & R:
                        for drive in bus.drives.values():
                            drive.reset()
                    bus.put(outputs)
                return bus.lines() if read else 0
            except BaseException as error:  # pylint: disable=broad-exception-caught
                self.error = error
        return 0

    def check(self):
        if self.error is not None:
            raise self.error

    def poll(self):
        now = round((self.clock.now - self.origin) * CLOCK_HZ)
        self.clock.now = self.origin + self.lib.bridge_poll(now) / CLOCK_HZ
        self.check()

    def abort(self):
        reply = ct.create_string_buffer(ABORT_REPLY_BYTES)
        self.lib.bridge_abort(reply)
        self.check()
        return reply.raw

    def control_in(self, request_type, request, value, length):
        if request_type == VENDOR_IN and request == REQUESTS["lines"] and not value and length == 2:
            reply = ct.create_string_buffer(length)
            self.lib.bridge_lines(reply)
            self.check()
            return reply.raw
        reply = super().control_in(request_type, request, value, length)
        if request == REQUESTS["identify"]:
            self.lib.bridge_identify(value)
        return reply

    def bulk_out(self, endpoint, data):
        if endpoint != EP_OUT:
            raise Stalled("no such endpoint")
        for start in range(0, len(data), BANK_BYTES):
            packet = data[start : start + BANK_BYTES]
            if not self.lib.bridge_out(packet, len(packet)):
                raise XumerTimeout("OUT banks full")
            self.poll()
        return len(data)

    def bulk_in(self, endpoint, length, timeout):
        if endpoint != EP_IN:
            raise Stalled("no such endpoint")
        deadline = self.clock.now + timeout
        packet = ct.create_string_buffer(BANK_BYTES)
        data = bytearray()
        while len(data) < length:
            size = self.lib.bridge_in(packet)
            if size < 0:
                if self.clock.now >= deadline:
                    raise XumerTimeout("no IN data in time")
                self.poll()
                continue
            data.extend(packet.raw[:size])
            if size < BANK_BYTES:
                break
        return bytes(data[:length])


class PortableBoard(FakeBoard):
    """USB enumeration from the fake board, commands from the portable engine."""

    app_type = PortableApp
    emu = None

    @classmethod
    def connect(cls, bus=None):
        board = cls(FakeClock(0), mode="off")
        board.emu = bus
        board.device = cls.app_type(board, full_identity(), PORF)
        return Adapter.open(backend=FakeBackend(board.clock, [board]), clock=board.clock, raw=True)
