"""Raw line commands against a shared EmuBus through the fake USB adapter.

Drive execution supplies the digital line states. USB transfers and the sniff
timer are synthetic. Line release polling assumes ideal electrical edges.
"""

import math
import struct

from xumer.constants import BUDGETS, Lines, Status
from xumer.emubus import C, CLOCKS_PER_US, D, R, READ_US, RISE_US
from xumer.fake import RELEASE_TIMEOUT_CLOCKS, FakeApp, FakeBoard

POLL_CLOCKS = BUDGETS["poll_clocks"]
POLL_US = POLL_CLOCKS / CLOCKS_PER_US
MAX_POLLS = math.ceil(RELEASE_TIMEOUT_CLOCKS / POLL_CLOCKS)


class RawApp(FakeApp):
    """Map virtual host time and raw output changes onto the drives' shared clock."""

    def _sync(self, at=None):
        bus = self.board.emu
        now = self.clock.now if at is None else at
        bus.idle(max(0, now - self.board.sampled) * 1e6)
        self.board.sampled = now
        if bus.out != self.outputs:
            if bus.out & R and not self.outputs & R:
                for drive in bus.drives.values():
                    drive.reset()
            bus.put(int(self.outputs))
        return bus

    def lines(self, at=None):
        bus = self._sync(at)
        seen = bus.lines()
        bus.t += READ_US
        return Lines(seen)

    def release(self):
        super().release()
        self._sync()

    def _op_lines_set(self, params):
        mask, value = params
        self.outputs = Lines((self.outputs & ~mask) | (value & mask))
        self._status(Status.ok, detail=int(self.outputs))

    def _wait(self, mask, value, us):
        bus = self._sync()
        start = bus.t
        met = bus.wait(mask, value, us) is not None
        elapsed = bus.t - start
        self.clock.sleep(elapsed / 1e6)
        self.board.sampled = self.clock.now
        return met, elapsed

    def _op_lines_wait(self, params):
        self.clock.sleep(RISE_US / 1e6)
        met, elapsed = self._wait(*params, self.running.timeout_s * 1e6)
        self._status(Status.ok if met else Status.timeout, detail=int(elapsed))

    def _pulse(self, line, us):
        self.outputs = Lines(line)
        self._sync()
        self.clock.sleep(max(READ_US, us) / 1e6)
        self.release()

    def _op_release_time(self, params):
        line, hold_us = struct.unpack("<BH", params)
        bit = 1 << line
        limit = self.running.timeout_s * 1e6
        self._pulse(bit, min(hold_us, limit))
        if hold_us > limit:
            self._status(Status.timeout)
            return
        for poll in range(1, MAX_POLLS + 1):
            self.clock.sleep((POLL_US - READ_US) / 1e6)
            if not self.lines() & bit:
                self._status(Status.ok, detail=poll * POLL_CLOCKS)
                return
        self._status(Status.timeout, detail=MAX_POLLS * POLL_CLOCKS)

    def _op_bus_reset(self, params):
        hold_ms, settle_ms = struct.unpack("<HH", params)
        if self.lines() & Lines.RESET:
            self._status(Status.bus_busy)
            return
        self._pulse(R, hold_ms * 1000)
        met, elapsed = self._wait(C | D, 0, settle_ms * 1000) if settle_ms else (True, 0)
        self._status(Status.ok if met else Status.timeout, detail=int(elapsed / 1000))


class EmuBoard(FakeBoard):
    """Fake USB board with raw lines backed by an already booted EmuBus."""

    app_type = RawApp
    emu = None
    sampled = None

    @classmethod
    def on_bus(cls, bus, clock=None):
        """Attach a full image on the host clock to bus."""
        board = cls.full(clock)
        board.emu = bus
        board.sampled = board.clock.now
        return board
