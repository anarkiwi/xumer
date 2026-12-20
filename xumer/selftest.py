"""`xumer selftest` (docs/spec/tool.md#selftest): needs no drive."""

import dataclasses
import sys

import numpy as np
import tqdm

from xumer.adapter import unpowered
from xumer.constants import (
    ALL_LINES,
    BANK_BYTES,
    CLOCK_HZ,
    RISE_CLOCKS,
    TRACE,
    Lines,
    line_names,
)
from xumer.errors import ResetFailed, XumerError, XumerTimeout

ECHO_MAX = 4096
POWER_S = 1.0
POWER_POLL_S = 0.01
SNIFF_S = 10.0
CLOCK_PPM = 200.0
ATN_ANSWER_S = 0.001
IDLE_S = 0.1
PRESENCE = Lines.ATN | Lines.CLK
SETTLE_S = 30.0
RISE_US = RISE_CLOCKS * 1e6 / CLOCK_HZ
LOOPBACK_ORDER = (Lines.CLK, Lines.DATA, Lines.SRQ, Lines.ATN, Lines.RESET)
RESET_ANSWER = Lines.CLK | Lines.DATA
UNPOWERED_REASON = "bus unpowered: no pull-ups"
SEED = 0x58554D52


def echo_sizes(limit=ECHO_MAX, bank=BANK_BYTES):
    """0 to limit with every bank boundary and its neighbours."""
    edges = np.arange(bank, limit + 1, bank)
    sizes = np.concatenate([[0, 1], edges - 1, edges, edges + 1, [limit]])
    return np.unique(sizes[(sizes >= 0) & (sizes <= limit)]).astype(int).tolist()


@dataclasses.dataclass
class Check:
    """One selftest step's outcome."""

    name: str
    result: str
    values: dict


