"""The libusb backend against a stand-in for python-libusb1."""

import types

import pytest

from xumer import errors
from xumer.backend import DeviceInfo, LibusbBackend


class USBError(Exception):
    """Stand-in libusb errors."""


def make_usb1(raise_on=None):
    names = ["Timeout", "Pipe", "NoDevice", "Busy", "Access", "Other"]
    module = types.SimpleNamespace(USBError=USBError)
    for name in names:
        setattr(module, f"USBError{name}", type(f"USBError{name}", (USBError,), {}))
    calls = []

    class FakeLibHandle:
        """Answers every call and records it."""

        def __getattr__(self, name):
            def method(*args):
                calls.append((name, args))
                if raise_on is not None:
                    raise getattr(module, f"USBError{raise_on}")()
                return {"getProduct": "xumer ZoomFloppy", "getSerialNumber": "S"}.get(
                    name, b"\x01\x02" if "Read" in name else 2
                )

            return method

    class FakeDevice:
        """One device on the bus."""

        def getVendorID(self):  # pylint: disable=invalid-name
            return 0x1209

        def getProductID(self):  # pylint: disable=invalid-name
            return 1

        def getBusNumber(self):  # pylint: disable=invalid-name
            return 3

        def getDeviceAddress(self):  # pylint: disable=invalid-name
            return 7

        def open(self):
            return FakeLibHandle()

    class Context:
        """The libusb context."""

        closed = False

        def open(self):
            return self

        def getDeviceIterator(self, skip_on_error):  # pylint: disable=invalid-name
            assert skip_on_error
            return iter([FakeDevice()])

        def close(self):
            Context.closed = True

    module.USBContext = Context
    return module, calls, Context


def test_transfers():
    usb1, calls, context = make_usb1()
    backend = LibusbBackend(usb1)
    info = backend.devices()[0]
    assert info == DeviceInfo(0x1209, 1, 3, 7)
    handle = backend.open(info)
    assert handle.product() == "xumer ZoomFloppy"
    assert handle.serial() == "S"
    handle.claim(0)
    assert handle.control_in(0xC0, 0xA0, 1, 0, 64, 0.5) == b"\x01\x02"
    handle.control_out(0x40, 0xAF, 0x4446, 0, b"", 0.0001)
    assert handle.bulk_in(0x83, 16, 1.0) == b"\x01\x02"
    handle.bulk_out(0x04, b"abc", 1.0)
    handle.clear_halt(0x83, 0.5)
    handle.release(0)
    handle.close()
    assert ("controlRead", (0xC0, 0xA0, 1, 0, 64, 500)) in calls
    assert ("controlWrite", (0x40, 0xAF, 0x4446, 0, b"", 1)) in calls
    assert ("controlWrite", (0x02, 0x01, 0, 0x83, b"", 500)) in calls
    assert ("bulkWrite", (0x04, b"abc", 1000)) in calls
    backend.close()
    assert context.closed
    with pytest.raises(errors.Disconnected):
        backend.open(DeviceInfo(1, 2, 3, 4))


@pytest.mark.parametrize(
    "name,error",
    [
        ("Timeout", errors.XumerTimeout),
        ("Pipe", errors.Stalled),
        ("NoDevice", errors.Disconnected),
        ("Busy", errors.Busy),
        ("Access", errors.AccessDenied),
        ("Other", errors.XumerError),
    ],
)
def test_error_mapping(name, error):
    usb1, _, _ = make_usb1(raise_on=name)
    backend = LibusbBackend(usb1)
    handle = backend.open(backend.devices()[0])
    with pytest.raises(error):
        handle.bulk_in(0x83, 16, 1.0)
