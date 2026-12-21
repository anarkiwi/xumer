"""USB access: the backend interface and its libusb implementation."""

import abc
import collections
import dataclasses
import time

from xumer.constants import BANK_BYTES
from xumer.errors import (
    AccessDenied,
    Busy,
    Disconnected,
    Stalled,
    XumerError,
    XumerTimeout,
)

CLEAR_FEATURE = 0x01
ENDPOINT_HALT = 0
RECIPIENT_ENDPOINT = 0x02
CLEAR_HALT = (RECIPIENT_ENDPOINT, CLEAR_FEATURE, ENDPOINT_HALT)


@dataclasses.dataclass(frozen=True)
class DeviceInfo:
    """A device on the bus, known without sending it any request."""

    vid: int
    pid: int
    bus: int
    address: int

    @property
    def ident(self):
        """vid:pid as lsusb prints it."""
        return f"{self.vid:04x}:{self.pid:04x}"


class Handle(abc.ABC):
    """An open device. Timeouts are in seconds."""

    info: DeviceInfo

    @abc.abstractmethod
    def product(self):
        """The product string, or None."""

    @abc.abstractmethod
    def serial(self):
        """The serial number string, or None."""

    @abc.abstractmethod
    def claim(self, interface=0):
        """Claim an interface."""

    @abc.abstractmethod
    def release(self, interface=0):
        """Release an interface."""

    @abc.abstractmethod
    def control_in(self, request_type, request, value, index, length, timeout):
        """A control transfer with an IN data stage; returns the bytes read."""

    @abc.abstractmethod
    def control_out(self, request_type, request, value, index, data, timeout):
        """A control transfer with an optional OUT data stage."""

    @abc.abstractmethod
    def bulk_in(self, endpoint, length, timeout):
        """Read up to length bytes; a short packet ends the read."""

    def bulk_in_queued(self, endpoint, sizes, after_size, *, inflight, timeout, on_data=None):
        """IN transfers of the given sizes, then one of after_size, inflight of them queued.

        The first short transfer ends the data; the transfer after it is the
        next read's. Returns (data, the next read's bytes or None when unread).
        """
        del after_size, inflight
        parts = []
        for size in sizes:
            part = self.bulk_in(endpoint, size, timeout)
            parts.append(part)
            if on_data is not None:
                on_data(len(part))
            if len(part) < size:
                break
        return b"".join(parts), None

    @abc.abstractmethod
    def bulk_out(self, endpoint, data, timeout):
        """Write data."""

    @abc.abstractmethod
    def close(self):
        """Close the handle."""

    @abc.abstractmethod
    def clear_halt(self, endpoint, timeout):
        """CLEAR_FEATURE(ENDPOINT_HALT) through the host stack, which resets its own toggle.

        A raw control transfer with the same fields resets only the device's
        toggle, so the next packet with the old host toggle is lost.
        """


class Backend(abc.ABC):
    """A source of USB devices."""

    @abc.abstractmethod
    def devices(self):
        """DeviceInfo of every device present now."""

    @abc.abstractmethod
    def open(self, info):
        """Open a device; Disconnected if it is gone."""

    def close(self):
        """Release backend resources."""


EVENT_WAIT_S = 0.05
CANCEL_AFTER_S = 0.1
RETURN_WAIT_S = 1.0


def _ms(timeout):
    return max(1, int(round(timeout * 1000)))


def call(usb1, ident, func, *args):
    """Run a python-libusb1 call, raising xumer errors for libusb ones."""
    try:
        return func(*args)
    except usb1.USBErrorTimeout as err:
        raise XumerTimeout(f"{ident}: timeout") from err
    except usb1.USBErrorPipe as err:
        raise Stalled(f"{ident}: request stalled") from err
    except usb1.USBErrorNoDevice as err:
        raise Disconnected(f"{ident}: device left the bus") from err
    except usb1.USBErrorBusy as err:
        raise Busy(f"{ident}: interface claimed elsewhere") from err
    except usb1.USBErrorAccess as err:
        raise AccessDenied(f"{ident}: no permission (see `xumer udev`)") from err
    except usb1.USBError as err:
        raise XumerError(f"{ident}: {err}") from err


