"""Recording and deterministic replay of timed drive operations."""

import dataclasses

from xumer.constants import (
    Status,
    BANK_BYTES,
    BOARD_ID,
    CLOCK_HZ,
    IDENTIFY_BYTES,
    IDENTIFY_MAGIC,
    PROTOCOL,
    Caps,
    ImageKind,
    USB,
)
from xumer.errors import ReplayMismatch
from xumer.identity import IDENTIFY
from xumer.spec import SPEC, SPEC_DIGEST


def full_identity():
    """Synthetic full firmware for client simulations."""
    version = map(int, SPEC["firmware"]["version"].split("."))
    return IDENTIFY.pack(
        IDENTIFY_MAGIC,
        *PROTOCOL,
        IDENTIFY_BYTES,
        sum(Caps),
        *version,
        ImageKind.full,
        BOARD_ID,
        0,
        CLOCK_HZ,
        bytes(20),
        SPEC_DIGEST,
        BANK_BYTES,
        BANK_BYTES,
        USB["banks"],
        0,
        0,
        bytes(3),
    )


class Recording:
    """Wrap a timed callback and replay its results on a fresh bus."""

    def __init__(self, model):
        self.model = model
        self.events = []

    def __call__(self, op, flags, out_data, in_len, bus):
        request = op, flags, out_data, in_len, bus.iec.held
        data, outcome = self.model(op, flags, out_data, in_len, bus)
        self.events.append((request, bytes(data), outcome, bus.iec.held))
        return data, outcome

    def replay(self):
        """Return an independent cursor over the recorded operations."""
        return Replay(tuple(self.events))


class Replay:
    """A strict cursor over one timed-model recording."""

    def __init__(self, events):
        self.events = events
        self.index = 0

    def complete(self):
        """Have all recorded operations been consumed?"""
        return self.index == len(self.events)

    def __call__(self, op, flags, out_data, in_len, bus):
        request = op, flags, out_data, in_len, bus.iec.held
        if self.complete() or self.events[self.index][0] != request:
            raise ReplayMismatch(f"unexpected replay command {op.name} at {self.index}")
        _, data, outcome, bus.iec.held = self.events[self.index]
        self.index += 1
        return data, outcome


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


@dataclasses.dataclass(frozen=True)
class Outcome:
    """A timed-transport model's status block fields and how long the op took.

    count None: the IN bytes for reads, all OUT bytes when ok for writes.
    """

    code: Status = Status.ok
    count: int | None = None
    detail: int = 0
    flags: int = 0
    seconds: float = 0.0
