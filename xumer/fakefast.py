"""Transaction-level drive code for FakeAdapter's timed-transport models (docs/spec/host-api.md).

A FastDrive answers fast_open and fast_close, sends its tx bytes and keeps
what it receives; a StreamDrive sends a capture stream. Faults: absent
(timeout), a stop after some bytes, SYNC lost and stream ends.
"""

import dataclasses

import numpy as np

from xumer import stream
from xumer.constants import BUDGETS, Op, Status, StatusFlag
from xumer.fake import Outcome
from xumer.spec import SPEC

BURST = BUDGETS["burst_bytes"]
XB = SPEC["drive"]["xb"]
SRQ = SPEC["drive"]["srq"]
CPU_HZ = SPEC["board"]["cpu_hz"]
FLAG_CLK2 = 1 << 0
FAST_OPS = (Op.fast_open, Op.fast_close)
TRANSPORT_OPS = {
    "xb": (*FAST_OPS, Op.xb_read, Op.xb_write),
    "srq": (*FAST_OPS, Op.srq_read, Op.srq_write),
}
READS = (Op.xb_read, Op.srq_read)


def bursts(count):
    """Bursts run for count bytes."""
    return -(-count // BURST)


def seconds(op, flags, count):
    """How long count bytes take on the drive's schedule."""
    mhz = 2 if flags & FLAG_CLK2 else 1
    if op == Op.xb_read:
        return count * XB["send_period_cycles"] / 1e6
    if op == Op.xb_write:
        return count * XB["recv_period_cycles"] / 1e6
    if op == Op.srq_read:
        return count * SRQ["sr_period_cycles"] / (mhz * 1e6)
    table = SPEC["derived"]["srq"][f"f{16 // mhz}"]
    return count * table["byte_period_clocks"] / CPU_HZ


@dataclasses.dataclass
class FastDrive:  # pylint: disable=too-many-instance-attributes
    """Drive code on the fake bus, serving the XB or SRQ ops.

    running: it answers go. stop_after: bytes moved before it stops answering;
    lose_after: bytes into an SRQ read before SYNC is lost (None: never).
    flags holds the last transfer's command flags.
    """

    tx: bytearray = dataclasses.field(default_factory=bytearray)
    rx: bytearray = dataclasses.field(default_factory=bytearray)
    running: bool = True
    stop_after: int | None = None
    lose_after: int | None = None
    opened: int = 0
    is_open: bool = False
    moved: int = 0
    flags: int = 0

    def attach(self, board, transport="xb"):
        """Register as the model of a transport's ops on a FakeBoard."""
        for op in TRANSPORT_OPS[transport]:
            board.models[op] = self.model

    def _room(self, want):
        """Bytes it moves of want before stopping, in whole bursts unless all fit."""
        if self.stop_after is None or self.moved + want <= self.stop_after:
            return want
        return max(0, (self.stop_after - self.moved) // BURST * BURST)

    def model(self, op, flags, out_data, in_len, bus):
        """The FakeAdapter model interface: (IN data, Outcome)."""
        del bus
        if op in FAST_OPS:
            if not self.running:
                return b"", Outcome(Status.timeout)
            self.is_open = op == Op.fast_open
            self.opened += self.is_open
            return b"", Outcome()
        self.flags = flags
        want = in_len if op in READS else len(out_data)
        if not (self.running and self.is_open):
            return b"", Outcome(Status.timeout, count=0, flags=int(StatusFlag.retracted))
        done = self._room(want)
        code = Status.ok if done == want else Status.timeout
        if op == Op.srq_read and self.lose_after is not None and self.lose_after < done:
            done, code = self.lose_after, Status.sync_lost
        self.moved += done
        outcome = Outcome(
            code,
            count=done,
            detail=bursts(done),
            flags=int(StatusFlag.retracted) if code == Status.timeout else 0,
            seconds=seconds(op, flags, done),
        )
        if op not in READS:
            self.rx += out_data[:done]
            return b"", outcome
        data = bytes(self.tx[:done]).ljust(done, b"\0")
        del self.tx[:done]
        return data, outcome


@dataclasses.dataclass
class StreamDrive:
    """Stream drive code on the fake bus, serving srq_stream.

    It sends payload (meta flags its metadata bytes) and ends with end, or
    stops after stop_after bytes (timeout); not running, no first fall comes.
    """

    payload: bytes = b""
    meta: tuple = ()
    end: str = "done"
    stop_after: int | None = None
    running: bool = True
    runs: int = 0

    def attach(self, board):
        """Register as the srq_stream model on a FakeBoard."""
        board.models[Op.srq_stream] = self.model

    def model(self, op, flags, out_data, in_len, bus):
        """The FakeAdapter model interface: (IN data, Outcome)."""
        del op, out_data, bus
        if not self.running:
            return b"", Outcome(Status.timeout, count=0, flags=int(StatusFlag.retracted))
        self.runs += 1
        meta = np.zeros(len(self.payload), dtype=bool)
        meta[: len(self.meta)] = np.asarray(self.meta[: len(self.payload)], dtype=bool)
        n, end = len(self.payload), self.end
        if self.stop_after is not None and self.stop_after < n:
            n, end = self.stop_after, "timeout"
        room = (in_len // stream.UNIT - 1) * stream.PAYLOAD
        if n > room:
            n, end = room, "truncated"
        raw = stream.encode(np.frombuffer(self.payload[:n], dtype=np.uint8), meta[:n], end)
        code = Status.ok if end == "done" else Status.stream_end
        took = n * SRQ["sr_period_cycles"] / ((2 if flags & FLAG_CLK2 else 1) * 1e6)
        return raw, Outcome(code, count=len(raw), detail=stream.ENDS[end], seconds=took)
