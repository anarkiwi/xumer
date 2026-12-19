"""Trace records (docs/spec/trace.md): decoding, summary and the clock check."""

import dataclasses

import numpy as np

from xumer.constants import CLOCK_HZ, TRACE, Lines, line_names
from xumer.errors import ProtocolError
from xumer.identity import CommandStatus

KIND_SHIFT = 30
FIELD_MASK = (1 << KIND_SHIFT) - 1
KIND_EDGE = TRACE["kind_edge"]
KIND_TIME = TRACE["kind_time"]
KIND_DATA = TRACE["kind_data"]
KIND_END = TRACE["kind_end"]
END_NAMES = {TRACE["end_done"]: "done", TRACE["end_overrun"]: "overrun"}
END_NAMES[TRACE["end_duration"]] = "duration"
WRAP_TICKS = 1 << 16
TICK_S = 1.0 / CLOCK_HZ
LINE_MASK = 0x1F
LINES_SHIFT = 16
OUTPUTS_SHIFT = 21
DRIVER_UNKNOWN = TRACE["driver_unknown"]
DRIVER_ADAPTER = TRACE["driver_adapter"]
DATA_FROM_BUS = 1 << 8
DATA_EOI = 1 << 9
DATA_ATN = 1 << 10
LINE_COUNT = 5
ATN_BIT = int(Lines.ATN)


def attribute(lines, outputs, device):
    """Driver of each edge, and whether it was inferred (docs/spec/trace.md#driver-attribution).

    An assertion is the adapter's when its output for the line was asserted;
    otherwise, outside ATN, the addressed device's (inferred) when device >= 0.
    A release takes the driver of the assertion it ends.
    """
    count = lines.size
    driver = np.full(count, DRIVER_UNKNOWN, dtype=np.int8)
    inferred = np.zeros(count, dtype=np.bool_)
    owner = np.full(LINE_COUNT, DRIVER_UNKNOWN, dtype=np.int16)
    guessed = np.zeros(LINE_COUNT, dtype=np.bool_)
    before = 0
    for i in range(count):
        now = int(lines[i])
        changed = now ^ before
        first = True
        for bit in range(LINE_COUNT):
            mask = 1 << bit
            if not changed & mask:
                continue
            if now & mask:
                if int(outputs[i]) & mask:
                    owner[bit], guessed[bit] = DRIVER_ADAPTER, False
                elif device >= 0 and not now & ATN_BIT:
                    owner[bit], guessed[bit] = device, True
                else:
                    owner[bit], guessed[bit] = DRIVER_UNKNOWN, False
            if first:
                driver[i], inferred[i] = owner[bit], guessed[bit]
                first = False
            if not now & mask:
                owner[bit], guessed[bit] = DRIVER_UNKNOWN, False
        before = now
    return driver, inferred


def as_records(data):
    """Little-endian u32 records from IN bytes."""
    raw = np.frombuffer(bytes(data), dtype=np.uint8)
    if raw.size % TRACE["record_bytes"]:
        raise ProtocolError(f"trace of {raw.size} bytes is not whole records")
    return raw.view("<u4").astype(np.uint32)


def wraps_before(records):
    """For each record, the overflow count of the latest TIME record at or before it."""
    kinds = records >> KIND_SHIFT
    counts = np.where(kinds == KIND_TIME, records & FIELD_MASK, 0).astype(np.int64)
    return np.maximum.accumulate(counts) if counts.size else counts


