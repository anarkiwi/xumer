"""IEC timing from active traces: the adapter obligations of docs/spec/iec.md, from records."""

import dataclasses

import numpy as np

from xumer.constants import CLOCK_HZ, IEC, TRACE, Lines

US = CLOCK_HZ // 1_000_000
TOLERANCE = TRACE["active_sample_max_clocks"]
ATN, CLK, DATA = int(Lines.ATN), int(Lines.CLK), int(Lines.DATA)
BITS = 8
# name: (constant, minimum (True), maximum (False) or both (None))
RULES = {
    "talker_bit_setup": ("talker_bit_setup_us", True),
    "talker_bit_hold": ("talker_bit_hold_max_us", False),
    "talker_data_setup": ("talker_data_setup_us", None),
    "talker_data_valid": ("talker_data_valid_us", True),
    "between_bytes": ("between_bytes_us", True),
    "frame_to_atn_release": ("frame_to_atn_release_us", True),
    "ready_to_clk": ("ready_to_clk_max_us", False),
    "eoi_talker_resume": ("eoi_talker_resume_max_us", False),
    "eoi_detect": ("eoi_detect_us", True),
    "eoi_ack_hold": ("eoi_ack_hold_us", True),
    "listener_frame_ack": ("listener_frame_ack_max_us", False),
    "turnaround": ("turnaround_wait_max_us", False),
}


@dataclasses.dataclass
class Rule:
    """Observed times (µs) of one obligation and its limit."""

    name: str
    limit_us: float
    minimum: bool
    seen: list = dataclasses.field(default_factory=list)
    problems: list = dataclasses.field(default_factory=list)

    def add(self, clocks, where):
        """Record one observation in clocks; a problem if it breaks the limit beyond tolerance."""
        limit = self.limit_us * US
        bad = (self.minimum is not False and clocks < limit - TOLERANCE) or (
            not self.minimum and clocks > limit + TOLERANCE
        )
        self.seen.append(clocks / US)
        if bad:
            self.problems.append(f"{where}: {clocks / US:.2f} us")

    def as_dict(self):
        """JSON-friendly result."""
        kind = {True: "min", False: "max", None: "exact"}[self.minimum]
        out = {"limit_us": self.limit_us, "kind": kind}
        out["count"] = len(self.seen)
        if self.seen:
            out["observed_us"] = [round(min(self.seen), 2), round(max(self.seen), 2)]
        out["ok"] = not self.problems
        if self.problems:
            out["problems"] = self.problems[:8]
        return out


class Edges:
    """The EDGE records of a span of one trace, with the adapter's output writes."""

    def __init__(self, ticks, lines, outputs):
        self.t = ticks
        self.lines = lines.astype(np.int64)
        self.outputs = outputs.astype(np.int64)

    def output_changes(self, line, to_asserted):
        """Indices where the adapter's output for line changes to the level given."""
        level = (self.outputs & line) != 0
        before = np.concatenate((level[:1], level[:-1]))
        return np.flatnonzero((level == to_asserted) & (before != to_asserted))

    def first_after(self, start, line, asserted, field="lines"):
        """First index after start where line (bus or outputs) reads as given, or None."""
        values = getattr(self, field)[start + 1 :]
        hits = np.flatnonzero(((values & line) != 0) == asserted)
        return None if hits.size == 0 else start + 1 + int(hits[0])

    def last_output_change(self, before):
        """Index of the last edge before `before` whose outputs differ from the one ahead."""
        for i in range(before - 1, 0, -1):
            if self.outputs[i] != self.outputs[i - 1]:
                return i
        return 0


