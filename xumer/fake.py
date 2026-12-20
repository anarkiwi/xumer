"""A fake USB layer: a simulated ZoomFloppy with xumer's minimal or full image,
the DFU bootloader and the upstream firmware, on a virtual clock, with a
simulated IEC bus and fault injection.
"""

import dataclasses
import math
import struct

import numpy as np

from xumer import hexfile
from xumer.models import FakeClock, Outcome, full_identity
from xumer.backend import CLEAR_HALT, Backend, DeviceInfo, Handle
from xumer.constants import (
    ALL_LINES,
    APP_MAX_BYTES,
    BANK_BYTES,
    CLOCK_HZ,
    COMMAND_MAGIC,
    DFU_PID,
    DFU_VID,
    EP_IN,
    EP_OUT,
    IDENTIFY_BYTES,
    PARAMS_MAX,
    PID,
    PRODUCT,
    REQUESTS,
    STATUS_MAGIC,
    TIMEOUT_MAX_MS,
    TIMEOUT_MIN_MS,
    TIMING,
    TRACE,
    UNPOWERED,
    UPSTREAM_PID,
    UPSTREAM_VID,
    VENDOR_IN,
    VENDOR_OUT,
    VID,
    Caps,
    Lines,
    Op,
    Status,
)
from xumer.dfu import COMMAND_FRAME, SUFFIX_BYTES, DfuState, DfuStatus, Request
from xumer.spec import SPEC
from xumer.errors import Busy, Disconnected, Stalled, XumerTimeout
from xumer.fakebus import IecBus, Ops, Synth, duration, role_outputs
from xumer.fakebus import end as end_record

SPEC_FLAGS = SPEC["status_flags"]
WDRF = 0x08
PORF = 0x01
COMMAND = struct.Struct("<HBBHBBIII")
STATUS = struct.Struct("<HBBHBBII")
TIME_EPSILON_S = 1e-9
ENUMERATION_GUARD_S = TIMING["enumeration_guard_ms"] / 1000
WRAP_S = 65536 / CLOCK_HZ
RELEASE_TIMEOUT_CLOCKS = 65536
RECORD_BYTES = TRACE["record_bytes"]
TRACE_IN_MIN = 3 * RECORD_BYTES
FLAG_CLK2 = 1 << 0
FLAG_EOI_LAST = 1 << 1
FLAG_TRACE = 1 << 7
SA_NONE = 0xFF
DEVICE_MAX = 30
# op: (plen, takes OUT, gives IN, capability)
OPS = {
    Op.echo: (0, True, True, Caps.echo),
    Op.bus_reset: (4, False, False, Caps.bus_reset),
    Op.lines_set: (2, False, False, Caps.raw),
    Op.lines_wait: (2, False, False, Caps.raw),
    Op.release_time: (3, False, False, Caps.release_time),
    Op.sniff: (4, False, True, Caps.trace_sniff),
    Op.iec_listen: (2, False, False, Caps.iec),
    Op.iec_talk: (2, False, False, Caps.iec),
    Op.iec_unlisten: (0, False, False, Caps.iec),
    Op.iec_untalk: (0, False, False, Caps.iec),
    Op.iec_open: (2, True, False, Caps.iec),
    Op.iec_close: (2, False, False, Caps.iec),
    Op.iec_write: (0, True, False, Caps.iec),
    Op.iec_read: (0, False, True, Caps.iec),
    Op.iec_atn: (1, True, False, Caps.iec),
    Op.fast_open: (0, False, False, Caps.xb | Caps.srq),
    Op.fast_close: (0, False, False, Caps.xb | Caps.srq),
    Op.xb_read: (0, False, True, Caps.xb),
    Op.xb_write: (0, True, False, Caps.xb),
    Op.srq_read: (0, False, True, Caps.srq),
    Op.srq_write: (0, True, False, Caps.srq),
    Op.srq_stream: (0, False, True, Caps.stream),
}
IEC_OPS = {op for op, entry in OPS.items() if entry[3] == Caps.iec}
FAST_OPS = {Op.fast_open, Op.fast_close}
TRACEABLE = IEC_OPS | FAST_OPS | {Op.bus_reset, Op.lines_set, Op.lines_wait, Op.release_time}
# A timed-transport capability stays set only when every op it serves has a model.
MODEL_CAPS = {
    Caps.xb: (*FAST_OPS, Op.xb_read, Op.xb_write),
    Caps.srq: (*FAST_OPS, Op.srq_read, Op.srq_write),
    Caps.stream: (Op.srq_stream,),
}
MODEL_OPS = {op for ops in MODEL_CAPS.values() for op in ops}
STREAM = SPEC["stream"]


