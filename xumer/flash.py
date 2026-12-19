"""`xumer flash`: enter DFU, erase, write, verify, start and re-identify."""

import dataclasses
import sys

import numpy as np
import tqdm

from xumer import hexfile
from xumer.adapter import (
    Adapter,
    SystemClock,
    candidates,
    claim,
    is_app,
    is_bootloader,
)
from xumer.constants import (
    APP_MAX_BYTES,
    BOOTLOADER,
    COMMAND_TIMEOUT_S,
    CONTROL_TIMEOUT_S,
    UPSTREAM_PID,
    UPSTREAM_VID,
)
from xumer.dfu import BLOCK_BYTES, Dfu
from xumer.errors import AdapterNotFound, XumerError, XumerTimeout

POLL_S = 0.1
DFU_WAIT_S = BOOTLOADER["dfu_wait_ms"] / 1000
APP_WAIT_S = BOOTLOADER["app_wait_ms"] / 1000


class FlashError(XumerError):
    """A flash step failed; the adapter is left in the bootloader where possible."""


@dataclasses.dataclass
class Step:
    """One reported step."""

    name: str
    ok: bool
    detail: str
    seconds: float = 0.0


def is_upstream(info):
    """Whether a device has the upstream firmware's ID."""
    return (info.vid, info.pid) == (UPSTREAM_VID, UPSTREAM_PID)


