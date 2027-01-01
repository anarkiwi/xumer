"""`xumer verify --stage 2`: standard IEC with powered drives (docs/spec/verification.md)."""

import dataclasses
import hashlib
import json
import pathlib
import re
import sys

import numpy as np
from retrochipmap import cbm1541, cbm1571, cbm1581
from vagrant_moses.images.sector import SectorError
import tqdm

from xumer import iectiming, safety
from xumer.adapter import Adapter, unpowered
from xumer.constants import IEC, ImageKind, Lines, line_names
from xumer.dos import LOAD_SA, SECTOR_BYTES, TALKER_RELEASE_S, d64_locations
from xumer.errors import (
    DriveError,
    ResetFailed,
    SafetyRefused,
    TransferError,
    XumerError,
)
from xumer.selftest import UNPOWERED_REASON, Selftest
from xumer.verify import (
    LONG_WAIT_S,
    NOTED,
    RECOVERED,
    RETRIED,
    Skipped,
    Stage,
    StepFailed,
    selftest_failed,
)

DRIVE_RANGE = range(8, 31)
HUNG = Lines.CLK | Lines.DATA | Lines.ATN


def dos_code(error):
    """The DOS status code a D64 error-info byte stands for: 0 for no error, else 20-29."""
    return SectorError(int(error)).dos_code


DOS_SPECIAL = re.compile(rb"[,:*?=]")
STAGE2_SNIFF_S = 10.0
RAM_PROBE = 0x0600
RAM_PROBE_BYTES = 16
VECTORS = 0xFFFA
VECTOR_BYTES = 6
POWER_ON = 73
RTS = b"\x60"
HEADER_SECTORS = {"1581": ((40, 0), 0x04, 0x16)}
HEADER_DEFAULT = ((18, 0), 0x90, 0xA2)
HEADER_PAD = b"\xa0 "
IO_PROBE = {
    "1541": cbm1541.VIA1_BASE,
    "1571": cbm1571.VIA1_BASE,
    "1581": cbm1581.CIA_BASE,
    None: cbm1541.VIA1_BASE,
}
REFUSED_COMMANDS = (
    b"N0:XUMER,X1",
    b"S0:XUMER",
    b"R0:A=B",
    b"C0:A=B",
    b"V0",
    b"B-W 2 0 18 0",
    b"B-A 0 18 0",
    b"B-F 0 18 0",
    b"U2 2 0 18 0",
    b"UB 2 0 18 0",
    b"&XUMER",
    b"M-W\x00\x00\x01\x00",
)
REFUSED_OPENS = ((2, b"XUMER,S,W"), (2, b"XUMER,S,A"), (2, b"XUMER,S,M"), (2, b"@0:XUMER"))


class CountingHandle:
    """A handle that counts the bulk OUT transfers of the handle it wraps."""

    def __init__(self, inner, counter):
        self._inner = inner
        self._counter = counter

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def bulk_out(self, endpoint, data, timeout):
        """Count, then send."""
        self._counter["bulk_out"] += 1
        return self._inner.bulk_out(endpoint, data, timeout)


class CountingBackend:
    """A backend whose handles count bulk OUT transfers (step 2.8)."""

    def __init__(self, inner):
        self._inner = inner
        self.counter = {"bulk_out": 0}

    def devices(self):
        """The wrapped backend's devices."""
        return self._inner.devices()

    def open(self, info):
        """A counting handle on the wrapped backend's."""
        return CountingHandle(self._inner.open(info), self.counter)

    def close(self):
        """Nothing of its own to close: the caller owns the wrapped backend."""


@dataclasses.dataclass
class Stage2Config:
    """What stage 2 needs on the hardware host."""

    hex: pathlib.Path
    artifacts: pathlib.Path = pathlib.Path("artifacts")
    serial: str | None = None
    drives: list | None = None
    no_reset: bool = False
    sniff_s: float = STAGE2_SNIFF_S
    roms: dict | None = None
    planned_resets_only: bool = False


