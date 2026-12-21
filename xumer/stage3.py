"""`xumer verify --stage 3`: the transports per drive model (docs/spec/verification.md)."""

import dataclasses
import pathlib

import numpy as np

from xumer import capture, stream
from xumer.constants import EP_IN, Lines, Op
from xumer.dos import sectors_per_track
from xumer.drivecode import DriveCode
from xumer.errors import DriveError, NotSupported, ProtocolError, XumerError, XumerTimeout
from xumer.monitor import OP_J, Monitor, StreamRun
from xumer.spec import SPEC
from xumer.stage2 import Stage2, Stage2Config
from xumer.verify import NotRun, Skipped, StepFailed

BLOCK_ADDRESS = 0xC000
RATE_FLOOR = 0.8
DRIVE_BOUND = {
    ("xb", 1): (14925, 19231),
    ("srq", 1): (25000, 24096),
    ("srq", 2): (50000, 40000),
}
STOP_PAUSE_S = 0.1
FIRST_READ = 4096
STOP_REVOLUTIONS = 5
STOP_BYTES = 10527 * (STOP_REVOLUTIONS + 2)
STREAM_TRACK = 18
PROBE_BYTES = 64
PROBE_TIMEOUT_S = 0.5
DRIVE_STREAM = SPEC["drive"]["stream"]


@dataclasses.dataclass
class Stage3Config(Stage2Config):
    """What stage 3 needs: stage 2's, the drive code directory and the transfer plan."""

    drive_code: pathlib.Path | None = None
    blocks: int = 100
    block_bytes: int = 0x2000
    lengths: tuple = tuple(range(1, 4097))
    revolutions: tuple = (1, 5)
    ids: int = 10


