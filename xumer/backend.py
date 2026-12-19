"""USB access: the backend interface and its libusb implementation."""

import abc
import dataclasses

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

    def __init__(self, usb1, info, handle, context=None):
        self._usb1 = usb1
        self.info = info
        self._handle = handle
        self._context = context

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

    def bulk_in(self, endpoint, length, timeout):
        return bytes(self._call(self._handle.bulkRead, endpoint, length, _ms(timeout)))

    def bulk_out(self, endpoint, data, timeout):
        return self._call(self._handle.bulkWrite, endpoint, bytes(data), _ms(timeout))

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

    def __init__(self, usb1=None):
        if usb1 is None:
            import usb1  # pylint: disable=import-outside-toplevel,redefined-outer-name
        self._usb1 = usb1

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
                    return LibusbHandle(self._usb1, info, handle, context)
        except BaseException:
            context.close()
            raise
        context.close()
        raise Disconnected(f"{info.ident} at {info.bus}:{info.address} is gone")
