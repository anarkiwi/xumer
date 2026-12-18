"""Discovery, identification and the management requests of an adapter."""

import itertools
import struct
import time
import warnings

from xumer.backend import LibusbBackend
from xumer.constants import (
    ABORT_REPLY_BYTES,
    COMMAND_MAGIC,
    COMMAND_TIMEOUT_S,
    CONTROL_TIMEOUT_S,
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
    VENDOR_IN,
    VENDOR_OUT,
    VID,
)
from xumer.errors import (
    AdapterNotFound,
    InBootloader,
    NotSupported,
    ProtocolError,
    XumerError,
    XumerTimeout,
)
from xumer.identity import parse_abort, parse_identify, parse_status
from xumer.session import RecordingBackend, ReplayBackend
from xumer.spec import SPEC_DIGEST

COMMAND = struct.Struct("<HBBHBBIII")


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


class Adapter:
    """An open xumer adapter."""

    def __init__(self, handle, identity, *, on_close=None, timeout=CONTROL_TIMEOUT_S):
        self.handle = handle
        self.identity = identity
        self.caps = identity.caps
        self.timeout = timeout
        self._on_close = on_close
        self._tags = itertools.count(1)
        self._open = True

    @classmethod
    def open(
        cls, serial=None, *, backend=None, record=None, replay=None, timeout=CONTROL_TIMEOUT_S
    ):
        """Find, claim and identify one adapter (docs/spec/usb.md#identifying-the-device)."""
        backend, close = make_backend(backend, record, replay)
        try:
            return cls._open_on(backend, serial, timeout, close)
        except BaseException:
            close()
            raise

    @classmethod
    def _open_on(cls, backend, serial, timeout, close):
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
            handle.claim(0)
            identity = identify_handle(handle, timeout, found_serial)
        except BaseException:
            handle.close()
            raise
        if identity.protocol[0] != PROTOCOL[0]:
            handle.close()
            raise NotSupported(
                f"device protocol {identity.protocol[0]}.{identity.protocol[1]}, "
                f"library {PROTOCOL[0]}.{PROTOCOL[1]}",
                identity=identity,
            )
        adapter = cls(handle, identity, on_close=close, timeout=timeout)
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
        """Release the interface and close the device."""
        if not self._open:
            return
        self._open = False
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
        return result

    def _management_out(self, name, magic):
        self.handle.control_out(VENDOR_OUT, REQUESTS[name], REQUESTS[magic], 0, b"", self.timeout)

    def reboot(self):
        """Watchdog reboot; the device re-enumerates."""
        self._management_out("reboot", "reboot_magic")

    def enter_dfu(self):
        """Enter the DFU bootloader."""
        self._management_out("enter_dfu", "dfu_magic")

    def command(self, op, *, flags=0, params=b"", out=b"", in_len=0, timeout=None):
        """Run one bulk command; returns (IN data, status block)."""
        if len(params) > PARAMS_MAX:
            raise ValueError(f"at most {PARAMS_MAX} parameter bytes")
        timeout = COMMAND_TIMEOUT_S if timeout is None else timeout
        timeout_ms = min(TIMEOUT_MAX_MS, max(1, int(round(timeout * 1000))))
        tag = next(self._tags) & 0xFFFF
        header = COMMAND.pack(
            COMMAND_MAGIC, op, flags, tag, len(params), 0, len(out), in_len, timeout_ms
        )
        deadline = timeout + self.timeout
        data = b""
        try:
            self.handle.bulk_out(EP_OUT, header + bytes(params), self.timeout)
            if out:
                self.handle.bulk_out(EP_OUT, bytes(out), deadline)
            if in_len:
                data = self.handle.bulk_in(EP_IN, in_len, deadline)
            status = parse_status(self.handle.bulk_in(EP_IN, STATUS_BYTES, deadline))
        except XumerTimeout as err:
            self.abort()
            raise XumerTimeout(f"op 0x{op:02x}: no status in time", partial=data) from err
        if status.tag != tag or status.op != op:
            raise ProtocolError(
                f"status for op 0x{status.op:02x} tag {status.tag}, sent 0x{op:02x} tag {tag}"
            )
        return data, status
