"""Discovery, identification and the management requests of an adapter."""

import contextlib
import dataclasses
import struct
import threading
import time
import warnings

from xumer.backend import LibusbBackend
from xumer.constants import (
    ABORT_REPLY_BYTES,
    BANK_BYTES,
    BUDGETS,
    CLAIM_POLL_S,
    CLAIM_RETRY_S,
    CLOCK_HZ,
    COMMAND_MAGIC,
    COMMAND_TIMEOUT_S,
    CONTROL_TIMEOUT_S,
    HOST,
    IEC,
    DFU_PID,
    DFU_VID,
    EP_IN,
    EP_OUT,
    IDENTIFY_BYTES,
    PARAMS_MAX,
    PID,
    PRODUCT,
    PROTOCOL,
    REQUESTS,
    STATUS_BYTES,
    TIMEOUT_MAX_MS,
    TIMEOUT_MIN_MS,
    TRACE,
    UNPOWERED,
    USB,
    VENDOR_IN,
    VENDOR_OUT,
    VID,
    Caps,
    Lines,
    Op,
    Status,
    line_names,
)
from xumer.errors import (
    AdapterNotFound,
    BusBusy,
    Busy,
    DeviceNotPresent,
    InBootloader,
    InDataLost,
    NotSupported,
    ProtocolError,
    ResetFailed,
    TransferError,
    XumerError,
    XumerTimeout,
)
from xumer.identity import parse_abort, parse_identify, parse_status
from xumer.session import RecordingBackend, ReplayBackend
from xumer.spec import SPEC_DIGEST
from xumer import stream as streaming
from xumer import trace as tracing

COMMAND = struct.Struct("<HBBHBBIII")
LINES_REPLY_BYTES = 2
SNIFF_READ = 2 * BANK_BYTES
SNIFF_MARGIN_S = 1.0
RESET_MARGIN_S = 1.0
RESET_BOOT_CLK_MS = 500
RESET_ATTEMPTS = 10
U16_MAX = 0xFFFF
CLOCKS_PER_US = CLOCK_HZ / 1_000_000
UNPOWERED_TEXT = "bus unpowered: no pull-ups"
TRANSFER_ERRORS = (Status.frame, Status.sync_lost, Status.out_underrun, Status.stream_end)
FLAG_TRACE = 1 << 7
FLAG_CLK2 = 1 << 0
STREAM_TRANSFER = HOST["stream_transfer_bytes"]
STREAM_INFLIGHT = HOST["stream_inflight"]
TRACE_BYTES = 1 << 16
STALE_WAIT_S = 0.02
STALE_PACKETS = 4


@dataclasses.dataclass
class TraceLog:
    """The active traces of the ops run inside Adapter.traced(), one Trace per op."""

    ops: list = dataclasses.field(default_factory=list)
    budget: int = TRACE_BYTES
    incomplete: tuple[Op, tracing.Trace] | None = None

    def summary(self):
        """JSON-friendly summary of each op's trace."""
        return [{"op": Op(trace.status.op).name, **trace.summary()} for trace in self.ops]


@dataclasses.dataclass(frozen=True)
class LineState:
    """The lines request: bus lines and the adapter's own outputs."""

    bus: Lines
    outputs: Lines


@dataclasses.dataclass(frozen=True)
class ResetResult:
    """A reset by state (docs/spec/iec.md#reset-by-state).

    settle_s and clk_s: seconds from the release of RESET to boot done and to
    boot started (None without the wait). failed: (attempt, lines) of each
    attempt whose boot did not start.
    """

    settle_s: float | None
    lines: Lines
    attempts: int = 1
    clk_s: float | None = None
    failed: tuple = ()


@dataclasses.dataclass(frozen=True)
class Pending:
    """A command sent whose status has not been read; expires is on the adapter's clock."""

    op: int
    tag: int
    expires: float


def _trailing_status(pending, data):
    """The pending command's status block when data ends with one counting bytes not in data."""
    if len(data) < STATUS_BYTES:
        return None
    try:
        status = parse_status(data[-STATUS_BYTES:])
    except ProtocolError:
        return None
    ours = (status.op, status.tag) == (pending.op, pending.tag)
    return status if ours and status.count > len(data) - STATUS_BYTES else None


def unpowered(lines):
    """Whether lines show the no-pull-ups pattern: ATN, CLK and DATA asserted."""
    return Lines(lines) & UNPOWERED == UNPOWERED


