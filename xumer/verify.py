"""`xumer verify --stage 0`: the DFU round trip checklist (docs/spec/verification.md)."""

import dataclasses
import datetime
import hashlib
import json
import os
import pathlib
import subprocess

from xumer import hexfile
from xumer.adapter import Adapter, is_bootloader
from xumer.constants import DFU_PID, DFU_VID, MINIMAL_CAPS, ImageKind, Op, Status
from xumer.flash import APP_WAIT_S, DFU_WAIT_S, POLL_S, Flasher, is_upstream
from xumer.errors import XumerError

ROUND_TRIP_LIMIT_S = 10.0
GUARD_WINDOW_S = (20.0, 25.0)
GUARD_WAIT_S = 35.0
EXTERNAL_TIMEOUT_S = 30.0


def sha256_file(path):
    """SHA-256 of a file, hex."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclasses.dataclass
class Stage0Config:
    """What stage 0 needs on the hardware host."""

    hex: pathlib.Path
    v14_hex: pathlib.Path
    v14_tools: list
    v14_enter: list
    v14_check: list
    dfu_programmer: str = "dfu-programmer"
    artifacts: pathlib.Path = pathlib.Path("artifacts")
    serial: str | None = None
    round_trips: int = 3


class StepFailed(XumerError):
    """A checklist step did not pass."""


class Sysfs:
    """The sysfs controls that step 0.6 uses."""

    def __init__(self, root=pathlib.Path("/sys")):
        self.root = pathlib.Path(root)

    def _default(self, bus):
        return self.root / "bus" / "usb" / "devices" / f"usb{bus}" / "authorized_default"

    def usable(self, bus, euid):
        """Whether new devices on bus can be left unauthorized."""
        path = self._default(bus)
        return euid == 0 and path.exists() and os.access(path, os.W_OK)

    def authorized_default(self, bus):
        """Current value."""
        return self._default(bus).read_text(encoding="ascii").strip()

    def set_authorized_default(self, bus, value):
        """Set the value for new devices on bus."""
        self._default(bus).write_text(f"{value}\n", encoding="ascii")

    def find(self, vid, pid, bus):
        """The sysfs directory of a device on bus, or None."""
        for path in sorted((self.root / "bus" / "usb" / "devices").glob("*")):
            try:
                found = (
                    int((path / "idVendor").read_text(encoding="ascii"), 16),
                    int((path / "idProduct").read_text(encoding="ascii"), 16),
                    int((path / "busnum").read_text(encoding="ascii")),
                )
            except (OSError, ValueError):
                continue
            if found == (vid, pid, bus):
                return path
        return None

    def authorize(self, path):
        """Authorize one device."""
        (pathlib.Path(path) / "authorized").write_text("1\n", encoding="ascii")


class Stage0:
    """Runs stage 0 and writes its record."""

    def __init__(
        self,
        config,
        backend,
        clock,
        *,
        run=None,
        sysfs=None,
        euid=None,
        report=None,
        progress=True,
    ):
        self.config = config
        self.backend = backend
        self.clock = clock
        self.run_command = run
        self.sysfs = sysfs or Sysfs()
        self.euid = os.geteuid() if euid is None else euid
        self.report = report
        self.progress = progress
        self.target = hexfile.load(config.hex).identity()
        self.lines = []

    def flasher(self):
        """A Flasher on this stage's backend."""
        return Flasher(
            self.backend, clock=self.clock, serial=self.config.serial, progress=self.progress
        )

    def record(self, step, result, values):
        """Add a record line and report it."""
        line = {
            "step": step,
            "result": result,
            "values": values,
            "build_id": self.target.build_id,
            "time": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        self.lines.append(line)
        if self.report is not None:
            self.report(line)
        return line

    def external(self, argv):
        """Run an external command; StepFailed unless it exits 0."""
        run = self.run_command or subprocess.run
        try:
            result = run(
                argv, capture_output=True, text=True, timeout=EXTERNAL_TIMEOUT_S, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise StepFailed(f"{' '.join(argv)}: {err}") from err
        if result.returncode != 0:
            raise StepFailed(f"{' '.join(argv)} exited {result.returncode}: {result.stderr[-200:]}")
        return result.stdout[-200:]

    def inventory(self):
        """0.1: the v14 hex and tools are present; their SHA-256."""
        paths = [self.config.v14_hex, *self.config.v14_tools]
        missing = [str(path) for path in paths if not pathlib.Path(path).is_file()]
        if missing:
            raise StepFailed(f"missing: {', '.join(missing)}")
        return {str(path): sha256_file(path) for path in paths}

    def to_v14(self):
        """Put v14 on the adapter from xumer or the bootloader with dfu-programmer."""
        flasher = self.flasher()
        state = flasher.state()
        if state == "upstream":
            return {"from": "v14"}
        if state == "app":
            flasher.enter()
        elif state != "bootloader":
            raise StepFailed("no adapter found")
        dfu = self.config.dfu_programmer
        out = {"from": state}
        for argv in (
            [dfu, "atmega32u2", "erase"],
            [dfu, "atmega32u2", "flash", str(self.config.v14_hex)],
            [dfu, "atmega32u2", "start"],
        ):
            out[argv[2]] = self.external(argv)
        start = self.clock.monotonic()
        flasher.wait_for(is_upstream, APP_WAIT_S, "v14 (16d0:0504)")
        out["v14_enumerated_s"] = round(self.clock.monotonic() - start, 3)
        out["v14_check"] = self.external(self.config.v14_check)
        return out

    def enter_from_v14(self):
        """0.2: the v14 tools put the adapter into the bootloader within 30 s."""
        values = {"to_v14": self.to_v14()}
        start = self.clock.monotonic()
        values["enter"] = self.external(self.config.v14_enter)
        self.flasher().wait_for(is_bootloader, DFU_WAIT_S, "bootloader (03eb:2ff0)")
        values["bootloader_s"] = round(self.clock.monotonic() - start, 3)
        return values

    def check_identity(self, identity):
        """Raise unless the running image is the stage's minimal hex."""
        problems = []
        if identity.build_id != self.target.build_id:
            problems.append(f"build id {identity.build_id}, hex {self.target.build_id}")
        if identity.image_kind != ImageKind.minimal:
            problems.append(f"image kind {identity.image_kind_name}")
        if identity.caps != MINIMAL_CAPS:
            problems.append(f"caps 0x{int(identity.caps):x}")
        if problems:
            raise StepFailed("; ".join(problems))

    def check_minimal(self):
        """The minimal image answers a bulk command with not_supported."""
        with Adapter.open(self.config.serial, backend=self.backend) as adapter:
            _, status = adapter.command(Op.echo, out=b"\x55" * 3, in_len=3, timeout=1.0)
        if status.code != Status.not_supported:
            raise StepFailed(f"echo answered {status.name}, expected not_supported")
        return status.name

    def flash_minimal(self):
        """0.3: flash the minimal hex from the bootloader and identify it."""
        flasher = self.flasher()
        identity = flasher.flash(self.config.hex)
        self.check_identity(identity)
        return {
            "steps": [dataclasses.asdict(step) for step in flasher.steps],
            "identity": identity.as_dict(),
            "echo": self.check_minimal(),
        }

    def round_trip(self):
        """0.4: --enter-only then --start-only, each within 10 s, same build."""
        flasher = self.flasher()
        start = self.clock.monotonic()
        flasher.enter()
        enter_s = self.clock.monotonic() - start
        start = self.clock.monotonic()
        identity = flasher.start_app()
        start_s = self.clock.monotonic() - start
        self.check_identity(identity)
        if max(enter_s, start_s) > ROUND_TRIP_LIMIT_S:
            raise StepFailed(f"enter {enter_s:.1f} s, start {start_s:.1f} s: over 10 s")
        return {"enter_s": round(enter_s, 3), "start_s": round(start_s, 3)}

    def restore_rehearsal(self):
        """0.5: to v14 with dfu-programmer, check it, then back through 0.2 and 0.3."""
        return {"v14": self.enter_from_v14(), "minimal": self.flash_minimal()}

    def _bus(self):
        for info in self.backend.devices():
            if (info.vid, info.pid) != (DFU_VID, DFU_PID) and not is_upstream(info):
                return info.bus
        raise StepFailed("adapter not found")

    def guarded_boot(self):
        """0.6: with new devices unauthorized, the guard reaches the bootloader in 20-25 s."""
        bus = self._bus()
        if not self.sysfs.usable(bus, self.euid):
            return None
        old = self.sysfs.authorized_default(bus)
        self.sysfs.set_authorized_default(bus, 0)
        try:
            with Adapter.open(self.config.serial, backend=self.backend) as adapter:
                adapter.reboot()
            start = self.clock.monotonic()
            while (path := self.sysfs.find(DFU_VID, DFU_PID, bus)) is None:
                if self.clock.monotonic() - start > GUARD_WAIT_S:
                    raise StepFailed(f"no bootloader within {GUARD_WAIT_S:g} s")
                self.clock.sleep(POLL_S)
            elapsed = self.clock.monotonic() - start
            self.sysfs.authorize(path)
        finally:
            self.sysfs.set_authorized_default(bus, old)
        identity = self.flasher().start_app()
        self.check_identity(identity)
        low, high = GUARD_WINDOW_S
        if not low <= elapsed <= high:
            raise StepFailed(f"bootloader after {elapsed:.1f} s, outside {low:g}-{high:g} s")
        return {"bootloader_s": round(elapsed, 3)}

    def steps(self):
        """(name, function) in checklist order."""
        out = [
            ("0.1 inventory", self.inventory),
            ("0.2 enter DFU from v14", self.enter_from_v14),
            ("0.3 flash minimal", self.flash_minimal),
        ]
        out += [
            (f"0.4 round trip {n}", self.round_trip) for n in range(1, self.config.round_trips + 1)
        ]
        out += [
            ("0.5 restore rehearsal", self.restore_rehearsal),
            ("0.6 guarded boot", self.guarded_boot),
        ]
        return out

    def run(self):
        """Run every step until one fails; True when all passed or were skipped."""
        for name, func in self.steps():
            try:
                values = func()
            except XumerError as err:
                self.record(name, "fail", {"error": str(err), "type": type(err).__name__})
                return False
            if values is None:
                self.record(name, "skipped", {"reason": "needs root and authorized_default"})
            else:
                self.record(name, "pass", values)
        return True

    def write(self, stamp):
        """Write the JSON lines record; returns its path."""
        self.config.artifacts.mkdir(parents=True, exist_ok=True)
        path = self.config.artifacts / f"stage0-{self.target.build_id[:12]}-{stamp}.jsonl"
        with open(path, "w", encoding="utf-8") as handle:
            for line in self.lines:
                handle.write(json.dumps(line, sort_keys=True) + "\n")
        return path
