"""The libusb backend against a stand-in for python-libusb1."""

import types

import pytest

from tests.helpers import USB1, USBError, Wire
from xumer import errors
from xumer.backend import RETURN_WAIT_S, DeviceInfo, LibusbBackend, LibusbHandle


def make_usb1(raise_on=None):
    names = ["Timeout", "Pipe", "NoDevice", "Busy", "Access", "Other"]
    module = types.SimpleNamespace(**vars(USB1))
    wire = Wire(default=(USB1.TRANSFER_COMPLETED, b"\x01\x02"))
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
                if name == "getTransfer":
                    return wire.getTransfer()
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

        closed = 0

        def open(self):
            return self

        def getDeviceIterator(self, skip_on_error):  # pylint: disable=invalid-name
            assert skip_on_error
            return iter([FakeDevice()])

        def close(self):
            Context.closed += 1

        def handleEventsTimeout(self, tv):  # pylint: disable=invalid-name
            wire.handleEventsTimeout(tv)

    module.USBContext = Context
    module.wire = wire
    return module, calls, Context


def test_transfers():
    usb1, calls, context = make_usb1()
    backend = LibusbBackend(usb1, clock=usb1.wire.clock)
    info = backend.devices()[0]
    assert info == DeviceInfo(0x1209, 1, 3, 7)
    handle = backend.open(info)
    assert handle.product() == "xumer ZoomFloppy"
    assert handle.serial() == "S"
    handle.claim(0)
    assert handle.control_in(0xC0, 0xA0, 1, 0, 64, 0.5) == b"\x01\x02"
    handle.control_out(0x40, 0xAF, 0x4446, 0, b"", 0.0001)
    assert handle.bulk_in(0x83, 16, 1.0) == b"\x01\x02"
    assert handle.bulk_out(0x04, b"abc", 1.0) == 3
    handle.clear_halt(0x83, 0.5)
    handle.release(0)
    handle.close()
    assert ("controlRead", (0xC0, 0xA0, 1, 0, 64, 500)) in calls
    assert ("controlWrite", (0x40, 0xAF, 0x4446, 0, b"", 1)) in calls
    assert ("clearHalt", (0x83,)) in calls
    assert [name for name, _ in calls].count("getTransfer") == 2
    assert context.closed == 2
    backend.close()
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


@pytest.mark.parametrize("stuck", [False, True])
def test_transfer_libusb_never_ends(stuck):
    wire = Wire(hang=True, stuck=stuck)
    handle = LibusbHandle(USB1, DeviceInfo(1, 2, 3, 4), wire, wire, wire.clock)
    with pytest.raises(errors.XumerTimeout):
        handle.bulk_in(0x83, 16, 2.0)
    assert wire.cancelled == 1
    assert wire.now == pytest.approx(2.0 + (RETURN_WAIT_S if stuck else 0.1), abs=0.06)
    assert len(handle.lost) == int(stuck)
    with pytest.raises(errors.XumerTimeout):
        handle.bulk_out(0x04, b"abc", 0.5)


def test_queued_cancel_is_bounded():
    wire = Wire(stuck=True)
    handle = LibusbHandle(USB1, DeviceInfo(1, 2, 3, 4), wire, wire, wire.clock)
    with pytest.raises(errors.XumerTimeout):
        handle.bulk_in_queued(0x82, [8, 8, 8], 16, inflight=3, timeout=1.0)
    assert wire.now <= 1.0 + 2 * RETURN_WAIT_S + 0.2 and len(handle.lost) == 3