class LibusbHandle(Handle):
    """A device opened through python-libusb1."""

    def __init__(
        self, usb1, info, handle, context=None, clock=time.monotonic
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self._usb1 = usb1
        self.info = info
        self._handle = handle
        self._context = context
        self._clock = clock
        self.lost = []

    def _call(self, func, *args):
        return call(self._usb1, self.info.ident, func, *args)

    def product(self):
        return self._call(self._handle.getProduct)

    def serial(self):
        return self._call(self._handle.getSerialNumber)

    def claim(self, interface=0):
        self._call(self._handle.claimInterface, interface)

    def release(self, interface=0):
        self._call(self._handle.releaseInterface, interface)

    def control_in(self, request_type, request, value, index, length, timeout):
        handle = self._handle
        args = (request_type, request, value, index, length, _ms(timeout))
        return bytes(self._call(handle.controlRead, *args))

    def control_out(self, request_type, request, value, index, data, timeout):
        handle = self._handle
        args = (request_type, request, value, index, bytes(data), _ms(timeout))
        return self._call(handle.controlWrite, *args)

    def _submit(self, endpoint, size_or_data, timeout):
        """A submitted bulk transfer and the time by which libusb must have ended it."""
        transfer = self._call(self._handle.getTransfer)
        transfer.setBulk(endpoint, size_or_data, timeout=_ms(timeout))
        self._call(transfer.submit)
        return transfer, self._clock() + timeout

    def bulk_in(self, endpoint, length, timeout):
        return self._completed(*self._submit(endpoint, length, timeout), keep_partial=True)

    def bulk_out(self, endpoint, data, timeout):
        return len(self._completed(*self._submit(endpoint, bytes(data), timeout)))

    def bulk_in_queued(self, endpoint, sizes, after_size, *, inflight, timeout, on_data=None):
        plan = iter([(size, False) for size in sizes] + [(after_size, True)])
        queue = collections.deque()

        def submit():
            entry = next(plan, None)
            if entry is not None:
                transfer, due = self._submit(endpoint, entry[0], timeout)
                queue.append((transfer, due, *entry))

        for _ in range(inflight):
            submit()
        parts, ended = [], False
        try:
            while queue:
                transfer, due, size, is_after = queue.popleft()
                part = self._completed(transfer, due)
                if ended or is_after:
                    return b"".join(parts), part
                parts.append(part)
                if on_data is not None:
                    on_data(len(part))
                ended = len(part) < size
                # A short packet within a stream bank can already contain the status.
                if ended and size % BANK_BYTES == 0 and len(part) % BANK_BYTES:
                    return b"".join(parts), None
                if not ended:
                    submit()
            return b"".join(parts), None
        finally:
            self._cancel(queue)

    def _events(self, until):
        left = until - self._clock()
        self._call(self._context.handleEventsTimeout, min(EVENT_WAIT_S, max(left, 1e-3)))

    def _back(self, transfer, until):
        """Wait until libusb gives the transfer back, at most until then; whether it did."""
        while transfer.isSubmitted():
            if self._clock() >= until:
                return False
            self._events(until)
        return True

    def _try_cancel(self, transfer):
        try:
            transfer.cancel()
        except self._usb1.USBError:
            pass

    def _completed(self, transfer, due, *, keep_partial=False):
        """The bytes of a submitted transfer once it completes; raises for a failed one.

        libusb ends the transfer at due. Should it not, the transfer is
        cancelled, and XumerTimeout is raised once RETURN_WAIT_S more pass.
        """
        ident = self.info.ident
        if not self._back(transfer, due + CANCEL_AFTER_S):
            self._try_cancel(transfer)
            if not self._back(transfer, due + RETURN_WAIT_S):
                self.lost.append(transfer)
                raise XumerTimeout(f"{ident}: transfer not ended by libusb")
        usb1, status = self._usb1, transfer.getStatus()
        if status == usb1.TRANSFER_COMPLETED:
            return bytes(transfer.getBuffer()[: transfer.getActualLength()])
        if status in (usb1.TRANSFER_TIMED_OUT, usb1.TRANSFER_CANCELLED):
            partial = (
                bytes(transfer.getBuffer()[: transfer.getActualLength()]) if keep_partial else b""
            )
            raise XumerTimeout(f"{ident}: timeout", partial=partial)
        if status == usb1.TRANSFER_NO_DEVICE:
            raise Disconnected(f"{ident}: device left the bus")
        if status == usb1.TRANSFER_STALL:
            raise Stalled(f"{ident}: request stalled")
        raise XumerError(f"{ident}: transfer status {status}")

    def _cancel(self, queue):
        """Cancel queued transfers and wait, at most RETURN_WAIT_S, until libusb gives them back."""
        for entry in queue:
            self._try_cancel(entry[0])
        until = self._clock() + RETURN_WAIT_S
        for entry in queue:
            if not self._back(entry[0], until):
                self.lost.append(entry[0])

    def clear_halt(self, endpoint, timeout):
        del timeout
        self._call(self._handle.clearHalt, endpoint)
        return 0

    def close(self):
        try:
            self._handle.close()
        finally:
            if self._context is not None:
                self._context.close()
                self._context = None


class LibusbBackend(Backend):
    """Devices seen through libusb.

    Every scan and every open uses a new libusb context, so each one reads
    the device list afresh; no udev or hotplug events are needed for a device
    that appeared after the backend was made (for example in a container).
    """

    def __init__(self, usb1=None, clock=time.monotonic):
        if usb1 is None:
            import usb1  # pylint: disable=import-outside-toplevel,redefined-outer-name
        self._usb1 = usb1
        self._clock = clock

    def _context(self):
        context = self._usb1.USBContext()
        context.open()
        return context

    @staticmethod
    def _iterate(context):
        for device in context.getDeviceIterator(skip_on_error=True):
            info = DeviceInfo(
                device.getVendorID(),
                device.getProductID(),
                device.getBusNumber(),
                device.getDeviceAddress(),
            )
            yield info, device

    def devices(self):
        context = self._context()
        try:
            return [info for info, _ in self._iterate(context)]
        finally:
            context.close()

    def open(self, info):
        context = self._context()
        try:
            for found, device in self._iterate(context):
                if found == info:
                    handle = call(self._usb1, info.ident, device.open)
                    return LibusbHandle(self._usb1, info, handle, context, self._clock)
        except BaseException:
            context.close()
            raise
        context.close()
        raise Disconnected(f"{info.ident} at {info.bus}:{info.address} is gone")
