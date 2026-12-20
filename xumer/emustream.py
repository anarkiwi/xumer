"""SRQ capture and abort on a native shared drive bus."""

import struct

import numpy as np
from vagrant_moses import hostprog as hp

from xumer import stream
from xumer.constants import IEC
from xumer.emubanks import CHECK, Drain, StreamBanks
from xumer.emubus import A, C, CLOCKS_PER_US, D
from xumer.emufast import BUDGET, S, EmuFast, USB_FRAME_US
from xumer.errors import TransferError
from xumer.monitor import Monitor, MonitorError
from xumer.spec import SPEC

TIMING = SPEC["derived"]["srq"]["f8"]
ENDS = SPEC["drive"]["stream"]["drive_end"]
META = 1 << 8


def _capture_tables():
    samples = []
    for bit, at in enumerate(TIMING["sample_clocks"]):
        samples += [(hp.AT, at), (hp.GET, D, 7 - bit)]
        if not bit:
            samples.append((hp.GET, C, 8))
    samples.extend([(hp.AT, TIMING["stream_frame_check_clocks"][0]), hp.expect(S, 0)])
    samples.append(hp.stop(2 * META - 1, *(META | (255 ^ v) for v in ENDS)))
    poll = BUDGET["poll_clocks"]
    polls = BUDGET["slice_ms"] * 1000 * CLOCKS_PER_US // poll
    head = [
        (hp.OUT, C, 0),
        hp.wait(S, 0, 0, poll, polls),
        hp.wait(S, S, period=poll, polls=polls, cont=True),
        (hp.AT, BUDGET["found_clocks"]),
        (hp.OUT, 0, C),
    ]
    frame = TIMING["stream_first_fall_poll_max_clocks"]
    poll = BUDGET["stream_fall_poll_clocks"]
    polls = BUDGET["stream_gap_us"] * CLOCKS_PER_US // poll + 1
    body = [hp.wait(S, S, frame, poll, polls)]
    return hp.prepare(head + samples), hp.prepare(body + samples)


HEAD, BODY = _capture_tables()


class StreamSession:
    """Run Monitor stream procedures with emulated time and a real DOS return path."""

    def __init__(self, bus, code, unit, *, stop_clock=False, drain=True):
        self.stop_clock = stop_clock
        self.drain = Drain(pause_after=None if drain else 0) if isinstance(drain, bool) else drain
        self.endpoint = None
        self.iec = self
        self.bus = bus
        self.drive = bus.drives[unit]
        self.clock = self
        self.monitor = Monitor(self, code, unit, self.drive.model)
        self.hold_us = None

    def srq(self, mhz):
        return EmuFast(self.drive, mhz)

    def sleep(self, seconds):
        self.drive.run_until((), until_us=self.drive.now_us + seconds * 1e6)

    def start(self):
        m = self.monitor
        monitor = m.code.find(m.model, "monitor")
        for at, data in monitor.parts():
            self.drive.write(at, data)
        self.bus.command(m.dev, b"M-E" + struct.pack("<H", monitor.entry))
        self.bus.put(0)
        self.bus.go()
        m.mhz = m.dos_mhz = self.drive.hz // 1000000
        m.link = self.srq(m.mhz)
        m.link.handshake()

    def close(self):
        self.monitor.stop()

    def unlisten(self):
        self.bus.t = self.bus.bus.now_us
        self.bus.atn([IEC["unlisten"]], "release")

    def _stop(self, at):
        drive = self.drive
        drive.set_host_low(A | C if self.stop_clock else A, at_us=at)
        quiet = BUDGET["atn_quiet_us"]
        end = at + BUDGET["atn_hold_max_us"]
        start = at + BUDGET["atn_hold_min_us"] - quiet
        drive.run_until((), until_us=start)
        while start < end:
            until = min(end, start + quiet)
            why, _, _, _ = drive.wait_low(S, S, until_us=until)
            if why != "reached":
                break
            why, _, _, start = drive.wait_low(S, 0, until_us=end)
            if why != "reached":
                until = end
                break
        drive.set_host_low(0, at_us=until)
        self.hold_us = until - at
        drive.run_until((), until_us=until + drive.rise_us)

    def _capture(self, head, size, deadline):
        chunks = [head.words]
        count = 1
        last = head
        while last.why != "match":
            limit = self.endpoint.batch(count, last.state.mark) if count < size else 1
            last = self.drive.run_host(BODY, limit, after=last, sync=BUDGET["sync_clocks"])
            if last.h_us > deadline or last.why not in ("done", "match"):
                self._stop(last.h_us)
                raise MonitorError(f"stream: {last.why} after {count + last.done} bytes")
            if count == size:
                return chunks, last, "truncated"
            if not self.endpoint.accept(count + last.done, last.state.mark):
                return chunks, last, "overrun"
            chunks.append(last.words)
            count += last.done
        return chunks, last, "done"

    def srq_stream(self, max_bytes, *, timeout):
        """Capture through the first end marker, exhausted unit budget or unavailable bank."""
        self.hold_us = None
        self.endpoint = StreamBanks(self.drain)
        drive = self.drive
        deadline = drive.now_us + timeout * 1e6
        head = drive.run_host(HEAD, 1, sync=BUDGET["sync_clocks"])
        if head.why not in ("done", "match"):
            drive.set_host_low(0)
            raise MonitorError(f"stream start: {head.why}")
        units = min(stream.in_len_for(max_bytes) // stream.UNIT - 1, (1 << 24) - 1)
        chunks, last, end = self._capture(head, units * stream.PAYLOAD, deadline)
        words = np.concatenate(chunks)
        at = last.state.mark + CHECK
        origin = last.mark_us - last.state.mark / CLOCKS_PER_US
        if end != "done":
            self._stop(origin + at / CLOCKS_PER_US)
        ack = self.endpoint.finish(len(words), at)
        elapsed = max(at / CLOCKS_PER_US + (self.hold_us or 0), ack / CLOCKS_PER_US)
        if origin + elapsed > deadline:
            drive.run_until((), until_us=max(deadline, drive.now_us))
            raise MonitorError("stream: command timeout during tail")
        drive.run_until((), until_us=origin + elapsed + USB_FRAME_US)
        raw = stream.encode((~words).astype(np.uint8), words & META, end)
        result = stream.parse(raw)
        if end != "done":
            raise TransferError(end, partial=result)
        return result