@dataclasses.dataclass
class FakeIec:
    """The IEC bus as the adapter's inputs see it.

    Unpowered (no drive), the lines in unpowered_lines read asserted whatever
    the adapter does. held lines are asserted by other devices; hung lines
    too, until a bus reset, which hangs the next stick entry, clears them.
    """

    powered: bool = False
    held: Lines = Lines(0)
    hung: Lines = Lines(0)
    stick: list = dataclasses.field(default_factory=list)
    unpowered_lines: Lines = UNPOWERED
    boot_s: float = 1.2
    boot_clk_s: float = 0.083
    booted_at: float | None = None
    release_clocks: int = 6
    drives: bool = False
    reset_answer: Lines = Lines(0)
    crosstalk: Lines = Lines(0)
    edges: list = dataclasses.field(default_factory=list)
    devices: dict = dataclasses.field(default_factory=dict)

    def read(self, outputs, now=None):
        """Bus lines for the adapter outputs given, at time now.

        Drives answer ATN with DATA and RESET with reset_answer; crosstalk too.
        After RESET is released (booted_at) the drives hold CLK and DATA until
        boot_clk_s, then DATA until boot_s.
        """
        lines = Lines(outputs) | self.held | self.hung | self.booting(now)
        if not self.powered:
            lines |= self.unpowered_lines
        elif self.drives or self.devices:
            lines |= Lines.DATA if outputs & Lines.ATN else Lines(0)
            lines |= self.reset_answer if outputs & Lines.RESET else Lines(0)
        if outputs:
            lines |= self.crosstalk
        return lines

    def booting(self, now):
        """The lines the drives hold while they boot, at time now."""
        if now is None or self.booted_at is None or not self.powered:
            return Lines(0)
        if not (self.drives or self.devices):
            return Lines(0)
        since = now - self.booted_at + TIME_EPSILON_S
        if since < self.boot_clk_s:
            return Lines.CLK | Lines.DATA
        return Lines.DATA if since < self.boot_s else Lines(0)

    def changes(self, now):
        """Times after now at which the boot changes the lines."""
        if self.booted_at is None:
            return []
        return [
            t for t in (self.booted_at + self.boot_clk_s, self.booted_at + self.boot_s) if t > now
        ]


@dataclasses.dataclass
class Running:
    """The command the fake app is executing."""

    op: int
    tag: int
    code: int
    in_len: int
    out_left: int
    timeout_s: float
    sent: int = 0
    flags: int = 0
    params: bytes = b""
    out: bytearray = dataclasses.field(default_factory=bytearray)


def sniff_records(ms, budget, lines, edges):
    """(device seconds, record) of a sniff of ms with the given EDGE events."""
    wraps = math.ceil(ms * CLOCK_HZ / 1000 / 65536)
    time_kind = TRACE["kind_time"] << 30
    out = [(0.0, time_kind), (0.0, int(lines) << 16)]
    events = [(t, l) for t, l in edges if t < wraps * WRAP_S]
    for count in range(1, wraps):
        for t, line_set in [e for e in events if (count - 1) * WRAP_S <= e[0] < count * WRAP_S]:
            tick = int(round(t * CLOCK_HZ)) & 0xFFFF
            out.append((t, tick | int(line_set) << 16))
        out.append((count * WRAP_S, time_kind | count))
    end = TRACE["end_duration"]
    if len(out) >= budget:
        out, end = out[: budget - 1], TRACE["end_done"]
    out.append((out[-1][0] if end != TRACE["end_duration"] else wraps * WRAP_S, end_record(end)))
    return out


STATUS_FLAG_EOI = 1 << SPEC_FLAGS["eoi"]
STATUS_FLAG_OVERRUN = 1 << SPEC_FLAGS["trace_overrun"]