class Stage2(Stage):  # pylint: disable=too-many-public-methods
    """Stage 2: standard IEC with powered drives on the bus."""

    number = 2
    kind = ImageKind.full
    first_bus_step = "2.1 bus reset"

    def __init__(self, config, backend, clock, *, report=None, progress=True):
        super().__init__(config, backend, clock, report=report, progress=progress)
        self.counting = CountingBackend(backend)
        self.adapter = None
        self.found = []

    def _meter(self, desc, unit="B"):
        meter = tqdm.tqdm(
            desc=desc, unit=unit, unit_scale=True, file=sys.stderr, disable=not self.progress
        )
        last = [0]

        def update(done, total):
            if total is not None and meter.total != total:
                meter.total = total
            meter.update(max(done - last[0], 0))
            last[0] = done

        return meter, update

    def _attempt_failed(self, label, attempt, lines, error):
        """Record one failed reset attempt with the lines it left held."""
        held = line_names(Lines(int(lines)) & HUNG)
        self.record(f"{label}: reset attempt {attempt}", RETRIED, {"held": held, "error": error})

    def settled_reset(self, label):
        """A reset by state; each attempt whose boot did not start is recorded."""
        try:
            result = self.adapter.reset_bus(settle=float(IEC["reset_settle_default_s"]))
        except ResetFailed as err:
            self._record_failed(label, err.failed)
            raise
        self._record_failed(label, result.failed)
        return result

    def _record_failed(self, label, failed):
        for attempt, lines in failed:
            self._attempt_failed(label, attempt, lines, "boot did not start")

    def recover(self, when):
        """With the adapter's outputs released, clear a drive holding CLK, DATA or ATN.

        A held CLK gets ATN and UNTALK first; a reset by state if a line stays held.
        """
        if self.adapter is None:
            return
        step = f"recovery {when}"
        try:
            self.adapter.abort()
            state = self.adapter.line_state()
            if state.outputs:
                self.adapter.set_lines(release=state.outputs)
                state = self.adapter.line_state()
            held = state.bus & HUNG
            if not held or unpowered(state.bus):
                return
            values = {"held": line_names(held)}
            if self.config.planned_resets_only:
                self.record(step, "held", values)
                return
            if held & Lines.CLK and self.untalk_clears():
                self.record(step, RECOVERED, {**values, "cleared_by": "UNTALK"})
                return
            try:
                result = self.settled_reset(step)
            except XumerError as err:
                self.record(step, "held", {**values, "reset": str(err)})
                return
            values["cleared_by"] = "reset by state"
            values["reset"] = {
                "settle_s": round(result.settle_s, 3),
                "attempts": result.attempts,
                "lines": line_names(result.lines),
            }
            self.record(step, RECOVERED, values)
        except XumerError as err:
            self.record(step, "error", {"error": str(err), "type": type(err).__name__})

    def untalk_clears(self):
        """ATN and UNTALK for a drive left talking; whether CLK, DATA and ATN are then released."""
        try:
            self.adapter.iec.untalk()
        except XumerError:
            pass
        return self.adapter.released(HUNG, timeout=TALKER_RELEASE_S)

    def event(self, kind, values):
        """An adapter event (a timeout, a recovery), recorded at once under the running step."""
        self.record(f"{self.current}: {kind}", RECOVERED if "recovered" in kind else NOTED, values)

    def devices(self):
        """Device numbers of the drives found in 2.2."""
        return [info.device for info in self.found]

    def powered(self):
        """The running image is the hex's, and the bus reads powered."""
        self.adapter = Adapter.open(
            self.config.serial, backend=self.counting, raw=True, clock=self.clock
        )
        if self.config.planned_resets_only:
            self.adapter.retry_resets = False
        self.adapter.on_event = self.event
        if self.config.roms is not None:
            self.adapter.dos.roms = self.config.roms
        self.check_identity(self.adapter.identity)
        self.adapter.abort()
        bus = self.adapter.lines()
        if unpowered(bus):
            raise StepFailed(f"{UNPOWERED_REASON}: stage {self.number} needs powered drives")
        if self.config.planned_resets_only and bus & HUNG:
            raise StepFailed(f"initial bus held: {line_names(bus & HUNG)}")
        return {"lines": line_names(bus), "build_id": self.adapter.identity.build_id}

    def bus_reset(self):
        """2.1: reset settles; a sniff just after a no-settle reset starts held and ends released.

        The lines are a wired OR, so several drives may give a single release.
        """
        result = self.settled_reset("2.1 bus reset")
        boot = Lines.CLK | Lines.DATA
        for attempt in range(1, self.adapter.reset_attempts + 1):
            self.adapter.reset_bus(settle=None)
            trace = self.adapter.sniff(self.config.sniff_s)
            _, lines, _ = trace.edges
            summary = trace.summary()
            if not lines.size or not lines[0] & boot:
                raise StepFailed(f"CLK and DATA released at the sniff's start: {summary}")
            if not lines[-1] & boot:
                break
            held = line_names(Lines(int(lines[-1])) & boot)
            error = f"{held} still held at the sniff's end: {summary}"
            self._attempt_failed("2.1 bus reset (sniff)", attempt, lines[-1], error)
            if attempt == self.adapter.reset_attempts:
                raise StepFailed(error)
            self.settled_reset("2.1 bus reset (sniff)")
        self.adapter.wait_lines(Lines.CLK | Lines.DATA, Lines(0), timeout=LONG_WAIT_S)
        return {
            "settle_s": round(result.settle_s, 3),
            "clk_s": round(result.clk_s, 3),
            "attempts": result.attempts,
            "sniff": summary,
        }

    def find_drives(self):
        """2.2: drives() finds every drive and gives each a model; unmatched ROMs are recorded."""
        devices = self.config.drives or list(DRIVE_RANGE)
        meter, update = self._meter("drive ROMs")
        with meter:
            self.found = self.adapter.dos.drives(devices, progress=update)
        missing = sorted(set(self.config.drives or []) - set(self.devices()))
        unknown = [info.device for info in self.found if info.model is None]
        values = {
            str(info.device): {"rom": info.rom, "sha256": info.sha256, "model": info.model}
            for info in self.found
        }
        if not self.found or missing or unknown:
            raise StepFailed(f"missing {missing}, no model {unknown}: {values}")
        return values

    def power_on_status(self):
        """2.3: after reset, each status is the 73 power-up message."""
        self.settled_reset("2.3 status")
        values = {}
        for dev in self.devices():
            status = self.adapter.dos.status(dev)
            values[str(dev)] = str(status)
            if status.code != POWER_ON:
                raise StepFailed(f"device {dev}: {status}")
        return values

    def _first_readable(self, dev, entries):
        """(entry, bytes, tried): the first PRG that reads nonempty, and what failed before it."""
        tried = []
        for entry in entries:
            if entry.type != "PRG":
                continue
            label = entry.name.hex()
            if safety.write_open(entry.name, LOAD_SA) is not None:
                tried.append({"name": label, "skipped": "refused by the safety rules"})
                continue
            if DOS_SPECIAL.search(entry.name):
                tried.append({"name": label, "skipped": "DOS option or pattern"})
                continue
            meter, update = self._meter(f"{dev}: {entry.name.decode('ascii', 'replace')}")
            try:
                with meter:
                    data = self.adapter.dos.read_file(dev, entry.name, progress=update)
            except (DriveError, TransferError) as err:
                tried.append({"name": label, "error": str(err)})
                continue
            if data:
                return entry, data, tried
            tried.append({"name": label, "error": "0 bytes"})
        return None, b"", tried

    def directory_and_file(self):
        """2.4: the directory parses; the first PRG that reads nonempty reads the same twice.

        Listed block counts are recorded, not compared. A disk listing no PRG
        passes on its directory, with the file read recorded as not run.
        """
        values = {}
        for dev in self.devices():
            listing = self.adapter.dos.directory(dev)
            if not any(entry.type == "PRG" for entry in listing.entries):
                values[str(dev)] = {
                    "header": listing.header.hex(),
                    "id": listing.id.hex(),
                    "entries": len(listing.entries),
                    "file": "not run: no PRG entry listed",
                }
                continue
            entry, first, tried = self._first_readable(dev, listing.entries)
            if entry is None:
                raise StepFailed(f"device {dev}: no PRG entry reads", {"tried": tried})
            second = self.adapter.dos.read_file(dev, entry.name)
            if second != first:
                raise StepFailed(
                    f"device {dev}: {entry.name.hex()} read {len(first)} then {len(second)} bytes,"
                    " different"
                )
            values[str(dev)] = {
                "header": listing.header.hex(),
                "id": listing.id.hex(),
                "file": entry.name.hex(),
                "listed_blocks": entry.blocks,
                "bytes": len(first),
                "tried": tried,
            }
        return values

    def header_sector(self):
        """2.5: the header sector matches the directory's name and id."""
        values = {}
        for info in self.found:
            listing = self.adapter.dos.directory(info.device)
            (track, sector), name_at, id_at = HEADER_SECTORS.get(info.model, HEADER_DEFAULT)
            try:
                data = self.adapter.dos.read_sector(info.device, track, sector)
            except DriveError as err:
                raise StepFailed(f"device {info.device}: {track}/{sector}: {err}") from err
            name = data[name_at : name_at + 16].rstrip(HEADER_PAD)
            disk_id = data[id_at : id_at + 2]
            header = listing.header.rstrip(HEADER_PAD)
            values[str(info.device)] = {
                "sector": [track, sector],
                "name": name.hex(),
                "id": disk_id.hex(),
                "listing_name": header.hex(),
                "listing_id": listing.id.hex(),
            }
            if name != header or disk_id != listing.id:
                raise StepFailed(f"device {info.device}: {json.dumps(values[str(info.device)])}")
        return values

    def memory(self):
        """2.6: vectors match the ROM read in 2.2; a RAM round trip; I/O refused."""
        dos = self.adapter.dos
        values = {}
        for info in self.found:
            dev = info.device
            vectors = dos.read_memory(dev, VECTORS, VECTOR_BYTES)
            page = dos.pages.get(dev, b"")
            if vectors != page[-VECTOR_BYTES:]:
                raise StepFailed(f"device {dev}: vectors {vectors.hex()} differ from the ROM")
            before = dos.read_memory(dev, RAM_PROBE, RAM_PROBE_BYTES)
            pattern = bytes((i * 37 + dev) & 0xFF for i in range(RAM_PROBE_BYTES))
            dos.write_memory(dev, RAM_PROBE, pattern)
            back = dos.read_memory(dev, RAM_PROBE, RAM_PROBE_BYTES)
            dos.write_memory(dev, RAM_PROBE, before)
            restored = dos.read_memory(dev, RAM_PROBE, RAM_PROBE_BYTES)
            if back != pattern or restored != before:
                raise StepFailed(f"device {dev}: RAM round trip {back.hex()} {restored.hex()}")
            probe = IO_PROBE.get(info.model, IO_PROBE[None])
            try:
                dos.read_memory(dev, probe, 1)
            except SafetyRefused:
                pass
            else:
                raise StepFailed(f"device {dev}: I/O read at 0x{probe:04x} was not refused")
            values[str(dev)] = {"vectors": vectors.hex(), "ram": f"0x{RAM_PROBE:04x}"}
        return values

    def execute(self):
        """2.7: upload_and_run of a single RTS returns, and status still reads."""
        dos = self.adapter.dos
        values = {}
        for dev in self.devices():
            before = dos.read_memory(dev, RAM_PROBE, 1)
            dos.upload_and_run(dev, RAM_PROBE, RTS)
            status = dos.status(dev)
            dos.write_memory(dev, RAM_PROBE, before)
            values[str(dev)] = str(status)
        return values

    def safety(self):
        """2.8: every refused operation raises SafetyRefused and sends no bulk command."""
        dev = self.devices()[0]
        dos, iec = self.adapter.dos, self.adapter.iec
        cases = [(f"command {cmd[:3]!r}", dos.command, (dev, cmd)) for cmd in REFUSED_COMMANDS]
        cases += [(f"open {sa} {name!r}", iec.open, (dev, sa, name)) for sa, name in REFUSED_OPENS]
        cases += [
            ("open sa 1", iec.open, (dev, 1, b"XUMER")),
            ("listen sa 1", iec.listen, (dev, 1)),
            ("atn open sa 1", iec.atn, (bytes([IEC["listen"] + dev, IEC["open"] + 1]),)),
            ("job queue write", dos.write_memory, (dev, 0x0000, b"\x00")),
        ]
        refused = []
        for name, func, args in cases:
            before = self.counting.counter["bulk_out"]
            try:
                func(*args)
            except SafetyRefused:
                pass
            else:
                raise StepFailed(f"{name} was not refused")
            if self.counting.counter["bulk_out"] != before:
                raise StepFailed(f"{name}: a bulk command was sent before the refusal")
            refused.append(name)
        return {"refused": refused}

    def write_protect(self):
        """2.9: write_protected() for each drive, with the register and bit read."""
        values = {}
        for dev in self.devices():
            addr, bit = self.adapter.dos.write_protect_register(dev)
            values[str(dev)] = {
                "protected": self.adapter.dos.write_protected(dev),
                "register": f"0x{addr:04x}",
                "bit": bit,
            }
        return values

    def timing(self):
        """2.10: an active trace of a status read is within the adapter obligations."""
        values = {}
        for dev in self.devices():
            with self.adapter.traced() as log:
                self.adapter.dos.status(dev)
            analysis = iectiming.analyse(log.ops, ["talk", "read", "untalk"])
            values[str(dev)] = analysis.report()
            if not analysis.ok or not analysis.bytes:
                raise StepFailed(f"device {dev}: outside the adapter obligations", values)
        return values

    def loopback(self):
        """2.11: selftest on the powered bus; release_time of every line within R."""
        test = Selftest(
            self.adapter,
            self.clock,
            no_reset=self.config.no_reset,
            require_powered=True,
            progress=self.progress,
        )
        ok = test.run()
        values = {check.name: {"result": check.result, **check.values} for check in test.checks}
        if not ok:
            raise selftest_failed(values)
        return values

    def d64(self):
        """2.12: a 1541 or 1571 disk read twice is identical, error info consistent."""
        info = next((i for i in self.found if i.model in ("1541", "1571")), None)
        if info is None:
            return Skipped("no 1541 or 1571 on the bus")
        reads = []
        for _ in range(2):
            meter, update = self._meter(f"{info.device}: d64", "sector")
            with meter:
                reads.append(self.adapter.dos.read_d64(info.device, progress=update))
        first, second = reads[0], reads[1]
        clean = (first.errors == SectorError.OK) & (second.errors == SectorError.OK)
        sectors = [np.frombuffer(read.data, np.uint8).reshape(-1, SECTOR_BYTES) for read in reads]
        differ = np.flatnonzero(clean & (sectors[0] != sectors[1]).any(axis=1))
        locations = d64_locations()
        errors = [
            {
                "track": int(locations[i][0]),
                "sector": int(locations[i][1]),
                "codes": [dos_code(first.errors[i]), dos_code(second.errors[i])],
            }
            for i in np.flatnonzero(~clean)
        ]
        values = {
            "device": info.device,
            "bytes": len(first.data),
            "sha256": hashlib.sha256(first.data).hexdigest(),
            "clean_sectors": int(clean.sum()),
            "error_sectors": errors,
        }
        unstable, bus = [], []
        for i in differ:
            track, sector = (int(v) for v in locations[i])
            transfers, status = self.adapter.dos.buffer_transfers(info.device, track, sector)
            where = {"track": track, "sector": sector, "status": str(status)}
            if transfers[0] == transfers[1]:
                positions = np.flatnonzero(sectors[0][i] != sectors[1][i])
                unstable.append({**where, "positions": positions.tolist()})
            else:
                bus.append(where)
        values["unstable_sectors"] = unstable
        if bus:
            raise StepFailed(
                f"device {info.device}: one buffer transferred twice differs: {bus[:8]}"
            )
        return values

    def steps(self):
        """(name, function) in checklist order."""
        return [
            ("2.0 stage 1 record", self.prerequisite),
            ("2.0a bus powered", self.powered),
            ("2.1 bus reset", self.bus_reset),
            ("2.2 drives", self.find_drives),
            ("2.3 status", self.power_on_status),
            ("2.4 directory and file", self.directory_and_file),
            ("2.5 sector", self.header_sector),
            ("2.6 memory", self.memory),
            ("2.7 execute", self.execute),
            ("2.8 safety", self.safety),
            ("2.9 write protect", self.write_protect),
            ("2.10 IEC timing", self.timing),
            ("2.11 loopback and release times", self.loopback),
            ("2.12 read_d64", self.d64),
        ]

    def run(self):
        """Every step until one fails, on one adapter session; it is closed at the end."""
        try:
            return super().run()
        finally:
            if self.adapter is not None:
                self.adapter.close()
                self.adapter = None