class SystemClock:
    """Wall-clock time for waits."""

    @staticmethod
    def monotonic():
        """Seconds from an arbitrary start."""
        return time.monotonic()

    @staticmethod
    def sleep(seconds):
        """Wait."""
        time.sleep(seconds)


def claim(handle, clock, found_at, interface=0):
    """Claim an interface, retrying Busy until CLAIM_RETRY_S after found_at.

    See docs/spec/usb.md#claiming-after-enumeration.
    """
    while True:
        try:
            handle.claim(interface)
            return
        except Busy:
            if clock.monotonic() - found_at >= CLAIM_RETRY_S:
                raise
        clock.sleep(CLAIM_POLL_S)


def host_protocol():
    """wValue of identify: the library's protocol version."""
    return (PROTOCOL[0] << 8) | PROTOCOL[1]


def is_app(info):
    """Whether a device has xumer's ID (product string not yet checked)."""
    return (info.vid, info.pid) == (VID, PID)


def is_bootloader(info):
    """Whether a device has the DFU bootloader's ID."""
    return (info.vid, info.pid) == (DFU_VID, DFU_PID)


def candidates(backend, serial=None):
    """(info, handle, serial) of devices with xumer's ID and product string.

    Devices that fail the product string, or the serial filter, are closed
    without any request beyond their string descriptors.
    """
    out = []
    for info in backend.devices():
        if not is_app(info):
            continue
        handle = backend.open(info)
        try:
            if handle.product() != PRODUCT:
                handle.close()
                continue
            found = handle.serial()
        except XumerError:
            handle.close()
            continue
        if serial is not None and found != serial:
            handle.close()
            continue
        out.append((info, handle, found))
    return out


def identify_handle(handle, timeout=CONTROL_TIMEOUT_S, serial=None):
    """Send identify on an open handle and decode the reply."""
    raw = handle.control_in(
        VENDOR_IN, REQUESTS["identify"], host_protocol(), 0, IDENTIFY_BYTES, timeout
    )
    return parse_identify(raw, serial=serial)


def make_backend(backend=None, record=None, replay=None):
    """(backend to use, close function) for the options given.

    A libusb backend made here is closed by the close function; one passed in
    is left open. A recording is written when the close function runs.
    """
    if replay is not None:
        replayed = ReplayBackend(replay)
        return replayed, replayed.close
    base = backend if backend is not None else LibusbBackend()
    closers = [] if backend is not None else [base.close]
    if record is not None:
        recording = RecordingBackend(base, record)
        closers.insert(0, recording.close)
        base = recording

    def close():
        for func in closers:
            func()

    return base, close


