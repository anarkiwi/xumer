"""`xumer verify --stage N`: the hardware checklists (docs/spec/verification.md)."""

import dataclasses
import datetime
import hashlib
import json
import os
import pathlib
import subprocess

from xumer import hexfile
from xumer.adapter import Adapter, is_app, is_bootloader, unpowered
from xumer.constants import (
    ALL_LINES,
    CLAIM_POLL_S,
    MINIMAL_CAPS,
    PID,
    TIMING,
    UNPOWERED,
    VID,
    ImageKind,
    Lines,
    Op,
    Status,
    line_names,
)
from xumer.flash import APP_WAIT_S, DFU_WAIT_S, POLL_S, Flasher, is_upstream
from xumer.errors import AdapterNotFound, Disconnected, XumerError, XumerTimeout
from xumer.selftest import UNPOWERED_REASON, Selftest

ROUND_TRIP_LIMIT_S = 10.0
GUARD_HOLD_S = (TIMING["enumeration_guard_ms"] + TIMING["enumeration_guard_slack_ms"]) / 1000
CONTROL_HOLD_S = TIMING["enumeration_guard_control_ms"] / 1000
EXTERNAL_TIMEOUT_S = 30.0
NO_DFU_DEVICE = "no device present"
WAIT_TIMEOUT_S = 0.05
LONG_WAIT_S = 60.0
ABORT_LIMIT_S = TIMING["control_service_max_ms"] / 1000
SNIFF_IDLE_S = 10.0
WDRF = 0x08
REBOOTS = 2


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
    """A checklist step did not pass; values go into its step record in full."""

    def __init__(self, message, values=None):
        super().__init__(message)
        self.values = values or {}


def selftest_failed(values):
    """StepFailed naming the failed selftest checks, with every check's result as its values."""
    failed = [name for name, check in values.items() if check["result"] == "fail"]
    return StepFailed(f"selftest failed: {', '.join(failed)}", {"selftest": values})


class Sysfs:
    """The sysfs controls that step 0.6 uses: a hub port's disable switch."""

    def __init__(self, root=pathlib.Path("/sys")):
        self.root = pathlib.Path(root)

    def devices(self):
        """The sysfs directory of USB devices."""
        return self.root / "bus" / "usb" / "devices"

    def find(self, vid, pid, bus):
        """The sysfs directory of a device on bus, or None."""
        for path in sorted(self.devices().glob("*")):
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

    def port_control(self, device):
        """The disable file of the hub port a device (sysfs name <hub>.<port>) is on."""
        name = pathlib.Path(device).name
        hub, dot, port = name.rpartition(".")
        if not dot:
            bus, _, port = name.partition("-")
            return self.devices() / f"{bus}-0:1.0" / f"usb{bus}-port{port}" / "disable"
        return self.devices() / f"{hub}:1.0" / f"{hub}-port{port}" / "disable"

    @staticmethod
    def usable(control, euid):
        """Whether this process may disable the port."""
        control = pathlib.Path(control)
        return euid == 0 and control.exists() and os.access(control, os.W_OK)

    @staticmethod
    def set_disabled(control, disabled):
        """Disable (True) or enable the port."""
        pathlib.Path(control).write_text("1\n" if disabled else "0\n", encoding="ascii")


RECOVERED = "recovered"
RETRIED = "retried"
NOTED = "noted"