@dataclasses.dataclass
class Trace:
    """A decoded trace: its records, edges, TIME counts and end."""

    records: np.ndarray
    arrivals: np.ndarray = dataclasses.field(default_factory=lambda: np.zeros((0, 2)))
    status: CommandStatus | None = None
    active: bool = False

    @property
    def kinds(self):
        """Kind of each record."""
        return self.records >> KIND_SHIFT

    @property
    def time_counts(self):
        """Counts of the TIME records, in order."""
        return (self.records[self.kinds == KIND_TIME] & FIELD_MASK).astype(np.int64)

    @property
    def edge_index(self):
        """Record index of each EDGE record."""
        return np.flatnonzero(self.kinds == KIND_EDGE)

    @property
    def edges(self):
        """(ticks since start, lines, outputs) arrays of the EDGE records."""
        mask = self.kinds == KIND_EDGE
        edges = self.records[mask]
        ticks = wraps_before(self.records)[mask] * WRAP_TICKS + (edges & 0xFFFF)
        lines = ((edges >> LINES_SHIFT) & LINE_MASK).astype(np.uint8)
        outputs = ((edges >> OUTPUTS_SHIFT) & LINE_MASK).astype(np.uint8)
        return ticks.astype(np.int64), lines, outputs

    @property
    def end(self):
        """End code of the END record, or None when there is none."""
        ends = self.records[self.kinds == KIND_END]
        return int(ends[-1] & 0xFF) if ends.size else None

    @property
    def end_name(self):
        """Name of the end code."""
        return END_NAMES.get(self.end, str(self.end))

    def continuous(self):
        """Whether TIME counts run 0, 1, 2 ... without a gap."""
        counts = self.time_counts
        return bool(counts.size) and bool((counts == np.arange(counts.size)).all())

    @property
    def seconds(self):
        """Device time covered: the last TIME count in overflow periods."""
        counts = self.time_counts
        return float(counts[-1]) * WRAP_TICKS * TICK_S if counts.size else 0.0

    def events(self, device=None):
        """EDGE events as a structured array (time_s, lines, outputs, driver, inferred).

        device is the device a traced transaction addressed, for attribution.
        """
        ticks, lines, outputs = self.edges
        out = np.zeros(
            ticks.size,
            dtype=[
                ("time_s", "f8"),
                ("lines", "u1"),
                ("outputs", "u1"),
                ("driver", "i1"),
                ("inferred", "?"),
            ],
        )
        out["time_s"] = ticks * TICK_S
        out["lines"] = lines
        out["outputs"] = outputs
        out["driver"] = DRIVER_UNKNOWN
        if self.active:
            dev = DRIVER_UNKNOWN if device is None else int(device)
            out["driver"], out["inferred"] = attribute(lines, outputs, dev)
        return out

    @property
    def data(self):
        """(record index, byte, from bus, EOI, under ATN) arrays of the DATA records."""
        index = np.flatnonzero(self.kinds == KIND_DATA)
        fields = self.records[index]
        return (
            index,
            (fields & 0xFF).astype(np.uint8),
            (fields & DATA_FROM_BUS) != 0,
            (fields & DATA_EOI) != 0,
            (fields & DATA_ATN) != 0,
        )

    def data_bytes(self, from_bus=None):
        """The bytes of the DATA records, optionally only one direction's."""
        _, values, bus, _, _ = self.data
        if from_bus is not None:
            values = values[bus == from_bus]
        return values.tobytes()

    def clock_error_ppm(self):
        """Device clock rate against the host's from IN arrivals, in ppm; None if too few.

        arrivals holds (host seconds, records received so far) per read; reads
        that end with a TIME record are dated by it, and a line is fitted.
        """
        if len(self.arrivals) < 3:
            return None
        index = self.arrivals[:, 1].astype(np.int64) - 1
        valid = (index >= 0) & (index < self.records.size)
        index, host = index[valid], self.arrivals[valid, 0]
        timed = self.kinds[index] == KIND_TIME
        device = (self.records[index[timed]] & FIELD_MASK) * WRAP_TICKS * TICK_S
        if np.unique(device).size < 3:
            return None
        slope = np.polyfit(device, host[timed], 1)[0]
        return float((1.0 / slope - 1.0) * 1e6)

    def summary(self):
        """JSON-friendly summary."""
        ticks, lines, _ = self.edges
        first = Lines(int(lines[0])) if lines.size else None
        return {
            "records": int(self.records.size),
            "time_records": int(self.time_counts.size),
            "edges": int(ticks.size),
            "data": int(self.data[0].size),
            "first_lines": None if first is None else line_names(first),
            "end": self.end_name,
            "seconds": round(self.seconds, 6),
            "continuous": self.continuous(),
        }

    def save(self, path):
        """Write records, decoded events and arrivals to an .npz file."""
        np.savez(path, records=self.records, events=self.events(), arrivals=self.arrivals)


def parse(data, arrivals=None, status=None, active=False):
    """A Trace from IN bytes."""
    arr = np.zeros((0, 2)) if arrivals is None else np.asarray(arrivals, dtype=np.float64)
    return Trace(as_records(data), arr.reshape(-1, 2), status, active)