class Selftest:  # pylint: disable=too-many-instance-attributes
    """Runs the selftest steps on an adapter opened with raw=True."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        adapter,
        clock,
        *,
        no_reset=False,
        require_powered=False,
        progress=True,
        report=None,
        sniff_s=SNIFF_S,
    ):
        self.adapter = adapter
        self.clock = clock
        self.no_reset = no_reset
        self.require_powered = require_powered
        self.progress = progress
        self.report = report
        self.sniff_s = sniff_s
        self.checks = []
        self.powered = None
        self.levels = None
        self.drives_present = False

    def _bar(self, total, desc, unit):
        return tqdm.tqdm(
            total=total, desc=desc, unit=unit, disable=not self.progress, file=sys.stderr
        )

    def add(self, name, result, values):
        """Record one step."""
        check = Check(name, result, values)
        self.checks.append(check)
        if self.report is not None:
            self.report(check)
        return check

    def echo(self):
        """Step 1: echo every size around the bank boundaries, random data."""
        rng = np.random.default_rng(SEED)
        sizes = echo_sizes()
        moved = 0
        start = self.clock.monotonic()
        with self._bar(len(sizes), "echo", "size") as meter:
            for size in sizes:
                data = rng.integers(0, 256, size, dtype=np.uint8).tobytes()
                got = self.adapter.echo(data)
                if got != data:
                    return self.add("echo", "fail", {"size": size, "received": len(got)})
                moved += 2 * size
                meter.update(1)
        elapsed = max(self.clock.monotonic() - start, 1e-9)
        return self.add(
            "echo",
            "pass",
            {"sizes": len(sizes), "bytes": moved, "rate_Bps": round(moved / elapsed)},
        )

    def power(self):
        """Step 2: read the lines for 1 s with every output released."""
        self.adapter.abort()
        samples = []
        start = self.clock.monotonic()
        while self.clock.monotonic() - start < POWER_S:
            state = self.adapter.line_state()
            samples.append(int(state.bus))
            if state.outputs:
                return self.add("power", "fail", {"outputs": int(state.outputs)})
            self.clock.sleep(POWER_POLL_S)
        reads = np.array(samples, dtype=np.uint8)
        self.powered = not all(unpowered(value) for value in reads)
        self.levels = Lines(int(reads[-1]))
        always = Lines(int(np.bitwise_and.reduce(reads)))
        values = {
            "powered": self.powered,
            "lines": line_names(self.levels),
            "always_asserted": line_names(always),
            "samples": len(samples),
        }
        if not self.powered:
            values["reason"] = UNPOWERED_REASON
        result = "fail" if self.require_powered and not self.powered else "pass"
        self.add("power", result, values)
        return always

    def stuck(self, always):
        """Step 3: no input reads asserted throughout the power read."""
        if not self.powered:
            return self.add("stuck lines", "skipped", {"reason": UNPOWERED_REASON})
        if always:
            return self.add("stuck lines", "fail", {"stuck": line_names(always)})
        return self.add("stuck lines", "pass", {})

    def _idle(self, lines):
        """Wait up to IDLE_S for lines to read released; whether they did."""
        return self.adapter.released(lines, timeout=IDLE_S)

    def _attention(self, *, probe):
        """Hold CLK through ATN release, then lines_wait releases CLK and waits for DATA."""
        adapter = self.adapter
        before = Lines(0)
        try:
            if not probe:
                adapter.set_lines(assert_=Lines.CLK)
                before = adapter.lines()
            adapter.set_lines(assert_=PRESENCE if probe else Lines.ATN)
            self.clock.sleep(ATN_ANSWER_S)
            seen = adapter.lines()
            adapter.set_lines(release=Lines.ATN)
            return before, seen, self._idle(Lines.DATA)
        finally:
            adapter.set_lines(release=PRESENCE)

    def presence(self):
        """Detect the DATA acknowledgement only on an initially idle bus."""
        idle = self._idle(ALL_LINES)
        _, seen, released = self._attention(probe=True)
        self.drives_present = idle and bool(seen & Lines.DATA)
        return {"idle": idle, "released": released, "answer": line_names(seen & ~PRESENCE)}

    def loop_line(self, line):
        """Assert one line on an idle bus, check only it changed, release, time the release."""
        adapter = self.adapter
        idle = self._idle(ALL_LINES)
        before = adapter.lines()
        values = {} if idle else {"busy_before": line_names(before)}
        guarded = line == Lines.ATN and self.drives_present
        if guarded:
            before, seen, released = self._attention(probe=False)
            values["released"] = released
        else:
            try:
                adapter.set_lines(assert_=line)
                seen = adapter.lines()
            finally:
                adapter.set_lines(release=line)
        changed = (seen ^ before) & ~line
        if guarded:
            changed &= ~Lines.DATA
        answer = None
        if line == Lines.RESET and self.drives_present:
            answer = changed & RESET_ANSWER
            changed &= ~RESET_ANSWER
        values.update(asserted=bool(seen & line), crosstalk=line_names(changed))
        if answer is not None:
            values["drives_answer"] = line_names(answer)
        try:
            rise = adapter.release_time(line, hold_us=0) if guarded else adapter.release_time(line)
            values["release_us"] = round(rise, 4)
        except XumerTimeout:
            values["release_us"] = None
        reset_ok = True
        if answer is not None:
            reset_ok = self._reset_by_state(values)
        ok = (
            idle
            and values.get("released", True)
            and values["asserted"]
            and not changed
            and values["release_us"] is not None
        )
        return ok and reset_ok and values["release_us"] <= RISE_US, values

    def _reset_by_state(self, values):
        """After the RESET loopback with drives present: a reset by state; whether it settled."""
        try:
            result = self.adapter.reset_bus(settle=SETTLE_S)
        except ResetFailed as err:
            values["reset"] = {"error": str(err), "lines": line_names(Lines(err.lines or 0))}
            return False
        values["reset"] = {
            "settle_s": round(result.settle_s, 3),
            "attempts": result.attempts,
            "lines": line_names(result.lines),
        }
        return True

    def loopback(self):
        """Step 4: per line loopback and release time within R."""
        if not self.powered:
            return self.add("loopback", "skipped", {"reason": UNPOWERED_REASON})
        lines = [line for line in LOOPBACK_ORDER if not (self.no_reset and line == Lines.RESET)]
        presence = self.presence()
        values = {"presence": presence}
        failed = [] if presence["idle"] and presence["released"] else ["presence"]
        for line in lines:
            ok, values[line.name] = self.loop_line(line)
            if not ok:
                failed.append(line.name)
        values["drives_present"] = self.drives_present
        values["rise_us"] = RISE_US
        if failed:
            values["failed"] = failed
        return self.add("loopback", "fail" if failed else "pass", values)

    def timer(self):
        """Step 5: a sniff on the idle bus; TIME records against the host clock."""
        records = int(self.sniff_s * CLOCK_HZ / 65536) + 4
        with self._bar(records * TRACE["record_bytes"], "sniff", "B") as meter:
            trace = self.adapter.sniff(self.sniff_s, progress=meter)
        ppm = trace.clock_error_ppm()
        values = {**trace.summary(), "clock_error_ppm": None if ppm is None else round(ppm, 1)}
        ok = ppm is not None and abs(ppm) <= CLOCK_PPM and trace.continuous()
        return self.add("timer", "pass" if ok else "fail", values)

    def run(self):
        """Every step; True when every step that ran passed."""
        try:
            if self.echo().result == "pass":
                always = self.power()
                if self.powered is not None:
                    self.stuck(always)
                    self.loopback()
                    self.timer()
        except XumerError as err:
            self.add("error", "fail", {"error": str(err), "type": type(err).__name__})
        self.add("report", "pass", self.summary())
        return all(check.result != "fail" for check in self.checks)

    def summary(self):
        """Step 6: the report."""
        found = {check.name: check.values for check in self.checks}
        return {
            "powered": self.powered,
            "lines": None if self.levels is None else line_names(self.levels),
            "loopback": found.get("loopback"),
            "clock_error_ppm": found.get("timer", {}).get("clock_error_ppm"),
        }