class Stage:
    """A checklist stage: its steps, its record and the shared device steps."""

    number = None
    kind = None
    first_bus_step = None

    def __init__(self, config, backend, clock, *, report=None, progress=True):
        self.config = config
        self.backend = backend
        self.clock = clock
        self.report = report
        self.progress = progress
        self.target = hexfile.load(config.hex).identity()
        self.lines = []
        self.current = None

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

    def check_identity(self, identity):
        """Raise unless the running image is the stage's hex."""
        problems = []
        if identity.build_id != self.target.build_id:
            problems.append(f"build id {identity.build_id}, hex {self.target.build_id}")
        if identity.image_kind != self.kind:
            problems.append(f"image kind {identity.image_kind_name}")
        caps = self.expected_caps()
        if identity.caps != caps:
            problems.append(f"caps 0x{int(identity.caps):x}, expected 0x{int(caps):x}")
        if problems:
            raise StepFailed("; ".join(problems))

    def expected_caps(self):
        """The capability bits the running image must show: those of the hex."""
        return self.target.caps

    def round_trip(self):
        """--enter-only then --start-only, each within 10 s, same build."""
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

    def steps(self):
        """(name, function) in checklist order."""
        raise NotImplementedError

    def prerequisite(self):
        """A passing record of the stage before, for the same build id."""
        before = self.number - 1
        found = PASSED[before](self.config.artifacts, self.target.build_id)
        if found is None:
            image = "minimal" if before == 0 else "full"
            raise StepFailed(
                f"no passing stage {before} record for build {self.target.build_id} in "
                f"{self.config.artifacts}: run --stage {before} with this commit's {image} image"
            )
        return {f"stage{before}": str(found)}

    def run(self):
        """Run every step until one fails; True when all passed or were skipped."""
        for name, func in self.steps():
            self.current = name
            if name == self.first_bus_step:
                self.recover(f"before {name}")
            try:
                values = func()
            except XumerError as err:
                failed = {"error": str(err), "type": type(err).__name__}
                self.record(name, "fail", {**getattr(err, "values", {}), **failed})
                self.recover(f"after {name}")
                return False
            if isinstance(values, Skipped):
                self.record(name, "skipped", {"reason": values.reason})
            elif isinstance(values, NotRun):
                self.record(name, "not run", {"reason": values.reason, **values.values})
            else:
                self.record(name, "pass", values)
        return True

    def recover(self, when):
        """Reset hung drives (docs/spec/verification.md); stages without drives have none."""
        del when

    def write(self, stamp):
        """Write the JSON lines record; returns its path."""
        self.config.artifacts.mkdir(parents=True, exist_ok=True)
        name = f"stage{self.number}-{self.target.build_id[:12]}-{stamp}.jsonl"
        path = self.config.artifacts / name
        with open(path, "w", encoding="utf-8") as handle:
            for line in self.lines:
                handle.write(json.dumps(line, sort_keys=True) + "\n")
        return path


@dataclasses.dataclass(frozen=True)
class Skipped:
    """A step that did not run, and why."""

    reason: str


@dataclasses.dataclass(frozen=True)
class NotRun:
    """A step that could not run here: no model of the drive code (FakeAdapter)."""

    reason: str
    values: dict = dataclasses.field(default_factory=dict)