class Adapter:  # pylint: disable=too-many-public-methods
    """An open xumer adapter."""

    retry_resets = True

    @property
    def reset_attempts(self):
        """Maximum pulses per reset request, including the initial pulse."""
        return RESET_ATTEMPTS if self.retry_resets else 1

    def __init__(  # pylint: disable=too-many-arguments
        self, handle, identity, *, on_close=None, timeout=CONTROL_TIMEOUT_S, raw=False, clock=None
    ):
        self.handle = handle
        self.identity = identity
        self.caps = identity.caps
        self.timeout = timeout
        self.raw = raw
        self.clock = clock or SystemClock()
        self._on_close = on_close
        self._commands = 0
        self._open = True
        self.on_event = None
        self._pending = None
        self._command_slot = threading.Lock()
        self.stale = 0
        self._trace = None
        self._iec = None
        self._dos = None

    @classmethod
    def open(  # pylint: disable=too-many-arguments
        cls,
        serial=None,
        *,
        raw=False,
        backend=None,
        record=None,
        replay=None,
        timeout=CONTROL_TIMEOUT_S,
        clock=None,
    ):
        """Find, claim and identify one adapter (docs/spec/usb.md#identifying-the-device)."""
        backend, close = make_backend(backend, record, replay)
        clock = clock or SystemClock()
        try:
            adapter = cls._open_on(backend, serial, timeout, close, clock)
        except BaseException:
            close()
            raise
        adapter.raw = raw
        return adapter

    @classmethod
    def _open_on(
        cls, backend, serial, timeout, close, clock
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        found_at = clock.monotonic()
        found = candidates(backend, serial)
        if not found:
            if any(is_bootloader(info) for info in backend.devices()):
                raise InBootloader("only the DFU bootloader (03eb:2ff0) is present")
            raise AdapterNotFound("no xumer adapter found")
        if len(found) > 1:
            for _, handle, _ in found:
                handle.close()
            serials = ", ".join(str(s) for _, _, s in found)
            raise AdapterNotFound(f"several adapters ({serials}); choose one with --serial")
        _, handle, found_serial = found[0]
        try:
            claim(handle, clock, found_at)
            identity = identify_handle(handle, timeout, found_serial)
        except BaseException:
            handle.close()
            raise
        if identity.protocol != PROTOCOL:
            handle.close()
            raise NotSupported(
                f"device protocol {identity.protocol[0]}.{identity.protocol[1]}, "
                f"library {PROTOCOL[0]}.{PROTOCOL[1]}",
                identity=identity,
            )
        adapter = cls(handle, identity, on_close=close, timeout=timeout, clock=clock)
        try:
            adapter.stale = adapter.resync()
        except BaseException:
            handle.close()
            raise
        if identity.spec_digest != SPEC_DIGEST:
            warnings.warn(
                f"device spec digest {identity.spec_digest.hex()} differs from the "
                f"library's {SPEC_DIGEST.hex()}",
                stacklevel=2,
            )
        return adapter

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        """Abort what may still run (releasing every line), release the interface, close."""
        if not self._open:
            return
        self._open = False
        try:
            if self._commands:
                self.abort()
        except XumerError:
            pass
        try:
            self.handle.release(0)
        except XumerError:
            pass
        self.handle.close()
        if self._on_close is not None:
            self._on_close()

    def identify(self):
        """Send identify again and return the identity."""
        self.identity = identify_handle(self.handle, self.timeout, self.identity.serial)
        self.caps = self.identity.caps
        return self.identity

    def abort(self):
        """Abort the running command and reset the bulk endpoints' toggles."""
        raw = self.handle.control_in(
            VENDOR_IN, REQUESTS["abort"], 0, 0, ABORT_REPLY_BYTES, self.timeout
        )
        result = parse_abort(raw)
        if result.was_running:
            for endpoint in (EP_IN, EP_OUT):
                self.handle.clear_halt(endpoint, self.timeout)
        with self._command_slot:
            self._pending = None
        return result

    def _management_out(self, name, magic):
        self.handle.control_out(VENDOR_OUT, REQUESTS[name], REQUESTS[magic], 0, b"", self.timeout)

    def reboot(self):
        """Watchdog reboot; the device re-enumerates."""
        self._management_out("reboot", "reboot_magic")

    def enter_dfu(self):
        """Enter the DFU bootloader."""
        self._management_out("enter_dfu", "dfu_magic")

    def _bank_capacity(self):
        """Bytes available for one lockstep exchange on both endpoints."""
        incoming, outgoing, count = self.identity.banks
        if (incoming, outgoing) != (BANK_BYTES, BANK_BYTES) or not 1 <= count <= USB["banks"]:
            raise NotSupported(
                f"unsupported bulk banks {self.identity.banks}", identity=self.identity
            )
        return count * BANK_BYTES

    def send(self, op, *, flags=0, params=b"", out_len=0, in_len=0, timeout=None):
        """Send a command header; the caller moves the data and reads the status."""
        capacity = self._bank_capacity()
        if (
            op in (Op.xb_read, Op.xb_write, Op.srq_read, Op.srq_write, Op.srq_stream)
            and capacity < BUDGETS["burst_bytes"]
        ):
            raise NotSupported("timed bursts need two banks", identity=self.identity)
        if not 0 <= in_len <= 0xFFFFFFFF or not 0 <= out_len <= 0xFFFFFFFF:
            raise ValueError("bulk lengths must fit unsigned 32-bit fields")
        if len(params) > PARAMS_MAX:
            raise ValueError(f"at most {PARAMS_MAX} parameter bytes")
        timeout = COMMAND_TIMEOUT_S if timeout is None else timeout
        timeout_ms = min(TIMEOUT_MAX_MS, max(TIMEOUT_MIN_MS, int(round(timeout * 1000))))
        with self._command_slot:
            if self._pending is not None:
                raise Busy("command pending, read its status or resync before sending another")
            tag = (self._commands + 1) & 0xFFFF
            header = COMMAND.pack(
                COMMAND_MAGIC, op, flags, tag, len(params), 0, out_len, in_len, timeout_ms
            )
            packet = header + bytes(params)
            self._commands += 1
            self._pending = tag
        self.handle.bulk_out(EP_OUT, packet, self.timeout)
        return Pending(op, tag, self.clock.monotonic() + timeout + self.timeout)

    def _complete(self, pending):
        with self._command_slot:
            if self._pending != pending.tag:
                raise ProtocolError(f"command tag {pending.tag} is no longer pending")
            self._pending = None

    def left(self, pending):
        """Seconds left until a sent command's status is overdue; XumerTimeout once it is."""
        left = pending.expires - self.clock.monotonic()
        if left <= 0:
            raise XumerTimeout(f"op 0x{pending.op:02x}: no status in time")
        return left

    def resync(self):
        """Abort, then drop IN packets left from an earlier command; returns how many."""
        self.abort()
        dropped = 0
        for _ in range(STALE_PACKETS):
            try:
                self.handle.bulk_in(EP_IN, BANK_BYTES, STALE_WAIT_S)
            except XumerTimeout:
                break
            dropped += 1
        return dropped

    def receive_status(self, pending, raw=None):
        """Read (unless raw holds it) and check the status block of a sent command."""
        if raw is None:
            raw = self.handle.bulk_in(EP_IN, STATUS_BYTES, self.left(pending))
        status = parse_status(raw)
        if status.tag != pending.tag or status.op != pending.op:
            self.resync()
            raise ProtocolError(
                f"status for op 0x{status.op:02x} tag {status.tag}, "
                f"sent 0x{pending.op:02x} tag {pending.tag}"
            )
        self._complete(pending)
        return status

    def receive_in(self, pending, in_len, *, chunk, progress=None):
        """IN data up to in_len, chunk bytes per read, then the status.

        Returns (data, status, arrivals), arrivals holding (time, bytes so far)
        per read. A timeout aborts and raises XumerTimeout with the data so far.
        """
        chunks, arrivals, total = [], [], 0
        try:
            while total < in_len:
                want = min(chunk, in_len - total)
                data = self.handle.bulk_in(EP_IN, want, self.left(pending))
                total += len(data)
                chunks.append(data)
                arrivals.append((self.clock.monotonic(), total))
                if progress is not None:
                    progress.update(len(data))
                if len(data) < want:
                    break
            data, status = self._in_status(pending, b"".join(chunks), total < in_len)
        except XumerTimeout as err:
            self._timed_out(pending, b"".join(chunks), err)
        return data, status, arrivals

    def _in_status(self, pending, data, short, after=None):
        """The IN data and status of a command; InDataLost when IN bytes it sent never came.

        A lost IN packet can move the status block into the data, where no
        later read would find it.
        """
        status = _trailing_status(pending, data) if short and after is None else None
        if status is not None:
            self._complete(pending)
            data = data[:-STATUS_BYTES]
        if status is None:
            status = self.receive_status(pending, after)
        if status.count > len(data):
            lost = status.count - len(data)
            self.notify("in data lost", {"op": f"0x{pending.op:02x}", "bytes": lost})
            raise InDataLost(
                f"op 0x{pending.op:02x}: {lost} IN bytes lost", partial=data, status=status
            )
        return data, status

    def receive_queued(self, pending, in_len, *, progress=None, prefix=b""):
        """Read up to in_len more bytes and validate the full stream including prefix."""
        sizes = [min(STREAM_TRANSFER, in_len - at) for at in range(0, in_len, STREAM_TRANSFER)]
        on_data = None if progress is None else progress.update
        data = b""
        try:
            if not sizes:
                return self._in_status(pending, prefix, len(prefix) % BANK_BYTES != 0)
            data, after = self.handle.bulk_in_queued(
                EP_IN,
                sizes,
                STATUS_BYTES,
                inflight=STREAM_INFLIGHT,
                timeout=self.left(pending),
                on_data=on_data,
            )
            return self._in_status(
                pending, prefix + data, (len(prefix) + len(data)) % BANK_BYTES != 0, after
            )
        except XumerTimeout as err:
            return self._timed_out(pending, prefix + data, err)

    def send_out(self, pending, data, *, chunk, progress=None):
        """OUT data, chunk bytes per write, then the status; a timeout aborts and raises.

        A command that ended before taking all the data is followed by resync().
        """
        try:
            for start in range(0, len(data), chunk):
                part = data[start : start + chunk]
                self.handle.bulk_out(EP_OUT, part, self.left(pending))
                if progress is not None:
                    progress.update(len(part))
            status = self.receive_status(pending)
        except XumerTimeout as err:
            return self._timed_out(pending, b"", err)
        if status.code != Status.ok and status.count < len(data):
            self.resync()
        return status

    def _timed_out(self, pending, data, err):
        self.notify("timeout", {"op": f"0x{pending.op:02x}", "error": "no status in time"})
        self.resync()
        raise XumerTimeout(f"op 0x{pending.op:02x}: no status in time", partial=data) from err

    def command(self, op, *, flags=0, params=b"", out=b"", in_len=0, timeout=None):
        """Run one bulk command; returns (IN data, status block)."""
        if op == Op.echo and min(len(out), in_len) > self._bank_capacity():
            raise ValueError("echo exceeds bank capacity, use echo() for lockstep transfers")
        pending = self.send(
            op, flags=flags, params=params, out_len=len(out), in_len=in_len, timeout=timeout
        )
        data = b""
        try:
            if out:
                self.handle.bulk_out(EP_OUT, bytes(out), self.left(pending))
            if in_len:
                try:
                    data = self.handle.bulk_in(EP_IN, in_len, self.left(pending))
                except XumerTimeout as err:
                    data = err.partial
                    raise
                data, status = self._in_status(pending, data, len(data) < in_len)
            else:
                status = self.receive_status(pending)
        except XumerTimeout as err:
            self._timed_out(pending, data, err)
        return data, status

    def need(self, cap, raw=False):
        """NotSupported unless the image has cap (and, for raw ops, the adapter was opened raw)."""
        if not self.caps & cap:
            raise NotSupported(f"the image lacks {cap.name}", identity=self.identity)
        if raw and not self.raw:
            raise NotSupported("raw line access needs Adapter.open(raw=True)")

    def notify(self, kind, values):
        """Pass an event (a timeout, a recovery) to on_event, when set."""
        if self.on_event is not None:
            self.on_event(kind, values)

    def checked(self, status, data=b""):
        """Raise the error a status code stands for; return the status when ok."""
        if status.code == Status.ok:
            return status
        what = f"op 0x{status.op:02x}: {status.name}"
        if status.code == Status.timeout:
            self.notify("timeout", {"op": f"0x{status.op:02x}", "lines": line_names(status.lines)})
            if status.op == Op.bus_reset:
                held = Lines(status.lines) & (Lines.CLK | Lines.DATA)
                what = f"{what}: {line_names(held)} held"
            raise XumerTimeout(what, partial=data, lines=Lines(status.lines))
        if status.code == Status.bus_busy:
            lines = status.lines
            text = UNPOWERED_TEXT if unpowered(lines) else f"lines {line_names(lines)}"
            raise BusBusy(f"{what}: {text}", lines=status.lines)
        if status.code in (Status.not_supported, Status.version):
            raise NotSupported(what, identity=self.identity)
        if status.code == Status.no_device:
            raise DeviceNotPresent(what)
        if status.code in TRANSFER_ERRORS:
            raise TransferError(what, partial=data, status=status)
        raise ProtocolError(what)

    def run(self, op, **kwargs):
        """command() whose status must be ok; returns (IN data, status)."""
        data, status = self.command(op, **kwargs)
        return data, self.checked(status, data)

    @property
    def iec(self):
        """Standard IEC ops (xumer.iec.Iec)."""
        if self._iec is None:
            from xumer.iec import Iec  # pylint: disable=import-outside-toplevel

            self._iec = Iec(self, self._writable)
        return self._iec

    def _writable(self, dev):
        self.dos.ensure_writable(dev)

    @property
    def dos(self):
        """DOS helpers (xumer.dos.Dos)."""
        if self._dos is None:
            from xumer.dos import Dos  # pylint: disable=import-outside-toplevel

            self._dos = Dos(self)
        return self._dos

    @contextlib.contextmanager
    def traced(self, budget=TRACE_BYTES):
        """Run the bus ops inside with the trace flag; yields a TraceLog of their traces."""
        self.need(Caps.trace_active)
        if self._trace is not None:
            raise ValueError("traced() does not nest")
        log = TraceLog(budget=budget - budget % TRACE["record_bytes"])
        self._trace = log
        try:
            yield log
        finally:
            self._trace = None

    def bus_command(self, op, *, params=b"", out=b"", in_len=0, flags=0, timeout=None):
        """A bus op, traced inside traced(); (IN data, status), raising on a bad status.

        Traced, IN carries records: data bytes come back from its DATA records.
        """
        log = self._trace
        if log is None:
            return self.run(op, flags=flags, params=params, out=out, in_len=in_len, timeout=timeout)
        try:
            raw, status = self.command(
                op,
                flags=flags | FLAG_TRACE,
                params=params,
                out=out,
                in_len=log.budget,
                timeout=timeout,
            )
        except XumerTimeout as err:
            size = len(err.partial)
            complete = size - size % TRACE["record_bytes"]
            log.incomplete = (Op(op), tracing.parse(err.partial[:complete], active=True))
            raise
        trace = tracing.parse(raw, status=status, active=True)
        log.ops.append(trace)
        data = trace.data_bytes(from_bus=True)[:in_len] if in_len else b""
        return data, self.checked(status, data)

    def echo(self, data, *, timeout=None):
        """Send data and read it back, OUT and IN in lockstep so any size fits the banks."""
        self.need(Caps.echo)
        data = bytes(data)
        capacity = self._bank_capacity()
        pending = self.send(Op.echo, out_len=len(data), in_len=len(data), timeout=timeout)
        got = bytearray()
        try:
            for start in range(0, len(data), capacity):
                chunk = data[start : start + capacity]
                self.handle.bulk_out(EP_OUT, chunk, self.left(pending))
                got += self.handle.bulk_in(EP_IN, len(chunk), self.left(pending))
            status = self.receive_status(pending)
        except XumerTimeout as err:
            self._timed_out(pending, bytes(got), err)
        self.checked(status, bytes(got))
        return bytes(got)

    def line_state(self):
        """The lines request: bus lines and adapter outputs."""
        self.need(Caps.raw, raw=True)
        raw = self.handle.control_in(
            VENDOR_IN, REQUESTS["lines"], 0, 0, LINES_REPLY_BYTES, self.timeout
        )
        if len(raw) != LINES_REPLY_BYTES:
            raise ProtocolError(f"lines reply of {len(raw)} bytes")
        return LineState(Lines(raw[0]), Lines(raw[1]))

    def lines(self):
        """The bus lines now (1 = asserted)."""
        return self.line_state().bus

    def set_lines(self, assert_=Lines(0), release=Lines(0), *, timeout=None):
        """lines_set: assert and release outputs; they stay until changed; returns outputs."""
        self.need(Caps.raw, raw=True)
        if Lines(assert_) & Lines(release):
            raise ValueError("a line cannot be both asserted and released")
        params = bytes([int(assert_) | int(release), int(assert_)])
        _, status = self.run(Op.lines_set, params=params, timeout=timeout)
        return Lines(status.detail)

    def wait_lines(self, mask, value, *, timeout):
        """lines_wait until (bus & mask) == value; returns the lines; XumerTimeout if not."""
        self.need(Caps.raw, raw=True)
        _, status = self.run(Op.lines_wait, params=bytes([int(mask), int(value)]), timeout=timeout)
        return Lines(status.lines)

    def released(self, lines, *, timeout):
        """Whether lines read released within timeout (lines_wait)."""
        try:
            self.wait_lines(lines, Lines(0), timeout=timeout)
        except XumerTimeout:
            return False
        return True

    def release_time(self, line, *, hold_us=100, timeout=None):
        """Assert one line for hold_us, release it; µs until it reads released."""
        self.need(Caps.release_time, raw=True)
        line = Lines(line)
        if line.bit_count() != 1:
            raise ValueError("release_time takes exactly one line")
        if not 0 <= hold_us <= U16_MAX:
            raise ValueError(f"hold_us 0..{U16_MAX}")
        params = struct.pack("<BH", int(line).bit_length() - 1, hold_us)
        _, status = self.run(Op.release_time, params=params, timeout=timeout)
        return status.detail / CLOCKS_PER_US

    def _release_reset(self, hold_ms):
        """bus_reset with no settle: RESET for hold_ms, then released; the lines."""
        params = struct.pack("<HH", hold_ms, 0)
        _, status = self.run(Op.bus_reset, params=params, timeout=hold_ms / 1000 + RESET_MARGIN_S)
        return Lines(status.lines)

    def _until_released(self, mask, seconds):
        """lines_wait for mask released within seconds; (seconds waited or None, lines)."""
        seconds = max(seconds, TIMEOUT_MIN_MS / 1000)
        try:
            _, status = self.run(Op.lines_wait, params=bytes([int(mask), 0]), timeout=seconds)
        except XumerTimeout as err:
            if err.lines is None:
                raise
            return None, Lines(err.lines)
        return status.detail / 1e6, Lines(status.lines)

    def reset_bus(self, *, hold_ms=IEC["reset_hold_ms"], settle=30.0):
        """Reset by state (docs/spec/iec.md#reset-by-state); settle None: release RESET only.

        Each attempt waits RESET_BOOT_CLK_MS for CLK released (boot started), at
        most RESET_ATTEMPTS times; then CLK and DATA within settle of the release.
        Times come from the adapter's own waits, so a replay asks the same bounds.
        """
        self.need(Caps.bus_reset)
        if not 0 < hold_ms <= U16_MAX or (settle is not None and settle <= 0):
            raise ValueError(f"hold_ms 1..{U16_MAX}, settle above 0")
        if settle is None:
            return ResetResult(None, self._release_reset(hold_ms))
        self.need(Caps.raw)
        failed = []
        for attempt in range(1, self.reset_attempts + 1):
            lines = self._release_reset(hold_ms)
            if unpowered(lines):
                return ResetResult(0.0, lines, attempt, 0.0, tuple(failed))
            clk_s, lines = self._until_released(Lines.CLK, RESET_BOOT_CLK_MS / 1000)
            if clk_s is not None:
                break
            failed.append((attempt, lines))
        else:
            attempts = f"{len(failed)} attempts" if len(failed) > 1 else "1 attempt"
            held = line_names(lines & (Lines.CLK | Lines.DATA))
            raise ResetFailed(
                f"bus reset: boot did not start in {attempts}, {held} held",
                lines=lines,
                failed=tuple(failed),
            )
        done, lines = self._until_released(Lines.CLK | Lines.DATA, settle - clk_s)
        if done is None:
            held = line_names(lines & (Lines.CLK | Lines.DATA))
            raise ResetFailed(
                f"bus reset: boot not done within {settle:g} s, {held} held",
                lines=lines,
                failed=tuple(failed),
            )
        return ResetResult(clk_s + done, lines, attempt, clk_s, tuple(failed))

    def sniff(self, duration, *, max_bytes=1 << 22, progress=None):
        """Record the bus for duration seconds, asserting nothing (docs/spec/trace.md#sniff)."""
        self.need(Caps.trace_sniff)
        ms = int(round(duration * 1000))
        if not 1 <= ms <= TRACE["sniff_duration_max_ms"]:
            raise ValueError(f"sniff duration 1..{TRACE['sniff_duration_max_ms']} ms")
        in_len = max_bytes - max_bytes % TRACE["record_bytes"]
        pending = self.send(
            Op.sniff,
            params=struct.pack("<I", ms),
            in_len=in_len,
            timeout=duration + SNIFF_MARGIN_S,
        )
        data, status, arrivals = self.receive_in(
            pending, in_len, chunk=SNIFF_READ, progress=progress
        )
        records = [(at, total // TRACE["record_bytes"]) for at, total in arrivals]
        return tracing.parse(data, records, self.checked(status, data))

    def xb(self):
        """The XB transport at 1 MHz (xumer.fast.XB); NotSupported without the xb capability."""
        from xumer.fast import XB  # pylint: disable=import-outside-toplevel

        return XB(self)

    def srq_stream(self, max_bytes, *, timeout, progress=None):
        """Capture stream of up to max_bytes drive bytes (transports.md#srq-capture-stream).

        Ends other than done raise TransferError with the StreamResult as .partial.
        """
        self.need(Caps.stream)
        in_len = streaming.in_len_for(max_bytes)
        pending = self.send(Op.srq_stream, flags=FLAG_CLK2, in_len=in_len, timeout=timeout)
        data, status = self.receive_queued(pending, in_len, progress=progress)
        if status.code not in (Status.ok, Status.stream_end):
            self.checked(status, data)
        result = streaming.parse(data)
        if result.status != "done" or status.code != Status.ok:
            raise TransferError(
                f"op 0x{status.op:02x}: stream ended: {result.status}",
                partial=result,
                status=status,
            )
        return result

    def srq(self, clock=1):
        """The SRQ transport at the drive's clock in MHz (xumer.fast.Srq)."""
        from xumer.fast import Srq  # pylint: disable=import-outside-toplevel

        return Srq(self, clock)
