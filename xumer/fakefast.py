"""Transaction-level drive code for FakeAdapter's timed-transport models (docs/spec/host-api.md).

A FastDrive stands for drive code a client uploaded: it answers fast_open
and fast_close, sends its tx bytes and keeps what it receives. Faults: it
can be absent (no SYNC: timeout) or stop answering after some bytes.
"""

import dataclasses

from xumer.constants import BUDGETS, Op, Status, StatusFlag
from xumer.fake import Outcome
from xumer.spec import SPEC

BURST = BUDGETS["burst_bytes"]
XB = SPEC["drive"]["xb"]
XB_HZ = 1_000_000
XB_OPS = (Op.fast_open, Op.fast_close, Op.xb_read, Op.xb_write)


def bursts(count):
    """Bursts run for count bytes."""
    return -(-count // BURST)


@dataclasses.dataclass
class FastDrive:
    """Drive code on the fake bus, serving the XB ops.

    running: the code has started and answers go. stop_after: bytes moved
    before it stops answering (None: never). opened counts fast_open.
    """

    tx: bytearray = dataclasses.field(default_factory=bytearray)
    rx: bytearray = dataclasses.field(default_factory=bytearray)
    running: bool = True
    stop_after: int | None = None
    opened: int = 0
    is_open: bool = False
    moved: int = 0

    def attach(self, board):
        """Register as the model of the XB ops on a FakeBoard."""
        for op in XB_OPS:
            board.models[op] = self.model

    def _room(self, want):
        """Bytes it moves of want before stopping, in whole bursts unless all fit."""
        if self.stop_after is None or self.moved + want <= self.stop_after:
            return want
        return max(0, (self.stop_after - self.moved) // BURST * BURST)

    def model(self, op, flags, out_data, in_len, bus):
        """The FakeAdapter model interface: (IN data, Outcome)."""
        del flags, bus
        if op in (Op.fast_open, Op.fast_close):
            if not self.running:
                return b"", Outcome(Status.timeout)
            self.is_open = op == Op.fast_open
            self.opened += self.is_open
            return b"", Outcome()
        want = in_len if op == Op.xb_read else len(out_data)
        if not (self.running and self.is_open):
            return b"", Outcome(Status.timeout, count=0, flags=int(StatusFlag.retracted))
        done = self._room(want)
        self.moved += done
        period = XB["send_period_cycles"] if op == Op.xb_read else XB["recv_period_cycles"]
        seconds = done * period / XB_HZ
        code = Status.ok if done == want else Status.timeout
        flags = 0 if code == Status.ok else int(StatusFlag.retracted)
        outcome = Outcome(code, count=done, detail=bursts(done), flags=flags, seconds=seconds)
        if op == Op.xb_write:
            self.rx += out_data[:done]
            return b"", outcome
        data = bytes(self.tx[:done]).ljust(done, b"\0")
        del self.tx[:done]
        return data, outcome
