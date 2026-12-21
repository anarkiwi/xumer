"""Observe a shared reset and replay the first DOS transaction from one checkpoint."""

from dataclasses import dataclass

from tqdm import tqdm

from xumer.constants import IEC
from xumer.emubus import C, D, R, BusError, EmuBus


@dataclass(frozen=True)
class State:
    """Local outputs sampled independently of the wired bus."""

    clk: bool
    data: bool
    motor: bool


def state(drive):
    lines = drive.drive_lines
    if drive.model == "1581":
        motor = drive.wd.motor
    else:
        # VIA2 PB2 drives the motor when configured as an output.
        motor = bool(drive.peek(0x1C00) & drive.peek(0x1C02) & 4)
    return State(lines["clk"], lines["data"], motor)


@dataclass(frozen=True)
class Transaction:
    """Time of the first received bit edge and completion relative to RESET release."""

    unit: int
    start_us: float
    first_bit_us: float | None
    end_us: float
    reply: bytes | None
    error: str | None


@dataclass(frozen=True)
class Timeline:
    """Board reset release, output changes, shared idle and independent DOS probes."""

    cpu_release_us: dict[int, float]
    changes: dict[int, list[tuple[int, State]]]
    clk_us: float | None
    idle_us: float | None
    transactions: list[Transaction]


def _observe(bus, duration_us, sample_us, progress):
    changes = {unit: [] for unit in bus.drives}
    start = bus.t
    samples = range(0, duration_us + 1, sample_us)
    for elapsed in tqdm(samples, desc="Startup", unit="sample", disable=not progress):
        bus.idle(start + elapsed - bus.t)
        for unit, drive in bus.drives.items():
            current = state(drive)
            history = changes[unit]
            if not history or current != history[-1][1]:
                history.append((elapsed, current))
    return changes


def _first_commands(bus, start, gaps_us, command):
    idle = bus.save()
    results = []
    for gap in gaps_us:
        bus.load(idle)
        bus.idle(gap)
        checkpoint = bus.save()
        for dev in sorted(bus.drives):
            bus.load(checkpoint)
            at = bus.t - start
            first = len(bus.edges)
            reply = error = None
            try:
                reply = command(bus, dev)
            except BusError as err:
                error = str(err)
            edge = bus.edges[first] - start if len(bus.edges) > first else None
            results.append(Transaction(dev, at, edge, bus.t - start, reply, error))
    return results


def profile(bus, *, duration_us, sample_us=1000, gaps_us=(0,), command=EmuBus.talk, progress=True):
    """Measure from RESET release. Each command runs against the same unprobed boot."""
    gaps_us = tuple(gaps_us)
    if duration_us <= 0 or sample_us <= 0 or any(gap < 0 for gap in gaps_us):
        raise ValueError("positive duration and sample period, nonnegative gaps required")
    original = bus.save()
    try:
        bus.put(R)
        bus.idle(IEC["reset_hold_ms"] * 1000)
        bus.put(0)
        start = bus.t
        releases = {unit: t - start for t, unit in bus.reset_state.events}
        released = bus.save()
        changes = _observe(bus, duration_us, sample_us, progress)
        bus.load(released)
        clk = idle = None
        transactions = []
        if bus.wait(C, 0, duration_us) is not None:
            clk = bus.t - start
            if bus.wait(C | D, 0, max(0, duration_us - clk)) is not None:
                idle = bus.t - start
                transactions = _first_commands(bus, start, gaps_us, command)
        return Timeline(releases, changes, clk, idle, transactions)
    finally:
        bus.load(original)