class FakeApp:  # pylint: disable=too-many-instance-attributes
    """xumer's minimal or full image as the host sees it, per its identify block."""

    def __init__(self, board, identify, reset_cause):
        self.board = board
        self.vid, self.pid = VID, PID
        self.product = board.product
        self.serial = board.serial
        block = bytearray(identify)
        block[59] = reset_cause
        self.identify_block = bytes(block)
        self.image_caps = Caps(int.from_bytes(block[8:16], "little"))
        self.identified = False
        self.version_ok = False
        self.queue = []
        self.outputs = Lines(0)
        self.running = None
        self.waiting = None
        self.last = (0, 0, 0)
        self.toggles = {EP_IN: 0, EP_OUT: 0}
        self.host_toggles = {EP_IN: 0, EP_OUT: 0}
        self.role = None
        self._bus = None

    @property
    def caps(self):
        """The image's capabilities, less the timed transports without models."""
        caps = self.image_caps
        for cap, ops in MODEL_CAPS.items():
            if not all(op in self.board.models for op in ops):
                caps &= ~cap
        return caps

    @property
    def bus(self):
        """The addressing state of the board's IEC bus."""
        if self._bus is None or self._bus.iec is not self.board.iec:
            self._bus = IecBus(self.board.iec)
        return self._bus

    @property
    def clock(self):
        """The board's clock."""
        return self.board.clock

    def lines(self, at=None):
        """Bus lines now (or at time at); an image without raw reads none."""
        if not self.caps & Caps.raw:
            return Lines(0)
        return self.board.iec.read(self.outputs, self.clock.now if at is None else at)

    def release(self):
        """Release every adapter output."""
        self.role = None
        if "keep_outputs" not in self.board.faults:
            self.outputs = Lines(0)

    def control_in(self, request_type, request, value, length):
        """Vendor IN requests."""
        faults = self.board.faults
        if request_type == VENDOR_IN and request == REQUESTS["identify"] and length == 64:
            if "identify_stall" in faults:
                raise Stalled("identify stalled")
            self.identified = True
            self.version_ok = (value >> 8, value & 0xFF) == tuple(self.identify_block[4:6])
            block = bytearray(self.identify_block)
            block[8:16] = int(self.caps).to_bytes(8, "little")
            block = bytes(block)
            if "bad_magic" in faults:
                block = b"NOPE" + block[4:]
            return block
        if request_type == VENDOR_IN and request == REQUESTS["abort"] and length == 8:
            return self.abort()
        if (
            request_type == VENDOR_IN
            and request == REQUESTS["lines"]
            and value == 0
            and length == 2
            and self.caps & Caps.raw
        ):
            return bytes([int(self.lines()), int(self.outputs)])
        raise Stalled(f"request 0x{request:02x} stalled")

    def abort(self):
        """The abort request: end what runs and empty its IN queue, release outputs.

        With nothing running, IN packets already sent to the banks stay there.
        """
        now = self.clock.now
        running = self.running is not None or any(due > now for due, _ in self.queue)
        tag, op, count = self.last if running else (0, 0, 0)
        if running:
            self.queue.clear()
        self.running = None
        self.release()
        return struct.pack("<HBBI", tag, op, int(running), count)

    def clear_feature(self, endpoint):
        """CLEAR_FEATURE(ENDPOINT_HALT): the device resets its data toggle."""
        if endpoint not in self.toggles:
            raise Stalled("no such endpoint")
        self.toggles[endpoint] = 0
        return 0

    def control_out(self, request_type, request, value, data):
        """Vendor OUT requests."""
        if request_type != VENDOR_OUT or data:
            raise Stalled("stalled")
        if request == REQUESTS["enter_dfu"] and value == REQUESTS["dfu_magic"]:
            if "no_enter" not in self.board.faults:
                self.release()
                self.board.switch("bootloader", self.board.dfu_delay)
            return 0
        if request == REQUESTS["reboot"] and value == REQUESTS["reboot_magic"]:
            self.release()
            self.board.switch("app", self.board.reboot_delay, reset_cause=WDRF)
            return 0
        raise Stalled("stalled")

    def bulk_out(self, endpoint, data):
        """A command header, or OUT data of the running command."""
        if endpoint != EP_OUT:
            raise Stalled("no such endpoint")
        data = b"".join(
            data[start : start + BANK_BYTES]
            for start in range(0, len(data), BANK_BYTES)
            if self._transfer_packet(EP_OUT)
        )
        if self.running is not None and self.running.out_left:
            self._out_data(data)
        elif len(data) >= COMMAND.size:
            self._command(data)
        return len(data)

    def _transfer_packet(self, endpoint):
        """One packet's DATA0/DATA1 handshake; whether the receiver keeps it."""
        kept = self.toggles[endpoint] == self.host_toggles[endpoint]
        if endpoint == EP_IN or kept:
            self.toggles[endpoint] ^= 1
        if endpoint == EP_OUT or kept:
            self.host_toggles[endpoint] ^= 1
        return kept

    def clear_halt(self, endpoint):
        """The host stack's clear-halt: CLEAR_FEATURE and its own toggle reset."""
        self.clear_feature(endpoint)
        self.host_toggles[endpoint] = 0
        return 0

    def _push(self, packet, due=None):
        self.queue.append((self.clock.now if due is None else due, bytes(packet)))

    def _status(self, code, *, count=0, detail=0, flags=0, due=None):
        run = self.running
        self.running = None
        if "drop_status" in self.board.faults:
            return
        if run.in_len and run.sent == 0:
            self._push(b"", due)
        lines = int(self.lines(due))
        self._push(
            STATUS.pack(STATUS_MAGIC, run.op, code, run.tag, flags, lines, count, detail), due
        )

    def _out_data(self, data):
        run = self.running
        take = data[: run.out_left]
        run.out_left -= len(take)
        if run.op != Op.echo:
            run.out += take
            if run.out_left == 0:
                if run.code != Status.ok:
                    self._status(run.code)
                elif run.op in MODEL_OPS:
                    self._model()
                else:
                    self._iec(run.params)
            return
        if run.code == Status.ok and run.op == Op.echo:
            room = max(0, run.in_len - run.sent)
            echoed = take[:room]
            for start in range(0, len(echoed), BANK_BYTES):
                self._push(echoed[start : start + BANK_BYTES])
            run.sent += len(echoed)
            self.last = (run.tag, run.op, run.sent)
        if run.out_left == 0:
            if run.code == Status.ok and run.sent % BANK_BYTES == 0 and run.sent < run.in_len:
                if run.sent:
                    self._push(b"")
            self._status(run.code, count=run.sent if run.code == Status.ok else 0)

    def verdict(self, header):
        """Status code for a command header, in the spec's precedence."""
        magic, op, flags, _, plen, _, out_len, in_len, timeout_ms = COMMAND.unpack_from(header)
        params = header[COMMAND.size : COMMAND.size + plen]
        if not self.identified:
            return Status.not_identified
        if not self.version_ok:
            return Status.version
        entry = OPS.get(op)
        if (
            magic != COMMAND_MAGIC
            or plen > PARAMS_MAX
            or len(params) != plen
            or op not in Op.__members__.values()
            or not TIMEOUT_MIN_MS <= timeout_ms <= TIMEOUT_MAX_MS
        ):
            return Status.bad_request
        traced = flags & FLAG_TRACE
        if out_len and in_len and op != Op.echo and not traced:
            return Status.bad_request
        if entry is not None and (
            plen != entry[0] or (out_len and not entry[1]) or not params_ok(op, params, in_len)
        ):
            return Status.bad_request
        if traced and op in TRACEABLE and in_len < TRACE_IN_MIN:
            return Status.bad_request
        if entry is None or not self.caps & entry[3]:
            return Status.not_supported
        if traced and (op not in TRACEABLE or not self.caps & Caps.trace_active):
            return Status.not_supported
        clk2 = flags & FLAG_CLK2
        if (op == Op.srq_stream and not clk2) or (op in (Op.xb_read, Op.xb_write) and clk2):
            return Status.not_supported
        return Status.ok

    def _command(self, header):
        _, op, flags, tag, plen, _, out_len, in_len, timeout_ms = COMMAND.unpack_from(header)
        params = header[COMMAND.size : COMMAND.size + plen]
        code = self.verdict(header)
        keep = code == Status.ok and op in IEC_OPS
        if keep:
            self.outputs = Lines(role_outputs(self.role))
        elif code != Status.ok or op != Op.lines_set or self.role is not None:
            self.release()
        self.running = Running(op, tag, code, in_len, out_len, timeout_ms / 1000, 0, flags, params)
        self.last = (tag, op, 0)
        if out_len:
            return
        if code != Status.ok:
            self._status(code)
            return
        if op in IEC_OPS:
            self._iec(params)
            return
        if flags & FLAG_TRACE:
            self._records(Synth(int(self.outputs), 0).finish(in_len // RECORD_BYTES)[0])
        if op in MODEL_OPS:
            self._model()
            return
        getattr(self, f"_op_{Op(op).name}")(params)

    def _records(self, records, due=None):
        """Push trace records as IN packets; returns the bytes pushed."""
        data = np.asarray(records, dtype="<u4").tobytes()
        for start in range(0, len(data), BANK_BYTES):
            self._push(data[start : start + BANK_BYTES], due)
        self.running.sent = len(data)
        if len(data) % BANK_BYTES == 0 and len(data) < self.running.in_len:
            self._push(b"", due)
        return len(data)

    def _iec(self, params):
        """An IEC op on the simulated bus; traced, its records come before the status."""
        run = self.running
        if self.lines() & (Lines.ATN | Lines.RESET):
            self.release()
            self._status(Status.bus_busy)
            return
        role = self.role
        if run.op == Op.iec_write:
            params = bytes([bool(run.flags & FLAG_EOI_LAST)])
        traced = run.flags & FLAG_TRACE
        limit = run.in_len // RECORD_BYTES if traced else run.in_len
        result = Ops(self.bus).run(run.op, params, bytes(run.out), limit)
        self.role = self.bus.role if result.code == Status.ok else None
        if run.op in (Op.iec_write, Op.iec_read) and result.code == Status.ok:
            self.role = role
        self.outputs = Lines(role_outputs(self.role))
        due = self.clock.now + duration(result.script)
        if result.code == Status.timeout:
            due = self.clock.now + run.timeout_s
        flags = STATUS_FLAG_EOI if result.eoi else 0
        if traced:
            device = {"talker": int(Lines.DATA), "listener": int(Lines.CLK)}.get(role, 0)
            synth = Synth(role_outputs(role), device)
            synth.play(result.script)
            records, overrun = synth.finish(run.in_len // RECORD_BYTES)
            self._records(records, due)
            flags |= STATUS_FLAG_OVERRUN if overrun else 0
        elif result.data:
            for start in range(0, len(result.data), BANK_BYTES):
                self._push(result.data[start : start + BANK_BYTES], due)
            run.sent = len(result.data)
            if run.sent % BANK_BYTES == 0 and run.sent < run.in_len:
                self._push(b"", due)
        self.last = (run.tag, run.op, result.count)
        self._status(result.code, count=result.count, flags=flags, due=due)

    def _model(self):
        """A timed-transport op served by its registered model."""
        run = self.running
        model = self.board.models[Op(run.op)]
        in_data, outcome = model(Op(run.op), run.flags, bytes(run.out), run.in_len, self.bus)
        outcome = outcome if isinstance(outcome, Outcome) else Outcome(Status(outcome))
        due = self.clock.now + (
            run.timeout_s if outcome.code == Status.timeout else outcome.seconds
        )
        in_data = b"" if run.flags & FLAG_TRACE else bytes(in_data)[: run.in_len]
        if in_data:
            for start in range(0, len(in_data), BANK_BYTES):
                self._push(in_data[start : start + BANK_BYTES], due)
            run.sent = len(in_data)
            if run.sent % BANK_BYTES == 0 and run.sent < run.in_len:
                self._push(b"", due)
        count = outcome.count
        if count is None:
            count = len(in_data) if OPS[run.op][2] else len(run.out) * (outcome.code == Status.ok)
        self.last = (run.tag, run.op, count)
        self._status(outcome.code, count=count, detail=outcome.detail, flags=outcome.flags, due=due)

    def _op_lines_set(self, params):
        mask, value = params
        self.outputs = Lines((int(self.outputs) & ~mask | value & mask) & int(ALL_LINES))
        self._status(Status.ok, detail=int(self.outputs))

    def _op_lines_wait(self, params):
        mask, value = params
        start = self.clock.now
        limit = start + self.running.timeout_s
        for at in [start, *self.board.iec.changes(start)]:
            if at <= limit and int(self.lines(at)) & mask == value:
                self._status(Status.ok, detail=int(round((at - start) * 1e6)), due=at)
                return
        self.waiting = self.running
        self.queue.append((self.clock.now + self.running.timeout_s, None))

    def _op_release_time(self, params):
        line, hold_us = struct.unpack("<BH", params)
        bit = Lines(1 << line)
        iec = self.board.iec
        due = self.clock.now + hold_us / 1e6
        if hold_us / 1e6 > self.running.timeout_s:
            self._status(Status.timeout, due=self.clock.now + self.running.timeout_s)
            return
        if iec.powered and not iec.held & bit:
            self._status(Status.ok, detail=iec.release_clocks, due=due)
        else:
            self._status(Status.timeout, detail=RELEASE_TIMEOUT_CLOCKS, due=due)

    def _op_bus_reset(self, params):
        hold_ms, settle_ms = struct.unpack("<HH", params)
        iec = self.board.iec
        if self.lines() & Lines.RESET:
            self._status(Status.bus_busy)
            return
        end = self.clock.now + hold_ms / 1000
        boot_ms = int(round(iec.boot_s * 1000))
        for drive in iec.devices.values():
            drive.reset()
        iec.hung = iec.stick.pop(0) if iec.stick else Lines(0)
        iec.booted_at = end
        self._bus = None
        if settle_ms == 0:
            self._status(Status.ok, due=end)
        elif (
            iec.powered
            and not (iec.held | iec.hung) & (Lines.CLK | Lines.DATA)
            and boot_ms <= settle_ms
        ):
            self._status(Status.ok, detail=boot_ms, due=end + iec.boot_s)
        else:
            self._status(Status.timeout, detail=settle_ms, due=end + settle_ms / 1000)

    def _op_echo(self, params):
        del params
        self._out_data(b"")

    def _op_sniff(self, params):
        (ms,) = struct.unpack("<I", params)
        run = self.running
        code = Status.ok if ms / 1000 <= run.timeout_s else Status.timeout
        ms = min(ms, int(round(run.timeout_s * 1000)))
        start = self.clock.now
        scale = 1.0 + self.board.clock_ppm * 1e-6
        first = self.lines()
        iec = self.board.iec
        edges = [(t, lines | iec.held | iec.hung) for t, lines in iec.edges]
        records = sniff_records(ms, run.in_len // RECORD_BYTES, first, edges)
        due = [start + t / scale for t, _ in records]
        data = np.array([r for _, r in records], dtype="<u4").tobytes()
        per = BANK_BYTES // RECORD_BYTES
        for first in range(0, len(records), per):
            last = min(first + per, len(records)) - 1
            self._push(data[first * RECORD_BYTES : (last + 1) * RECORD_BYTES], due[last])
        run.sent = len(data)
        if run.sent % BANK_BYTES == 0 and run.sent < run.in_len:
            self._push(b"", due[-1])
        self._status(code, count=len(data), detail=len(records), due=due[-1])

    def bulk_in(self, endpoint, length, timeout):
        """Queued IN packets up to length; a short packet ends the transfer."""
        if endpoint != EP_IN:
            raise Stalled("no such endpoint")
        out = bytearray()
        while len(out) < length:
            if not self.queue:
                if out:
                    break
                self.clock.sleep(timeout)
                raise XumerTimeout("no IN data")
            due, packet = self.queue[0]
            if due > self.clock.now:
                if due - self.clock.now > timeout:
                    self.clock.sleep(timeout)
                    raise XumerTimeout("no IN data in time")
                self.clock.sleep(due - self.clock.now)
            if packet is None:
                self.queue.pop(0)
                self._wait_ended()
                continue
            self.queue.pop(0)
            if not self._transfer_packet(EP_IN):
                continue
            out += packet
            if len(packet) < BANK_BYTES:
                break
        return bytes(out[:length])

    def _wait_ended(self):
        self.running, self.waiting = self.waiting, None
        self.release()
        self._status(Status.timeout, detail=int(self.running.timeout_s * 1e6))


def params_ok(op, params, in_len):
    """The per-op parameter checks of the firmware."""
    if op in (Op.lines_set, Op.lines_wait):
        return params[0] <= int(ALL_LINES) and params[1] <= int(ALL_LINES)
    if op == Op.release_time:
        return params[0] < len(Lines)
    if op == Op.sniff:
        (ms,) = struct.unpack("<I", params)
        return 1 <= ms <= TRACE["sniff_duration_max_ms"] and in_len >= 3 * RECORD_BYTES
    if op in (Op.iec_listen, Op.iec_talk):
        return params[0] <= DEVICE_MAX and (params[1] < 0x20 or params[1] == SA_NONE)
    if op in (Op.iec_open, Op.iec_close):
        return params[0] <= DEVICE_MAX and params[1] < 0x10
    if op == Op.iec_atn:
        return params[0] <= 2
    if op == Op.srq_stream:
        return in_len % STREAM["in_len_multiple"] == 0 and in_len >= STREAM["in_len_min"]
    return True


class FakeBootloader:
    """The factory DFU bootloader (doc 7618) over the board's flash."""

    def __init__(self, board):
        self.board = board
        self.vid, self.pid = DFU_VID, DFU_PID
        self.product = None
        self.serial = None
        self.secure = True
        self.status = DfuStatus.OK
        self.state = DfuState.DFU_IDLE
        self.upload = None
        self.start = False
        self.busy = 1 if "busy_once" in board.faults else 0

    @staticmethod
    def clear_feature(endpoint):
        """The bootloader has no bulk endpoints."""
        raise Stalled(f"no endpoint 0x{endpoint:02x}")

    clear_halt = clear_feature

    def _fail(self, status):
        self.status = status
        self.state = DfuState.DFU_ERROR

    def control_out(self, request_type, request, value, data):
        """DNLOAD, CLRSTATUS and ABORT."""
        del value
        if request_type != 0x21:
            raise Stalled("not a DFU class request")
        if request in (Request.CLRSTATUS, Request.ABORT):
            self.status, self.state = DfuStatus.OK, DfuState.DFU_IDLE
            return 0
        if request != Request.DNLOAD:
            raise Stalled("unsupported DFU request")
        data = bytes(data)
        if not data:
            if self.start and "no_start" not in self.board.faults:
                self.board.switch("app", self.board.start_delay, reset_cause=0)
            return 0
        self._command(data)
        return len(data)

    def _command(self, data):
        faults = self.board.faults
        if data[:3] == b"\x04\x00\xff":
            if "erase_fails" in faults:
                self._fail(DfuStatus.ERR_ERASE)
                return
            self.board.flash[:] = 0xFF
            self.secure = False
            return
        if data[:2] == b"\x04\x03":
            self.start = True
            return
        if self.secure:
            self._fail(DfuStatus.ERR_WRITE)
            return
        start, end = (data[2] << 8) | data[3], (data[4] << 8) | data[5]
        if end < start or end >= APP_MAX_BYTES:
            self._fail(DfuStatus.ERR_ADDRESS)
            return
        if data[:2] == b"\x01\x00":
            offset = COMMAND_FRAME + start % COMMAND_FRAME
            payload = np.frombuffer(data[offset : len(data) - SUFFIX_BYTES], dtype=np.uint8)
            if payload.size != end - start + 1:
                self._fail(DfuStatus.ERR_FILE)
                return
            self.board.flash[start : end + 1] = payload
            if "corrupt_write" in faults:
                self.board.flash[start] ^= 0x01
            return
        if data[:2] == b"\x03\x00":
            self.upload = (start, end)
            return
        if data[:2] == b"\x03\x01":
            if "blank_fails" in faults or (self.board.flash[start : end + 1] != 0xFF).any():
                self._fail(DfuStatus.ERR_CHECK_ERASED)
            return
        raise Stalled("unknown command")

    def control_in(self, request_type, request, value, length):
        """GETSTATUS, GETSTATE and UPLOAD."""
        del value
        if request_type != 0xA1:
            raise Stalled("not a DFU class request")
        if request == Request.GETSTATUS:
            if self.busy:
                self.busy -= 1
                return bytes([DfuStatus.OK, 5, 0, 0, DfuState.DFU_DNBUSY, 0])[:length]
            return bytes([self.status, 0, 0, 0, self.state, 0])[:length]
        if request == Request.GETSTATE:
            return bytes([self.state])[:length]
        if request == Request.UPLOAD and self.upload is not None:
            start, end = self.upload
            self.upload = None
            return self.board.flash[start : end + 1].tobytes()[:length]
        raise Stalled("unsupported DFU request")

    def bulk_out(self, endpoint, data):
        """The bootloader has no bulk endpoints."""
        raise Stalled(f"no endpoint 0x{endpoint:02x} ({len(data)} bytes)")

    def bulk_in(self, endpoint, length, timeout):
        """The bootloader has no bulk endpoints."""
        del timeout
        raise Stalled(f"no endpoint 0x{endpoint:02x} ({length} bytes)")


class FakeUpstream(FakeBootloader):
    """Other firmware with the upstream ID: it answers nothing xumer asks."""

    def __init__(self, board):
        super().__init__(board)
        self.vid, self.pid = UPSTREAM_VID, UPSTREAM_PID
        self.product = "upstream"

    def control_out(self, request_type, request, value, data):
        raise Stalled("stalled")

    def control_in(self, request_type, request, value, length):
        raise Stalled("stalled")


class FakeBoard:  # pylint: disable=too-many-instance-attributes
    """One adapter: its flash, and which program is on the bus."""

    def __init__(self, clock, *, mode="app", image=None, serial="0123456789ABCDEF0123", bus=1):
        self.clock = clock
        self.serial = serial
        self.product = PRODUCT
        self.bus = bus
        self.address = 1
        self.flash = np.full(APP_MAX_BYTES, 0xFF, dtype=np.uint8)
        if image is not None:
            self.flash[:] = image.data
        self.faults = set()
        self.models = {}
        self._devices = {}
        self.dfu_delay = 1.0
        self.start_delay = 1.0
        self.reboot_delay = 1.0
        self.stale_s = 0.0
        self._stale = None
        self.iec = FakeIec()
        self.clock_ppm = 0.0
        self.port_enabled = True
        self.claim_busy_s = 0.0
        self.appeared = clock.now
        self.seen = []
        self.device = None
        self._pending = None
        self._guard = None
        self._become(mode, PORF)

    @classmethod
    def full(cls, clock=None):
        """Powered full-image simulation without a firmware build."""
        board = cls(clock or FakeClock(), mode="off")
        board.flash[:IDENTIFY_BYTES] = np.frombuffer(full_identity(), dtype=np.uint8)
        board._become("app", PORF)
        board.iec.powered = True
        return board

    def register(self, dev, drive, models=None):
        """Install an IEC device and select its timed transports."""
        if not 0 <= dev <= DEVICE_MAX or models and not MODEL_OPS.issuperset(models):
            raise ValueError("invalid device or timed op")
        self.iec.devices[dev] = drive
        self._devices[dev] = dict(models or {})
        self.select(dev)

    def select(self, dev):
        """Route unaddressed timed commands to one registered device."""
        self.models = self._devices[dev]

    def _become(self, mode, reset_cause, at=None):
        self.address += 1
        self.appeared = self.clock.now if at is None else at
        self._guard = None
        if mode == "app":
            try:
                identify = hexfile.find_identity(self.flash).raw
            except hexfile.HexError:
                identify = None
            if identify is None or "app_hangs" in self.faults:
                self.device = None
                return
            self.device = FakeApp(self, identify[:IDENTIFY_BYTES], reset_cause)
            if not self.port_enabled:
                self._guard = (self.clock.now if at is None else at) + ENUMERATION_GUARD_S
        elif mode == "bootloader":
            self.device = FakeBootloader(self)
        elif mode == "upstream":
            self.device = FakeUpstream(self)
        else:
            self.device = None

    def switch(self, mode, delay, reset_cause=0):
        """Leave the bus now and come back as mode after delay seconds.

        For stale_s the host still lists the old device, which can no longer be opened.
        """
        if self.stale_s:
            self._stale = (self.clock.now + self.stale_s, self.info())
        self.device = None
        self._guard = None
        self._pending = (self.clock.now + delay, mode, reset_cause)

    def set_port(self, enabled):
        """Enable or disable the hub port; a disabled port hides the device from the host."""
        self.present()
        self.port_enabled = enabled
        self.present()

    def _next_event(self):
        events = [] if self._pending is None else [(self._pending[0], "pending")]
        if self._guard is not None:
            events.append((self._guard, "guard"))
        return min(events) if events else None

    def present(self):
        """The device on the bus now, after any due transition.

        An application that no host has configured within the enumeration guard
        enters the bootloader. A host configures it as soon as the port lets it.
        """
        while (event := self._next_event()) is not None and event[0] <= self.clock.now:
            when, kind = event
            if kind == "guard":
                self._pending = None
                self._become("bootloader", 0, when)
            else:
                _, mode, cause = self._pending
                self._pending = None
                self._become(mode, cause, when)
        if not self.port_enabled:
            return None
        self._guard = None
        if self.device is not None and (not self.seen or self.seen[-1] != self.device.pid):
            self.seen.append(self.device.pid)
        return self.device

    def info(self):
        """DeviceInfo of the device on the bus, or None."""
        device = self.present()
        if device is None:
            if self._stale is not None and self.clock.now < self._stale[0]:
                return self._stale[1]
            return None
        return DeviceInfo(device.vid, device.pid, self.bus, self.address)


class FakeHandle(Handle):
    """An open fake device; Disconnected once it has left the bus."""

    def __init__(self, board, device, info):
        self.board = board
        self.device = device
        self.info = info
        self.claimed = set()
        self.closed = False

    def _live(self):
        if self.closed:
            raise Disconnected("handle closed")
        if self.board.present() is not self.device:
            raise Disconnected(f"{self.info.ident} left the bus")
        return self.device

    def product(self):
        return self._live().product

    def serial(self):
        return self._live().serial

    def claim(self, interface=0):
        """Busy while another service holds it: claim_busy_s after the device appeared."""
        self._live()
        if self.board.clock.now < self.board.appeared + self.board.claim_busy_s:
            raise Busy(f"{self.info.ident}: interface claimed elsewhere")
        self.claimed.add(interface)

    def release(self, interface=0):
        self.claimed.discard(interface)

    def control_in(self, request_type, request, value, index, length, timeout):
        del index, timeout
        return bytes(self._live().control_in(request_type, request, value, length))

    def control_out(self, request_type, request, value, index, data, timeout):
        del timeout
        device = self._live()
        if (request_type, request, value) == CLEAR_HALT:
            return device.clear_feature(index)
        return device.control_out(request_type, request, value, bytes(data))

    def bulk_in(self, endpoint, length, timeout):
        return bytes(self._live().bulk_in(endpoint, length, timeout))

    def bulk_out(self, endpoint, data, timeout):
        del timeout
        return self._live().bulk_out(endpoint, bytes(data))

    def clear_halt(self, endpoint, timeout):
        del timeout
        return self._live().clear_halt(endpoint)

    def close(self):
        self.closed = True


class FakeBackend(Backend):
    """Fake boards on a fake bus."""

    def __init__(self, clock, boards=()):
        self.clock = clock
        self.boards = list(boards)
        self.opened = []
        self.closed = False

    def devices(self):
        return [info for info in (board.info() for board in self.boards) if info is not None]

    def open(self, info):
        for board in self.boards:
            if board.info() == info and board.present() is not None:
                handle = FakeHandle(board, board.present(), info)
                self.opened.append(handle)
                return handle
        raise Disconnected(f"{info.ident} at {info.bus}:{info.address} is gone")

    def close(self):
        self.closed = True