class Stage0(Stage):
    """Runs stage 0 and writes its record."""

    number = 0
    kind = ImageKind.minimal

    def __init__(  # pylint: disable=too-many-arguments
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
        super().__init__(config, backend, clock, report=report, progress=progress)
        self.run_command = run
        self.sysfs = sysfs or Sysfs()
        self.euid = os.geteuid() if euid is None else euid

    def expected_caps(self):
        """The minimal image shows dfu_entry only."""
        return MINIMAL_CAPS

    def launch(self, argv):
        """Run an external command; its CompletedProcess. StepFailed if it cannot run."""
        run = self.run_command or subprocess.run
        try:
            return run(
                argv, capture_output=True, text=True, timeout=EXTERNAL_TIMEOUT_S, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise StepFailed(f"{' '.join(argv)}: {err}") from err

    def external(self, argv):
        """Run an external command; StepFailed unless it exits 0."""
        result = self.launch(argv)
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

    def dfu(self, command, *args, check=True):
        """dfu-programmer once the bootloader has enumerated, retrying "no device present".

        The retries end DFU_WAIT_S after the wait for the bootloader began.
        """
        argv = [self.config.dfu_programmer, "atmega32u2", command, *args]
        start = self.clock.monotonic()
        try:
            self.flasher().wait_for(is_bootloader, DFU_WAIT_S, "bootloader (03eb:2ff0)")
        except XumerTimeout as err:
            raise StepFailed(f"{' '.join(argv)}: {err}") from err
        while True:
            result = self.launch(argv)
            if result.returncode == 0 or NO_DFU_DEVICE not in result.stderr:
                break
            if self.clock.monotonic() - start >= DFU_WAIT_S:
                break
            self.clock.sleep(CLAIM_POLL_S)
        if check and result.returncode != 0:
            raise StepFailed(f"{' '.join(argv)} exited {result.returncode}: {result.stderr[-200:]}")
        return result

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
        out = {"from": state}
        out["erase"] = self.dfu("erase").stdout[-200:]
        out["flash"] = self.dfu("flash", str(self.config.v14_hex)).stdout[-200:]
        started = self.dfu("start", check=False)
        out["start_exit"] = started.returncode
        start = self.clock.monotonic()
        try:
            flasher.wait_for(is_upstream, APP_WAIT_S, "v14 (16d0:0504)")
        except XumerTimeout as err:
            raise StepFailed(f"dfu-programmer start (exit {started.returncode}): {err}") from err
        out["v14_enumerated_s"] = round(self.clock.monotonic() - start, 3)
        out["v14_check"] = self.external(self.config.v14_check)
        return out

    def enter_from_v14(self):
        """0.2: the v14 tools put the adapter into the bootloader within 30 s."""
        values = {"to_v14": self.to_v14()}
        start = self.clock.monotonic()
        entered = self.launch(self.config.v14_enter)
        values["enter_exit"] = entered.returncode
        values["enter"] = entered.stdout[-200:]
        try:
            self.flasher().wait_for(is_bootloader, DFU_WAIT_S, "bootloader (03eb:2ff0)")
        except XumerTimeout as err:
            raise StepFailed(
                f"{' '.join(self.config.v14_enter)} (exit {entered.returncode}): {err}"
            ) from err
        values["bootloader_s"] = round(self.clock.monotonic() - start, 3)
        return values

    def check_minimal(self):
        """The minimal image answers a bulk command with not_supported."""
        with Adapter.open(self.config.serial, backend=self.backend, clock=self.clock) as adapter:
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

    def restore_rehearsal(self):
        """0.5: to v14 with dfu-programmer, check it, then back through 0.2 and 0.3."""
        return {"v14": self.enter_from_v14(), "minimal": self.flash_minimal()}

    def _port(self):
        app = [info for info in self.backend.devices() if is_app(info)]
        if len(app) != 1:
            raise StepFailed(f"{len(app)} xumer applications present; attach exactly one")
        device = self.sysfs.find(VID, PID, app[0].bus)
        if device is None:
            raise StepFailed("the adapter is not in sysfs")
        return self.sysfs.port_control(device)

    def hold(self, control, seconds):
        """Reboot, hold the port disabled for seconds, enable it; (what came, seconds to it)."""
        with Adapter.open(self.config.serial, backend=self.backend, clock=self.clock) as adapter:
            adapter.reboot()
        self.sysfs.set_disabled(control, True)
        try:
            self.clock.sleep(seconds)
        finally:
            self.sysfs.set_disabled(control, False)
        start = self.clock.monotonic()
        while self.clock.monotonic() - start <= DFU_WAIT_S:
            devices = self.backend.devices()
            if any(is_app(info) for info in devices):
                return "application", round(self.clock.monotonic() - start, 3)
            if any(is_bootloader(info) for info in devices):
                return "bootloader", round(self.clock.monotonic() - start, 3)
            self.clock.sleep(POLL_S)
        raise StepFailed(f"no device within {DFU_WAIT_S:g} s of enabling the port")

    def guarded_boot(self):
        """0.6: a held-off application reaches the bootloader; a short hold does not."""
        control = self._port() if self.euid == 0 else None
        if control is None or not self.sysfs.usable(control, self.euid):
            return Skipped("needs root and the hub port's disable control")
        try:
            came, after = self.hold(control, GUARD_HOLD_S)
            if came != "bootloader":
                raise StepFailed(f"guard hold of {GUARD_HOLD_S:g} s: the {came} came back")
            self.check_identity(self.flasher().start_app())
            control_came, control_after = self.hold(control, CONTROL_HOLD_S)
            if control_came != "application":
                raise StepFailed(f"control hold of {CONTROL_HOLD_S:g} s: the bootloader came")
            self.check_identity(self.flasher().identify_app())
        finally:
            self.sysfs.set_disabled(control, False)
        return {
            "port": str(control),
            "guard_hold_s": GUARD_HOLD_S,
            "bootloader_after_s": after,
            "control_hold_s": CONTROL_HOLD_S,
            "application_after_s": control_after,
        }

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


@dataclasses.dataclass
class Stage1Config:
    """What stage 1 needs on the hardware host."""

    hex: pathlib.Path
    artifacts: pathlib.Path = pathlib.Path("artifacts")
    serial: str | None = None
    round_trips: int = 3
    no_reset: bool = False
    sniff_s: float = SNIFF_IDLE_S
    drives_off: bool = False


def passed_record(artifacts, number, build_id, last):
    """Path of a stage record for build_id with no failed step and step `last` passed, or None."""
    pattern = f"stage{number}-{build_id[:12]}-*.jsonl"
    for path in sorted(pathlib.Path(artifacts).glob(pattern)):
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        steps = {line["step"]: line["result"] for line in lines if line["build_id"] == build_id}
        if steps.get(last) == "pass" and set(steps.values()) <= {
            "pass",
            "skipped",
            RECOVERED,
            RETRIED,
            NOTED,
        }:
            return path
    return None


def passed_stage0(artifacts, build_id):
    """Path of a stage 0 record for build_id in which every step passed, or None."""
    return passed_record(artifacts, 0, build_id, "0.6 guarded boot")


class Stage1(Stage):
    """Stage 1: the full image's identify, outputs, selftest, lines, sniff and abort."""

    number = 1
    kind = ImageKind.full

    def __init__(self, config, backend, clock, *, report=None, progress=True):
        super().__init__(config, backend, clock, report=report, progress=progress)
        self.selftest = None

    def open(self):
        """The adapter, opened for raw line access."""
        return Adapter.open(self.config.serial, backend=self.backend, raw=True, clock=self.clock)

    def flash_full(self):
        """1.1: flash the full hex; identify shows image kind full and the build's caps."""
        flasher = self.flasher()
        identity = flasher.flash(self.config.hex)
        self.check_identity(identity)
        return {
            "steps": [dataclasses.asdict(step) for step in flasher.steps],
            "identity": identity.as_dict(),
        }

    def _wait_app(self, old=None):
        """Identity of the application once it is back, found by VID:PID and serial.

        old: the DeviceInfo it had before a reboot, never taken for the new one.
        A device that leaves while being opened is retried within APP_WAIT_S.
        """
        flasher = self.flasher()
        limit = self.clock.monotonic() + APP_WAIT_S
        while True:
            left = max(limit - self.clock.monotonic(), 0.0)
            try:
                flasher.wait_for(
                    lambda info: info != old and (is_app(info) or is_bootloader(info)),
                    left,
                    "adapter",
                )
                if any(is_bootloader(info) for info in self.backend.devices()):
                    raise StepFailed("the bootloader came back instead of the application")
                flasher.wait_for(
                    lambda info: info != old and flasher.is_xumer_app(info),
                    left,
                    "xumer application",
                )
                return flasher.identify_app()
            except (Disconnected, AdapterNotFound) as err:
                if self.clock.monotonic() >= limit:
                    raise StepFailed(f"no application within {APP_WAIT_S:g} s: {err}") from err
                self.clock.sleep(POLL_S)

    def outputs_released(self):
        """1.1a: the outputs byte of lines reads 0 at each point of the checklist."""
        seen = {}

        def check(adapter, point):
            state = adapter.line_state()
            outputs = state.outputs
            seen[point] = int(outputs)
            if outputs:
                raise StepFailed(f"outputs 0x{int(outputs):02x} {point}: keep drives powered off")
            if self.config.drives_off and not unpowered(state.bus):
                raise StepFailed(f"expected an unpowered IEC bus {point}")
            return state.bus

        with self.open() as adapter:
            check(adapter, "after start")
            adapter.reboot()
        self._wait_app()
        with self.open() as adapter:
            bus = check(adapter, "after reboot")
            try:
                adapter.wait_lines(ALL_LINES, ALL_LINES & ~bus, timeout=WAIT_TIMEOUT_S)
            except XumerTimeout:
                pass
            check(adapter, "after a lines_wait timeout")
            adapter.send(
                Op.lines_wait,
                params=bytes([int(ALL_LINES), int(ALL_LINES & ~bus)]),
                timeout=LONG_WAIT_S,
            )
            self.clock.sleep(WAIT_TIMEOUT_S)
            if not adapter.abort().was_running:
                raise StepFailed("abort found no lines_wait running")
            check(adapter, "after an abort of a lines_wait")
            adapter.set_lines(assert_=ALL_LINES)
            _, status = adapter.command(Op.lines_set, params=bytes([int(ALL_LINES)]))
            if status.code != Status.bad_request:
                raise StepFailed(f"a short lines_set answered {status.name}, not bad_request")
            check(adapter, "after bad_request")
            adapter.set_lines(assert_=ALL_LINES)
            adapter.abort()
            check(adapter, "after lines_set of every line and abort")
        return {"drives_off": self.config.drives_off, "outputs": seen}

    def run_selftest(self):
        """1.3: xumer selftest passes; without a powered drive only what needs no pull-ups."""
        with self.open() as adapter:
            self.selftest = Selftest(
                adapter, self.clock, no_reset=self.config.no_reset, progress=self.progress
            )
            ok = self.selftest.run()
        values = {
            check.name: {"result": check.result, **check.values} for check in self.selftest.checks
        }
        if not ok:
            raise selftest_failed(values)
        return values

    def powered(self):
        """Whether the selftest saw a powered bus."""
        return bool(self.selftest is not None and self.selftest.powered)

    def read_lines(self):
        """1.4: with every output released, read the five lines."""
        with self.open() as adapter:
            adapter.abort()
            state = adapter.line_state()
        values = {line.name: bool(state.bus & line) for line in Lines}
        values["outputs"] = int(state.outputs)
        if state.outputs:
            raise StepFailed(f"outputs 0x{int(state.outputs):02x} after abort")
        if self.powered():
            if state.bus:
                raise StepFailed(f"powered bus with {line_names(state.bus)} asserted")
        elif not unpowered(state.bus):
            raise StepFailed(f"unpowered bus but {line_names(UNPOWERED & ~state.bus)} released")
        return values

    def loopback(self):
        """1.5: selftest's loopback and release times (powered drive)."""
        if not self.powered():
            return Skipped(UNPOWERED_REASON)
        check = next(c for c in self.selftest.checks if c.name == "loopback")
        if check.result != "pass":
            raise StepFailed(f"loopback {check.result}: {check.values}")
        return check.values

    def sniff_idle(self):
        """1.6: a 10 s sniff: TIME continuous, END duration, no EDGE unless a drive boots."""
        with self.open() as adapter:
            trace = adapter.sniff(self.config.sniff_s)
        values = trace.summary()
        if not trace.continuous() or trace.end_name != "duration":
            raise StepFailed(f"sniff: {values}")
        if values["edges"] != 1 and not self.powered():
            raise StepFailed(f"{values['edges'] - 1} edges after the first on an unpowered bus")
        return values

    def abort_wait(self):
        """1.7: abort of a long lines_wait within ABORT_LIMIT_S, state 1; then echo works."""
        with self.open() as adapter:
            bus = adapter.lines()
            value = ALL_LINES & ~bus
            adapter.send(
                Op.lines_wait, params=bytes([int(ALL_LINES), int(value)]), timeout=LONG_WAIT_S
            )
            self.clock.sleep(WAIT_TIMEOUT_S)
            start = self.clock.monotonic()
            result = adapter.abort()
            elapsed = self.clock.monotonic() - start
            if not result.was_running or result.op != Op.lines_wait:
                raise StepFailed(f"abort reply {result}")
            if elapsed > ABORT_LIMIT_S:
                raise StepFailed(f"abort took {elapsed * 1000:.1f} ms")
            data = b"xumer stage 1"
            if adapter.echo(data) != data:
                raise StepFailed("echo after abort differs")
        return {"abort_ms": round(elapsed * 1000, 3), "waited_for": line_names(value)}

    def reboots(self):
        """1.8: two reboots without a bulk command: same build, WDRF, no boot-loop count."""
        causes = []
        for _ in range(REBOOTS):
            with Adapter.open(
                self.config.serial, backend=self.backend, clock=self.clock
            ) as adapter:
                old = adapter.handle.info
                adapter.reboot()
            identity = self._wait_app(old)
            self.check_identity(identity)
            if not identity.reset_cause & WDRF:
                raise StepFailed(f"reset cause 0x{identity.reset_cause:02x} without WDRF")
            causes.append(f"0x{identity.reset_cause:02x}")
        return {"reset_causes": causes}

    def steps(self):
        """(name, function) in checklist order."""
        out = [
            ("1.0 stage 0 record", self.prerequisite),
            ("1.1 flash full image", self.flash_full),
            ("1.1a outputs released", self.outputs_released),
        ]
        out += [
            (f"1.2 round trip {n}", self.round_trip) for n in range(1, self.config.round_trips + 1)
        ]
        out += [
            ("1.3 selftest", self.run_selftest),
            ("1.4 lines", self.read_lines),
            ("1.5 loopback", self.loopback),
            ("1.6 sniff idle", self.sniff_idle),
            ("1.7 abort", self.abort_wait),
            ("1.8 reboot and boot-loop", self.reboots),
        ]
        return out


def passed_stage1(artifacts, build_id):
    """Path of a stage 1 record for build_id with no failed step, or None."""
    return passed_record(artifacts, 1, build_id, "1.8 reboot and boot-loop")


def passed_stage2(artifacts, build_id):
    """Path of a stage 2 record for build_id with no failed step, or None."""
    return passed_record(artifacts, 2, build_id, "2.12 read_d64")


PASSED = {0: passed_stage0, 1: passed_stage1, 2: passed_stage2}