class Stage3(Stage2):
    """Stage 3: XB, SRQ and the capture stream on the drives that serve them."""

    number = 3
    first_bus_step = "3.0c drives"

    def __init__(self, config, backend, clock, *, report=None, progress=True):
        super().__init__(config, backend, clock, report=report, progress=progress)
        self.code = None
        self.streams = 0

    def find_drives(self):
        """3.0c: the drives found as 2.2 does, after a reset by state, so each gives its 73 text."""
        self.settled_reset("3.0c drives")
        return super().find_drives()

    def drive_code(self):
        """3.0b: the drive code directory matches its manifest."""
        if self.config.drive_code is None:
            raise StepFailed("stage 3 needs --drive-code DIR (nybulah drivecode --out DIR)")
        self.code = DriveCode.load(self.config.drive_code)
        return {p.file: {"model": p.model, "purpose": p.purpose} for p in self.code.programs}

    def _session(self, info, body):
        """body(monitor) in a monitor session on one drive, recovering the drive on failure."""
        monitor = Monitor(self.adapter, self.code, info.device, info.model)
        try:
            monitor.start()
            values = body(monitor)
            monitor.stop()
        except NotSupported:
            raise
        except XumerError as err:
            try:
                self.adapter.abort()
                if not self.config.planned_resets_only:
                    self.settled_reset(f"device {info.device} recovery")
                    self.adapter.dos.status(info.device)
            except XumerError:
                pass
            raise StepFailed(f"device {info.device}: {err}") from err
        values["retries"] = monitor.retries
        return values

    def _per_drive(self, models, body, what):
        """body(info) for each drive of the models; NotRun when no drive had a model."""
        drives = [info for info in self.found if info.model in models]
        if not drives:
            return Skipped(f"no {what} on the bus")
        values, not_run = {}, []
        for info in drives:
            try:
                values[str(info.device)] = body(info)
            except NotSupported as err:
                not_run.append(info.device)
                values[str(info.device)] = {"not_run": str(err)}
        if len(not_run) == len(drives):
            return NotRun(f"no drive code model for {what}", values)
        return values

    def _blocks(self, monitor):
        """W then R of block_bytes blocks at BLOCK_ADDRESS; (W rate, R rate, the R bytes)."""
        n, rng = self.config.block_bytes, np.random.default_rng(monitor.dev)
        spent, first = [0.0, 0.0], None
        meter, update = self._meter(f"{monitor.dev}: blocks at {monitor.mhz} MHz", "block")
        with meter:
            for k in range(self.config.blocks):
                block = rng.integers(0, 256, n, dtype=np.uint8).tobytes()
                start = self.clock.monotonic()
                monitor.write(BLOCK_ADDRESS, block)
                spent[0] += self.clock.monotonic() - start
                start = self.clock.monotonic()
                back = monitor.read(BLOCK_ADDRESS, n)
                spent[1] += self.clock.monotonic() - start
                first = back if first is None else first
                if back != first:
                    raise StepFailed(f"device {monitor.dev}: R of block {k} differs from the first")
                update(k + 1, self.config.blocks)
        total = n * self.config.blocks
        return total / max(spent[0], 1e-9), total / max(spent[1], 1e-9), first

    def _lengths(self, monitor, rom):
        """Each length once across bank boundaries: R for odd lengths, W for even ones."""
        rng = np.random.default_rng(monitor.dev + 1)
        meter, update = self._meter(f"{monitor.dev}: lengths", "transfer")
        with meter:
            for count, n in enumerate(self.config.lengths, 1):
                offset = n * 7 % 64
                if n % 2:
                    got = monitor.read(BLOCK_ADDRESS + offset, n)
                    if offset + n <= len(rom) and got != rom[offset : offset + n]:
                        raise StepFailed(f"device {monitor.dev}: R of {n} bytes differs")
                else:
                    monitor.write(
                        BLOCK_ADDRESS + offset, rng.integers(0, 256, n, np.uint8).tobytes()
                    )
                update(count, len(self.config.lengths))

    def _transfers(self, monitor):
        """3.1/3.2 at the monitor's clock: blocks each way, rate floors, every length."""
        w_rate, r_rate, first = self._blocks(monitor)
        self._lengths(monitor, first)
        floor_r, floor_w = (RATE_FLOOR * r for r in DRIVE_BOUND[(monitor.transport, monitor.mhz)])
        values = {
            "mhz": monitor.mhz,
            "write_bytes_per_s": round(w_rate),
            "read_bytes_per_s": round(r_rate),
            "floors": [round(floor_w), round(floor_r)],
            "read_sha": first[:64].hex(),
        }
        if w_rate < floor_w or r_rate < floor_r:
            raise StepFailed(f"device {monitor.dev}: under the rate floors: {values}")
        return values, first

    def _confirm(self, dev, first):
        """A memory-read of the block address range gives the R bytes."""
        dos_bytes = self.adapter.dos.read_memory(dev, BLOCK_ADDRESS, len(first))
        if dos_bytes != first:
            raise StepFailed(f"device {dev}: R of 0x{BLOCK_ADDRESS:04x} differs from memory-read")

    def xb(self):
        """3.1: XB on each 1541."""

        def body(info):
            result = {}

            def run(monitor):
                result["values"], result["first"] = self._transfers(monitor)
                return {}

            self._session(info, run)
            self._confirm(info.device, result["first"])
            return result["values"]

        return self._per_drive({"1541"}, body, "1541")

    def srq(self):
        """3.2: SRQ on each 1571 at 1 and 2 MHz and each 1581; DOS drives still answer status."""

        def body(info):
            result = {"clocks": {}}

            def run(monitor):
                for mhz in (1, 2) if info.model == "1571" else (2,):
                    monitor.set_clock(mhz)
                    result["clocks"][str(mhz)], result["first"] = self._transfers(monitor)
                return {}

            self._session(info, run)
            self._confirm(info.device, result["first"])
            return result["clocks"]

        values = self._per_drive({"1571", "1581"}, body, "1571 or 1581")
        if isinstance(values, dict):
            values["status"] = {str(d): str(self.adapter.dos.status(d)) for d in self.devices()}
        return values

    @staticmethod
    def _stream_checks(run, what):
        """Terminal done, drive end done, START first; StepFailed otherwise."""
        result = run.result
        if result is None or run.error is not None:
            raise StepFailed(f"{what}: {run.error}")
        if result.status != "done" or result.drive_end != "done" or run.response[0] != 0x40:
            raise StepFailed(f"{what}: ended {result.status}/{result.drive_end}, A={run.response}")
        if not result.meta_values.size or result.meta_values[0] != DRIVE_STREAM["meta_start"]:
            raise StepFailed(f"{what}: START is not first")

    def stream_1571(self):
        """3.3: streams of track 18 on each 1571: indexes, sectors and their DOS reads."""

        def body(info):
            dos = self.adapter.dos
            dos.read_sector(info.device, STREAM_TRACK, 0)
            runs, state = {}, {}

            def run(monitor):
                state["before"] = monitor.snapshot()
                for revolutions in self.config.revolutions:
                    runs[revolutions] = monitor.stream_1571(revolutions, STREAM_TRACK)
                    state[f"after {revolutions}"] = monitor.snapshot()
                return {}

            self._session(info, run)
            values = {"state": state}
            try:
                for revolutions, done in runs.items():
                    what = f"device {info.device}: {revolutions} revolution(s)"
                    self._stream_checks(done, what)
                    track = self._check_track(info.device, done.result, revolutions)
                    values[str(revolutions)] = track
            except StepFailed as err:
                raise StepFailed(str(err), {str(info.device): values}) from err
            except DriveError as err:
                what = f"device {info.device}: {err}"
                raise StepFailed(what, {str(info.device): values}) from err
            return values

        return self._per_drive({"1571"}, body, "1571")

    def _check_track(self, dev, result, revolutions):
        """INDEX count and GCR sectors against read_sector."""
        track = capture.decode_1571(result)
        what = f"device {dev}: {revolutions} revolution(s)"
        if track.indexes != revolutions + 1 or track.unparsed:
            raise StepFailed(f"{what}: {track.indexes} INDEX, unparsed at {track.unparsed[:4]}")
        wanted = {(STREAM_TRACK, s) for s in range(sectors_per_track(STREAM_TRACK))}
        if set(track.sectors) != wanted:
            raise StepFailed(f"{what}: sectors {sorted(wanted - set(track.sectors))} missing")
        for (t, s), data in sorted(track.sectors.items()):
            if self.adapter.dos.read_sector(dev, t, s) != data:
                raise StepFailed(f"{what}: {t}/{s} differs from read_sector")
        return {
            "bytes": int(result.payload_count),
            "indexes": track.indexes,
            "sectors": len(track.sectors),
            "headers": track.headers,
        }

    def stream_1581(self):
        """3.4: a Read Address stream on each 1581: done/done, records frame their data."""

        def body(info):
            runs = []

            def run(monitor):
                runs.append(monitor.stream_1581(self.config.ids))
                return {}

            self._session(info, run)
            done = runs[0]
            self._stream_checks(done, f"device {info.device}")
            try:
                records = capture.decode_1581(done.result)
            except ProtocolError as err:
                raise StepFailed(f"device {info.device}: {err}") from err
            if len(records.records) != self.config.ids:
                raise StepFailed(f"device {info.device}: {len(records.records)} records")
            return {
                "records": len(records.records),
                "indexes": records.indexes,
                "entries": done.response[1],
            }

        return self._per_drive({"1581"}, body, "1581")

    def _paused(self, monitor, entry, max_bytes):
        """J the stream, read one transfer, stop draining for a while, then drain."""
        adapter = self.adapter
        monitor.send_command(entry, 0, OP_J)
        in_len = stream.in_len_for(max_bytes)
        pending = adapter.send(Op.srq_stream, flags=1, in_len=in_len, timeout=2.0)
        first = adapter.handle.bulk_in(EP_IN, FIRST_READ, adapter.left(pending))
        self.clock.sleep(STOP_PAUSE_S)
        remaining = in_len - len(first) if len(first) == FIRST_READ else 0
        data, status = adapter.receive_queued(pending, remaining, prefix=first)
        result = stream.parse(data)
        return StreamRun(result, f"status {status.name}", tuple(monitor.response()))

    def stream_stop(self):
        """3.5: a stream the host stops draining ends overrun; the drive returns to DOS."""
        info = next((i for i in self.found if i.model in ("1571", "1581")), None)
        if info is None:
            return Skipped("no 1571 or 1581 on the bus")
        runs = []

        def run(monitor):
            def pause(entry):
                return self._paused(monitor, entry, STOP_BYTES)

            if info.model == "1571":
                runs.append(monitor.stream_1571(STOP_REVOLUTIONS, STREAM_TRACK, run=pause))
            else:
                runs.append(monitor.stream_1581(self.config.ids, run=pause))
            return {}

        try:
            self._session(info, run)
        except NotSupported as err:
            return NotRun(f"no drive code model: {err}")
        done = runs[0]
        status = self.adapter.dos.status(info.device)
        values = {
            "device": info.device,
            "terminal": done.result.status,
            "response": list(done.response),
            "status": str(status),
            "second_adapter": "not attached",
        }
        if done.result.status != "overrun":
            raise StepFailed(f"the stopped stream ended {done.result.status}: {values}")
        return values

    def timeouts(self):
        """3.6: a transfer with no drive code running times out with the lines released."""
        info = self.found[0]
        adapter = self.adapter
        link = (
            adapter.xb() if info.model == "1541" else adapter.srq(2 if info.model == "1581" else 1)
        )
        try:
            link.read(PROBE_BYTES, timeout=PROBE_TIMEOUT_S)
        except XumerTimeout:
            pass
        else:
            raise StepFailed(f"device {info.device}: a read with no drive code did not time out")
        lines = adapter.lines()
        status = adapter.dos.status(info.device)
        if lines & (Lines.ATN | Lines.CLK | Lines.DATA | Lines.SRQ):
            raise StepFailed(f"lines {lines!r} after the timeout")
        return {"device": info.device, "lines": int(lines), "status": str(status)}

    def steps(self):
        """(name, function) in checklist order."""
        return [
            ("3.0 stage 2 record", self.prerequisite),
            ("3.0a bus powered", self.powered),
            ("3.0b drive code", self.drive_code),
            ("3.0c drives", self.find_drives),
            ("3.1 XB (1541)", self.xb),
            ("3.2 SRQ (1571, 1581)", self.srq),
            ("3.3 stream (1571)", self.stream_1571),
            ("3.4 stream (1581)", self.stream_1581),
            ("3.5 stream stop", self.stream_stop),
            ("3.6 timeouts", self.timeouts),
        ]