class Flasher:
    """Runs the flash flow on one adapter."""

    def __init__(
        self,
        backend,
        *,
        clock=None,
        serial=None,
        timeout=CONTROL_TIMEOUT_S,
        report=None,
        progress=True,
    ):
        self.backend = backend
        self.clock = clock or SystemClock()
        self.serial = serial
        self.timeout = timeout
        self.steps = []
        self._report = report
        self.progress = progress

    def step(self, name, ok, detail, start):
        """Record and report a step."""
        result = Step(name, ok, detail, round(self.clock.monotonic() - start, 3))
        self.steps.append(result)
        if self._report is not None:
            self._report(result)
        return result

    def wait_for(self, predicate, seconds, what):
        """The first device matching predicate within seconds."""
        limit = self.clock.monotonic() + seconds
        while True:
            found = [info for info in self.backend.devices() if predicate(info)]
            if len(found) > 1:
                raise FlashError(f"{len(found)} devices are {what}; attach only one")
            if found:
                return found[0]
            if self.clock.monotonic() >= limit:
                raise XumerTimeout(f"no {what} within {seconds:g} s")
            self.clock.sleep(POLL_S)

    def state(self):
        """'app', 'bootloader', 'upstream' or None, from the devices present."""
        devices = self.backend.devices()
        if any(is_app(info) for info in devices):
            return "app"
        if any(is_bootloader(info) for info in devices):
            return "bootloader"
        if any(is_upstream(info) for info in devices):
            return "upstream"
        return None

    def identify_app(self):
        """Open, identify and close the running application."""
        with Adapter.open(
            self.serial, backend=self.backend, timeout=self.timeout, clock=self.clock
        ) as adapter:
            return adapter.identity

    def enter(self, dry_run=False):
        """Step 2-3: put the adapter into the bootloader. Returns the old identity or None."""
        start = self.clock.monotonic()
        state = self.state()
        if state == "bootloader":
            self.step("enter", True, "bootloader already present", start)
            return None
        if state == "upstream":
            raise AdapterNotFound(
                "the adapter runs other firmware (16d0:0504): enter its bootloader with its tools"
            )
        if state is None:
            raise AdapterNotFound("no xumer adapter or bootloader found")
        with Adapter.open(
            self.serial, backend=self.backend, timeout=self.timeout, clock=self.clock
        ) as adapter:
            identity = adapter.identity
            if not dry_run:
                adapter.enter_dfu()
        detail = f"was build {identity.build_id} ({identity.image_kind_name})"
        if dry_run:
            self.step("identify", True, detail, start)
            return identity
        self.wait_for(is_bootloader, DFU_WAIT_S, "bootloader (03eb:2ff0)")
        self.step("enter", True, detail, start)
        return identity

    def _bar(self, total, desc):
        return tqdm.tqdm(
            total=total,
            desc=desc,
            unit="B",
            unit_scale=True,
            file=sys.stderr,
            disable=not self.progress,
            mininterval=0.5,
        )

    def _open_dfu(self):
        info = self.wait_for(is_bootloader, DFU_WAIT_S, "bootloader (03eb:2ff0)")
        found_at = self.clock.monotonic()
        handle = self.backend.open(info)
        try:
            claim(handle, self.clock, found_at)
        except BaseException:
            handle.close()
            raise
        return handle, Dfu(handle, self.clock, max(self.timeout, COMMAND_TIMEOUT_S))

    def program(self, image):
        """Step 4: erase, blank check, write and read back."""
        handle, dfu = self._open_dfu()
        try:
            start = self.clock.monotonic()
            dfu.erase()
            self.step("erase", True, "chip erased", start)
            start = self.clock.monotonic()
            if not dfu.blank_check(0, APP_MAX_BYTES - 1):
                raise FlashError("blank check failed after erase")
            self.step("blank check", True, f"0x0000-0x{APP_MAX_BYTES - 1:04x} erased", start)
            end = min(APP_MAX_BYTES, -(-image.end // BLOCK_BYTES) * BLOCK_BYTES)
            starts = range(0, end, BLOCK_BYTES)
            start = self.clock.monotonic()
            with self._bar(end, "write") as meter:
                for address in starts:
                    dfu.program(address, image.data[address : address + BLOCK_BYTES])
                    meter.update(min(BLOCK_BYTES, end - address))
            self.step("write", True, f"{end} bytes", start)
            start = self.clock.monotonic()
            readback = np.empty(end, dtype=np.uint8)
            with self._bar(end, "verify") as meter:
                for address in starts:
                    length = min(BLOCK_BYTES, end - address)
                    readback[address : address + length] = dfu.read(address, length)
                    meter.update(length)
            wrong = np.flatnonzero(readback != image.data[:end])
            if wrong.size:
                raise FlashError(
                    f"read back differs at {wrong.size} bytes, first at 0x{int(wrong[0]):04x}"
                )
            self.step("verify", True, f"{end} bytes match", start)
        finally:
            handle.close()
        return end

    def start_app(self):
        """Steps 5-6: start the application, wait for it and identify it."""
        start = self.clock.monotonic()
        handle, dfu = self._open_dfu()
        try:
            dfu.start_application()
        finally:
            handle.close()
        self.wait_for(self.is_xumer_app, APP_WAIT_S, "xumer application (1209:0001)")
        identity = self.identify_app()
        self.step(
            "start",
            True,
            f"build {identity.build_id} ({identity.image_kind_name}) running",
            start,
        )
        return identity

    def is_xumer_app(self, info):
        """Whether info is an xumer application with the right product string and serial."""
        if not is_app(info):
            return False
        found = candidates(_Only(self.backend, info), self.serial)
        for _, handle, _ in found:
            handle.close()
        return bool(found)

    def flash(self, path, dry_run=False):
        """The whole flow for a hex file; returns the new identity (None for a dry run)."""
        start = self.clock.monotonic()
        image = hexfile.load(path)
        target = image.identity()
        self.step(
            "check hex",
            True,
            f"{image.end} bytes, build {target.build_id} ({target.image_kind_name})",
            start,
        )
        self.enter(dry_run=dry_run)
        if dry_run:
            return None
        self.program(image)
        identity = self.start_app()
        if (identity.build_id, identity.image_kind) != (target.build_id, target.image_kind):
            raise FlashError(
                f"running build {identity.build_id} ({identity.image_kind_name}), "
                f"flashed {target.build_id} ({target.image_kind_name})"
            )
        return identity


class _Only:
    """A view of a backend that lists one device."""

    def __init__(self, backend, info):
        self._backend = backend
        self._info = info

    def devices(self):
        """The one device."""
        return [self._info]

    def open(self, info):
        """Open it on the real backend."""
        return self._backend.open(info)