class Analysis:
    """Checks the adapter's IEC obligations in a set of active traces."""

    def __init__(self):
        self.rules = {
            name: Rule(name, IEC[constant], minimum) for name, (constant, minimum) in RULES.items()
        }
        self.bytes = 0
        self.problems = []

    def add(self, trace, label="op"):
        """Check one op's trace."""
        ticks, lines, outputs = trace.edges
        edge_index = trace.edge_index
        data_index, _, from_bus, eoi, _ = trace.data
        bounds = np.searchsorted(edge_index, np.append(data_index, trace.records.size))
        first, frame = 0, None
        for k, stop in enumerate(bounds[:-1]):
            edges = Edges(*(field[max(first - 1, 0) : stop] for field in (ticks, lines, outputs)))
            where = f"{label} byte {k}"
            if from_bus[k]:
                self._listener(edges, bool(eoi[k]), where)
                frame = None
            else:
                frame = self._talker(edges, bool(eoi[k]), frame, where)
            self.bytes += 1
            first = stop
        if data_index.size and bounds[-1] > first:
            tail = (field[first - 1 :] for field in (ticks, lines, outputs))
            self._tail(Edges(*tail), frame, f"{label} end")

    def _talker(self, edges, eoi, frame, where):
        releases = edges.output_changes(CLK, False)
        asserts = edges.output_changes(CLK, True)
        if releases.size != BITS + 1:
            self.problems.append(f"{where}: {releases.size} CLK releases as talker")
            return None
        ready = int(releases[0])
        atn_moved = edges.output_changes(ATN, True).size or edges.output_changes(ATN, False).size
        if frame is not None and not atn_moved:
            self.rules["between_bytes"].add(int(edges.t[ready]) - frame, where)
        free = edges.first_after(ready, DATA, False)
        response = asserts[asserts > ready]
        if free is None or response.size == 0:
            self.problems.append(f"{where}: no ready handshake")
            return None
        if eoi:
            ack = edges.first_after(free, DATA, True)
            resume = None if ack is None else edges.first_after(ack, DATA, False)
            if resume is None:
                self.problems.append(f"{where}: no EOI acknowledge")
                return None
            self.rules["eoi_talker_resume"].add(int(edges.t[response[0]] - edges.t[resume]), where)
        else:
            self.rules["ready_to_clk"].add(int(edges.t[response[0]] - edges.t[free]), where)
        for bit, release in enumerate(releases[1:]):
            release = int(release)
            held = asserts[asserts < release]
            if held.size:
                hold = int(edges.t[release] - edges.t[int(held[-1])])
                self.rules["talker_bit_setup"].add(hold, f"{where} bit {bit}")
                self.rules["talker_bit_hold"].add(hold, f"{where} bit {bit}")
            if edges.outputs[release] & DATA:
                written = edges.last_output_change(release)
                self.rules["talker_data_setup"].add(
                    int(edges.t[release] - edges.t[written]), f"{where} bit {bit}"
                )
            back = asserts[asserts > release]
            if back.size:
                self.rules["talker_data_valid"].add(
                    int(edges.t[back[0]] - edges.t[release]), f"{where} bit {bit}"
                )
        last = asserts[asserts > releases[-1]]
        ack = None if last.size == 0 else edges.first_after(int(last[0]), DATA, True)
        return None if ack is None else int(edges.t[ack])

    def _listener(self, edges, eoi, where):
        ready = edges.output_changes(DATA, False)
        acks = edges.output_changes(DATA, True)
        if ready.size == 0 or acks.size == 0:
            self.problems.append(f"{where}: no listener handshake")
            return
        if eoi:
            first = acks[acks > ready[0]]
            again = ready[ready > first[0]] if first.size else ready[:0]
            if first.size == 0 or again.size == 0:
                self.problems.append(f"{where}: no EOI acknowledge")
                return
            self.rules["eoi_detect"].add(int(edges.t[first[0]] - edges.t[ready[0]]), where)
            self.rules["eoi_ack_hold"].add(int(edges.t[again[0]] - edges.t[first[0]]), where)
        ack = int(acks[-1])
        clk = np.flatnonzero(
            ((edges.lines[:ack] & CLK) != 0) & ((np.roll(edges.lines, 1)[:ack] & CLK) == 0)
        )
        if clk.size == 0:
            self.problems.append(f"{where}: no 8th bit before the frame acknowledge")
            return
        self.rules["listener_frame_ack"].add(int(edges.t[ack] - edges.t[clk[-1]]), where)

    def _tail(self, edges, frame, where):
        atn_release = edges.output_changes(ATN, False)
        if atn_release.size == 0:
            return
        release = int(atn_release[0])
        if frame is not None:
            self.rules["frame_to_atn_release"].add(int(edges.t[release]) - frame, where)
        if edges.outputs[release] & DATA:
            turn = release
            if edges.outputs[release] & CLK:
                turn = edges.first_after(release, CLK, False, field="outputs")
            talker = None if turn is None else edges.first_after(turn, CLK, True)
            if talker is not None:
                self.rules["turnaround"].add(int(edges.t[talker] - edges.t[turn]), where)

    @property
    def ok(self):
        """Whether every observation is within its limit and every byte parsed."""
        return not self.problems and not any(rule.problems for rule in self.rules.values())

    def report(self):
        """JSON-friendly results."""
        return {
            "bytes": self.bytes,
            "ok": self.ok,
            "rules": {name: rule.as_dict() for name, rule in self.rules.items()},
            "problems": self.problems[:8],
        }


def analyse(traces, labels=None):
    """An Analysis of several op traces."""
    analysis = Analysis()
    for i, trace in enumerate(traces):
        analysis.add(trace, labels[i] if labels else f"op {i}")
    return analysis
