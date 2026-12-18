"""Devices that appear after the backend was made are found by later scans.

The stand-in libusb snapshots the bus when a context is created and never
updates it, as libusb does without udev or hotplug events in a container.
"""

import types

import pytest

from xumer.backend import LibusbBackend
from xumer.errors import XumerTimeout
from xumer.fake import FakeClock
from xumer.flash import Flasher, is_bootloader


class USBError(Exception):
    """Stand-in libusb error."""


class Device:
    """One device as a context lists it."""

    def __init__(self, vid, pid, address):
        self.ids = (vid, pid, 1, address)

    def getVendorID(self):  # pylint: disable=invalid-name
        return self.ids[0]

    def getProductID(self):  # pylint: disable=invalid-name
        return self.ids[1]

    def getBusNumber(self):  # pylint: disable=invalid-name
        return self.ids[2]

    def getDeviceAddress(self):  # pylint: disable=invalid-name
        return self.ids[3]

    def open(self):
        return types.SimpleNamespace(close=lambda: None)


def stale_usb1(clock, appears_at):
    """A usb1 whose contexts see only the devices present when they were created."""
    contexts = []

    def present():
        if clock.monotonic() >= appears_at:
            return [Device(0x03EB, 0x2FF0, 5)]
        return []

    class Context:
        """A libusb context with a device list fixed at creation."""

        def __init__(self):
            self.snapshot = present()
            self.closed = False
            contexts.append(self)

        def open(self):
            return self

        def getDeviceIterator(self, skip_on_error):  # pylint: disable=invalid-name
            assert skip_on_error and not self.closed
            return iter(self.snapshot)

        def close(self):
            self.closed = True

    module = types.SimpleNamespace(USBContext=Context, USBError=USBError)
    for name in ("Timeout", "Pipe", "NoDevice", "Busy", "Access"):
        setattr(module, f"USBError{name}", type(name, (USBError,), {}))
    return module, contexts


def test_wait_sees_a_device_that_appears_later():
    clock = FakeClock()
    usb1, contexts = stale_usb1(clock, clock.monotonic() + 0.5)
    backend = LibusbBackend(usb1)
    assert backend.devices() == []
    flasher = Flasher(backend, clock=clock, progress=False)
    info = flasher.wait_for(is_bootloader, 30.0, "bootloader")
    assert info.ident == "03eb:2ff0"
    assert clock.monotonic() - 1000.0 == pytest.approx(0.5, abs=0.11)
    handle = backend.open(info)
    assert not contexts[-1].closed
    handle.close()
    assert all(context.closed for context in contexts)


def test_wait_still_times_out():
    clock = FakeClock()
    usb1, contexts = stale_usb1(clock, clock.monotonic() + 100.0)
    flasher = Flasher(LibusbBackend(usb1), clock=clock, progress=False)
    with pytest.raises(XumerTimeout):
        flasher.wait_for(is_bootloader, 1.0, "bootloader")
    assert len(contexts) > 5 and all(context.closed for context in contexts)
