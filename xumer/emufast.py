"""XB and SRQ bursts on native vagrant-moses drives (docs/spec/transports.md).

Each program starts with go and one bounded SYNC wait. No USB or slice retries.
"""

from functools import cache

from vagrant_moses import hostprog as hp
from vagrant_moses.iec import SRQ

from xumer.constants import CLOCK_HZ
from xumer.emubus import C, CLOCKS_PER_US, D
from xumer.monitor import Monitor, MonitorError, READY_S
from xumer.spec import SPEC

S = 1 << SRQ
USB_FRAME_US = 1000
TURN_US = 3  # nybulah simx.Timing.turn
BUDGET = SPEC["budgets"]
BURST = BUDGET["burst_bytes"]
INVERT = bytes(reversed(range(256)))


def _edge(line, first, poll, polls):
    return [
        hp.wait(line, 0, first, poll, polls),
        hp.wait(line, line, cont=True, period=poll, polls=polls),
    ]


def _xb(t, writing):
    drive = SPEC["drive"]["xb"]
    if not writing:
        rows = []
        for at, (d, c) in zip(t["sample_clocks"], drive["send_pairs"], strict=True):
            rows += [(hp.AT, at), (hp.GET, D, d), (hp.GET, C, c)]
        rows.append((hp.MARK, t["send_period_clocks"]))
        return rows, rows, []
    first, *changes, following, end = t["change_clocks"]
    period = t["recv_period_clocks"]

    def byte(start, offset):
        rows = []
        for at, (d, c) in zip([start, *changes], drive["recv_pairs"], strict=True):
            rows += [(hp.AT, at - offset), (hp.PUT, D, d), (hp.PUT, C, c)]
        return rows

    head = byte(first, 0) + [(hp.MARK, following)]
    body = byte(following - period, following - period) + [(hp.MARK, period)]
    return head, body, [(hp.AT, end - following + period), (hp.OUT, 0, C | D)]


def _srq(t, writing):
    rows = []
    if not writing:
        for k, at in enumerate(t["sample_clocks"]):
            rows += [(hp.AT, at), (hp.GET, D, 7 - k)]
        wait = _edge(S, t["next_start_clocks"], BUDGET["srq_poll_clocks"], t["next_polls"])
        return rows, wait + rows, []
    first = t["first_clocks"]
    for k in range(8):
        at = first + k * t["bit_clocks"]
        rows += [
            (hp.AT, at),
            (hp.OUT, S, 0),
            (hp.PUT, D, (7 - k) | (1 << 8)),
            (hp.AT, at + t["low_clocks"]),
            (hp.OUT, 0, S),
        ]
    rows.append((hp.MARK, t["byte_period_clocks"]))
    return rows, rows, [(hp.AT, first), (hp.OUT, 0, D)]


@cache
def _program(xb, mhz, writing):
    timing = SPEC["derived"]["xb" if xb else "srq"][f"f{CLOCKS_PER_US // mhz}"]
    head, body, tail = (_xb if xb else _srq)(timing, writing)
    go, line = (D, C) if xb or writing else (C, S)
    poll = BUDGET["poll_clocks"]
    sync = [(hp.OUT, go, 0)] + _edge(line, 0, poll, BUDGET["slice_ms"] * CLOCK_HZ // 1000 // poll)
    if not writing:
        sync += [(hp.AT, BUDGET["found_clocks"]), (hp.OUT, 0, go)]
    return tuple(map(hp.prepare, (sync + head, body, tail)))


class EmuFast:
    """A Monitor link for an emulated drive, with one native program per burst phase."""

    def __init__(self, drive, mhz):
        self.drive = drive
        self.mhz = mhz
        self.xb = drive.model == "1541"

    def srq(self, mhz):
        """Switch host timing for a 1571 clock program's response."""
        return EmuFast(self.drive, mhz)

    def handshake(self, timeout=READY_S):
        """Exchange CLK and DATA at monitor entry or exit."""
        for line, low, out in ((C | D, C, D), (C, 0, 0)):
            why, _, _, at = self.drive.wait_low(line, low, int(self.drive.hz * timeout))
            if why != "reached":
                self.drive.set_host_low(0)
                raise MonitorError(f"handshake: {why}")
            self.drive.set_host_low(out, at_us=at)
        self.drive.run_until((), until_us=at + self.drive.rise_us + USB_FRAME_US)

    def close(self, *, timeout):
        """Exchange CLK and DATA after Q."""
        self.handshake(timeout)

    def _transfer(self, n, data, timeout):
        writing = data is not None
        head, body, tail = _program(self.xb, self.mhz, writing)
        start = self.drive.now_us
        end = start + timeout * 1e6
        out = bytearray()
        for at in range(0, n, BURST):
            start = max(start, self.drive.now_us, self.drive.settled_us)
            count = min(n - at, BURST)
            prev = None
            for program, size, index in ((head, 1, at), (body, count - 1, at + 1), (tail, 1, 0)):
                if not size or not program:
                    continue
                chunk = data[index : index + size] if writing else None
                prev = self.drive.run_host(
                    program,
                    size,
                    chunk,
                    after=prev,
                    at_us=start if prev is None else None,
                    sync=BUDGET["sync_clocks"],
                )
                if prev.why != "done" or prev.h_us > end:
                    self.drive.set_host_low(0)
                    raise MonitorError(f"burst at {at}: {prev.why} after {prev.done} bytes")
                if not writing:
                    out.extend(prev.data)
            gap = USB_FRAME_US if at + count == n else TURN_US
            start = prev.h_us + self.drive.rise_us + gap
            self.drive.run_until((), until_us=start)
        return bytes(out) if self.xb else bytes(out).translate(INVERT)

    def read(self, n, *, timeout):
        return self._transfer(n, None, timeout)

    def write(self, data, *, timeout):
        self._transfer(len(data), data, timeout)


def start_monitor(drive, code, unit=8):
    """Load an exported monitor into a booted drive and enter it by subroutine call."""
    program = code.find(drive.model, "monitor")
    for address, data in program.parts():
        drive.write(address, data)
    drive.call(program.entry)
    link = EmuFast(drive, drive.hz // 1000000)
    link.handshake()
    monitor = Monitor(link, code, unit, drive.model)
    monitor.link = link
    monitor.dos_mhz = monitor.mhz = link.mhz
    return monitor
