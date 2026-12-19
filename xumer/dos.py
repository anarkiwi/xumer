"""DOS helpers over standard IEC (docs/spec/host-api.md#dos-helpers)."""

import contextlib
import dataclasses
import hashlib
import re
import struct
import typing

import numpy as np

from xumer import safety
from xumer.constants import HOST
from xumer.spec import SPEC
from xumer.errors import DeviceNotPresent, DriveError, NotSupported, SafetyRefused

COMMAND_CHANNEL = 15
LOAD_SA = 0
BUFFER_SA = 2
SECTOR_BYTES = 256
MEMORY_END = 0x10000
MR_CHUNK = 255
MW_CHUNK = 32
STATUS_MAX = 256
READ_CHUNK = 2048
ERROR_MIN = 20
D64_ERROR_MAX = 29
D64_ERROR_BASE = 18
D64_NO_ERROR = 1
D64_SECTORS = 683
D64_TRACKS = 35
PAGE = 256
DOS_TIMEOUT_S = HOST["dos_command_timeout_s"]
STATUS = re.compile(rb"^\s*(\d+)\s*,\s*([^,]*?)\s*,\s*(\d+)\s*,\s*(\d+)")
MODEL = re.compile(r"(15[478]1)")
DIRECTORY_PAD = b"\xa0"
IO_RULES = {
    "1541": lambda a: (a < 0x8000) & ((a & 0x1800) != 0),
    "1571": lambda a: (a >= 0x0800) & (a < 0x8000),
    "1581": lambda a: (a >= 0x2000) & (a < 0x8000),
}
RAM_END = {"1541": 0x0800, "1571": 0x0800, "1581": 0x2000}
WRITE_PROTECT = {"1541": (0x1C00, 4), "1571": (0x1C00, 4), "1581": (0x4001, 6)}


class Rom(typing.NamedTuple):
    """A known drive ROM: the top size bytes ending at 0xFFFF and the model it identifies."""

    size: int
    base: int
    sha256: str
    model: str


def drive_roms():
    """The [drive_roms] digests of the spec: name to Rom."""
    return {
        name: Rom(entry["size"], entry["base"], entry["sha256"], entry["model"])
        for name, entry in SPEC["drive_roms"].items()
        if isinstance(entry, dict)
    }


def sectors_per_track(track):
    """Sectors on a 1541/1571 single-sided track."""
    return 21 if track <= 17 else 19 if track <= 24 else 18 if track <= 30 else 17


@dataclasses.dataclass(frozen=True)
class DosStatus:
    """A DOS status: code, text, track, sector."""

    code: int
    text: str
    track: int = 0
    sector: int = 0

    @property
    def ok(self):
        """Codes below 20 are not errors."""
        return self.code < ERROR_MIN

    def error(self):
        """The DriveError for this status."""
        return DriveError(self.code, self.text, self.track, self.sector)

    def __str__(self):
        return f"{self.code:02d}, {self.text},{self.track:02d},{self.sector:02d}"


def parse_status(raw):
    """A DosStatus from the error channel's text."""
    match = STATUS.match(bytes(raw))
    if match is None:
        raise DriveError(-1, f"unreadable status {bytes(raw)!r}")
    code, text, track, sector = match.groups()
    return DosStatus(int(code), text.decode("ascii", "replace"), int(track), int(sector))


@dataclasses.dataclass(frozen=True)
class DriveInfo:
    """A drive found by drives()."""

    device: int
    status: DosStatus
    rom: str | None
    sha256: str | None
    model: str | None


@dataclasses.dataclass(frozen=True)
class DirEntry:
    """One directory entry."""

    blocks: int
    name: bytes
    type: str
    closed: bool
    locked: bool


@dataclasses.dataclass(frozen=True)
class Directory:
    """A parsed `$` listing."""

    header: bytes
    id: bytes
    entries: list
    blocks_free: int


@dataclasses.dataclass(frozen=True)
class D64Result:
    """A D64 image and, with error_info, one DOS error-info byte per sector."""

    data: bytes
    errors: np.ndarray | None
    error_sectors: list


def basic_lines(program):
    """(line number, text) of a BASIC program after its load address."""
    out, pos = [], 2
    while pos + 4 <= len(program):
        link, number = struct.unpack_from("<HH", program, pos)
        if link == 0:
            break
        end = program.find(b"\x00", pos + 4)
        end = len(program) if end < 0 else end
        out.append((number, program[pos + 4 : end]))
        pos = end + 1
    return out


def parse_directory(program):
    """A Directory from the `$` program."""
    lines = basic_lines(bytes(program))
    if not lines:
        raise DriveError(-1, "empty directory listing")
    header_text = lines[0][1]
    quoted = re.search(rb'"([^"]*)"\s*(\S*)', header_text)
    header = quoted.group(1).rstrip(DIRECTORY_PAD + b" ") if quoted else b""
    disk_id = quoted.group(2)[:2] if quoted else b""
    entries, free = [], 0
    for number, text in lines[1:]:
        match = re.search(rb'"([^"]*)"\s*(\*?)(\w+)(<?)', text)
        if match is None:
            free = number
            continue
        entries.append(
            DirEntry(
                number,
                match.group(1),
                match.group(3).decode("ascii", "replace"),
                not match.group(2),
                bool(match.group(4)),
            )
        )
    return Directory(header, disk_id, entries, free)


def io_refused(model, addr, length):
    """Whether [addr, addr + length) touches the model's I/O space (unknown: any model's)."""
    span = np.arange(addr, addr + length, dtype=np.int64)
    rules = [IO_RULES[model]] if model in IO_RULES else list(IO_RULES.values())
    return bool(any(rule(span).any() for rule in rules))


class Dos:
    """DOS helpers on an adapter's Iec."""

    def __init__(self, adapter, roms=None):
        self.adapter = adapter
        self.roms = roms
        self.models = {}
        self.pages = {}
        self._cache = {}

    @property
    def iec(self):
        """The adapter's Iec."""
        return self.adapter.iec

    def _roms(self):
        if self.roms is None:
            self.roms = drive_roms()
        return self.roms

    def _read_channel(self, dev, sa, limit, timeout, progress=None):
        self.iec.talk(dev, sa, timeout=timeout)
        out = bytearray()
        eoi = False
        while not eoi and len(out) < limit:
            data, eoi = self.iec.read(min(READ_CHUNK, limit - len(out)), timeout=timeout)
            out += data
            if progress is not None:
                progress(len(out), None)
            if not data:
                break
        self.iec.untalk(timeout=timeout)
        return bytes(out)

    def _send(self, dev, cmd, timeout, allow_disk_write=False, confirm=False):
        self.iec.listen(dev, COMMAND_CHANNEL, timeout=timeout)
        self.iec.write(cmd, allow_disk_write=allow_disk_write, confirm=confirm, timeout=timeout)
        self.iec.unlisten(timeout=timeout)

    def status(self, dev, *, timeout=None):
        """Read the error channel to EOI."""
        timeout = timeout or DOS_TIMEOUT_S
        return parse_status(self._read_channel(dev, COMMAND_CHANNEL, STATUS_MAX, timeout))

    def _succeeded(self, dev, timeout):
        status = self.status(dev, timeout=timeout)
        if not status.ok:
            raise status.error()
        return status

    def command(self, dev, cmd, *, allow_disk_write=False, confirm=False, timeout=None):
        """Send a command-channel string and return the status; DriveError on 20 and up."""
        cmd = safety.as_bytes(cmd)
        safety.check(safety.disk_command(cmd), allow_disk_write, confirm)
        timeout = timeout or DOS_TIMEOUT_S
        self._send(dev, cmd, timeout, allow_disk_write, confirm)
        return self._succeeded(dev, timeout)

    def _memory_read(self, dev, addr, count, timeout):
        self._send(dev, b"M-R" + struct.pack("<HB", addr, count), timeout)
        return self._read_channel(dev, COMMAND_CHANNEL, count, timeout)

    def read_memory(  # pylint: disable=too-many-arguments
        self, dev, addr, length, *, allow_io=False, progress=None, timeout=None
    ):
        """Memory-read in chunks; ranges in the drive's I/O space need allow_io."""
        if addr < 0 or length < 0 or addr + length > MEMORY_END:
            raise ValueError("range outside 0x0000-0xFFFF")
        if not allow_io and io_refused(self.models.get(dev), addr, length):
            raise SafetyRefused(f"0x{addr:04x}+{length} touches I/O; needs allow_io=True")
        timeout = timeout or DOS_TIMEOUT_S
        out = bytearray()
        while len(out) < length:
            count = min(MR_CHUNK, length - len(out))
            out += self._memory_read(dev, addr + len(out), count, timeout)[:count]
            if progress is not None:
                progress(len(out), length)
        return bytes(out)

    def write_memory(  # pylint: disable=too-many-arguments
        self,
        dev,
        addr,
        data,
        *,
        allow_io=False,
        allow_disk_write=False,
        confirm=False,
        timeout=None,
    ):
        """Memory-write in chunks: RAM only without allow_io; the job queue needs both flags."""
        data = bytes(data)
        if addr < 0 or addr + len(data) > MEMORY_END:
            raise ValueError("range outside 0x0000-0xFFFF")
        ram_end = RAM_END.get(self.models.get(dev), min(RAM_END.values()))
        if not allow_io and addr + len(data) > ram_end:
            raise SafetyRefused(f"0x{addr:04x}+{len(data)} is not drive RAM; needs allow_io=True")
        queue = safety.touches_job_queue(addr, len(data))
        safety.check("writes to the job queue" if queue else None, allow_disk_write, confirm)
        timeout = timeout or DOS_TIMEOUT_S
        for start in range(0, len(data), MW_CHUNK):
            chunk = data[start : start + MW_CHUNK]
            cmd = b"M-W" + struct.pack("<HB", addr + start, len(chunk)) + chunk
            self._send(dev, cmd, timeout, allow_disk_write, confirm)

    def execute(self, dev, addr, *, timeout=None):
        """Memory-execute at addr."""
        self._send(dev, b"M-E" + struct.pack("<H", addr), timeout or DOS_TIMEOUT_S)

    def upload_and_run(self, dev, addr, code, *, entry=None, timeout=None):
        """write_memory of code at addr, then execute at entry (default addr)."""
        self.write_memory(dev, addr, code, timeout=timeout)
        self.execute(dev, addr if entry is None else entry, timeout=timeout)

    def write_protect_register(self, dev):
        """(address, bit) of the model's write-protect sense; 0 there means protected."""
        model = self.models.get(dev)
        if model not in WRITE_PROTECT:
            raise NotSupported(f"device {dev}: model unknown; run drives() first")
        return WRITE_PROTECT[model]

    def write_protected(self, dev, *, timeout=None):
        """Whether the disk in dev is write protected (a one-byte memory-read)."""
        addr, bit = self.write_protect_register(dev)
        value = self.read_memory(dev, addr, 1, allow_io=True, timeout=timeout)[0]
        return not value >> bit & 1

    def ensure_writable(self, dev):
        """DriveError(26) when the disk is write protected."""
        if self.write_protected(dev):
            raise DriveError(26, "WRITE PROTECT ON")

    def _identify(self, dev, progress, timeout):
        """(matched ROM name or None, SHA-256 by candidate size)."""
        last = self.read_memory(dev, MEMORY_END - PAGE, PAGE, timeout=timeout)
        self.pages[dev] = last
        key = (dev, hashlib.sha256(last).hexdigest())
        if key in self._cache:
            return self._cache[key]
        data, name, digests = last, None, {}
        for candidate, rom in sorted(self._roms().items(), key=lambda item: item[1].size):
            if rom.size > len(data):
                more = rom.size - len(data)
                data = (
                    self.read_memory(
                        dev, MEMORY_END - rom.size, more, timeout=timeout, progress=progress
                    )
                    + data
                )
            digests[rom.size] = hashlib.sha256(data[-rom.size :]).hexdigest()
            if digests[rom.size] == rom.sha256:
                name = candidate
                break
        self._cache[key] = (name, digests)
        return self._cache[key]

    def _model(self, rom, status, digests):
        """(model, SHA-256): the matched entry's, else the 73 text's at that model's ROM size."""
        roms = self._roms()
        if rom is not None:
            return roms[rom].model, roms[rom].sha256
        match = MODEL.search(status.text)
        model = match.group(1) if match else None
        sizes = [entry.size for entry in roms.values() if entry.model == model]
        size = sizes[0] if sizes and sizes[0] in digests else max(digests, default=None)
        return model, digests.get(size)

    def drives(self, devices=range(8, 31), *, hash_rom=True, progress=None, timeout=None):
        """Present devices, each with its status, ROM name, SHA-256 and model."""
        found = []
        for dev in devices:
            try:
                status = self.status(dev, timeout=timeout)
            except DeviceNotPresent:
                continue
            rom, digests = self._identify(dev, progress, timeout) if hash_rom else (None, {})
            model, digest = self._model(rom, status, digests)
            if model is not None:
                self.models[dev] = model
            found.append(DriveInfo(dev, status, rom, digest, model))
        return found

    def directory(self, dev, *, timeout=None):
        """Load `$` on secondary 0 and parse it."""
        timeout = timeout or DOS_TIMEOUT_S
        self.iec.open(dev, LOAD_SA, b"$", timeout=timeout)
        try:
            program = self._read_channel(dev, LOAD_SA, MEMORY_END, timeout)
        finally:
            self.iec.close(dev, LOAD_SA, timeout=timeout)
        return parse_directory(program)

    def read_file(self, dev, name, *, progress=None, timeout=None):
        """A file's bytes (load address included), read on secondary 0."""
        timeout = timeout or DOS_TIMEOUT_S
        self.iec.open(dev, LOAD_SA, safety.as_bytes(name), timeout=timeout)
        try:
            self._succeeded(dev, timeout)
            return self._read_channel(dev, LOAD_SA, MEMORY_END * 16, timeout, progress)
        finally:
            self.iec.close(dev, LOAD_SA, timeout=timeout)

    def _block(self, dev, track, sector, timeout):
        self._send(dev, f"U1:{BUFFER_SA} 0 {track} {sector}".encode("ascii"), timeout)
        status = self.status(dev, timeout=timeout)
        data = self._read_channel(dev, BUFFER_SA, SECTOR_BYTES, timeout)
        return data, status

    @contextlib.contextmanager
    def _buffer(self, dev, timeout):
        self.iec.open(dev, BUFFER_SA, b"#", timeout=timeout)
        try:
            yield
        finally:
            self.iec.close(dev, BUFFER_SA, timeout=timeout)

    def read_sector(self, dev, track, sector, *, timeout=None):
        """One 256-byte sector through a `#` buffer and the block-read user command."""
        timeout = timeout or DOS_TIMEOUT_S
        with self._buffer(dev, timeout):
            data, status = self._block(dev, track, sector, timeout)
        if not status.ok:
            raise status.error()
        return data

    def read_d64(self, dev, *, progress=None, error_info=True, timeout=None):
        """A 35-track image of a 1541 or 1571 disk, with the per-sector error info."""
        if self.models.get(dev) == "1581":
            raise NotSupported("read_d64 reads 1541 and 1571 disks only")
        timeout = timeout or DOS_TIMEOUT_S
        data = bytearray()
        errors = np.full(D64_SECTORS, D64_NO_ERROR, dtype=np.uint8)
        bad = []
        with self._buffer(dev, timeout):
            for track in range(1, D64_TRACKS + 1):
                for sector in range(sectors_per_track(track)):
                    block, status = self._block(dev, track, sector, timeout)
                    if not status.ok:
                        if status.code > D64_ERROR_MAX:
                            raise status.error()
                        errors[len(data) // SECTOR_BYTES] = status.code - D64_ERROR_BASE
                        bad.append((track, sector, status.code))
                    data += block.ljust(SECTOR_BYTES, b"\x00")[:SECTOR_BYTES]
                    if progress is not None:
                        progress(len(data) // SECTOR_BYTES, D64_SECTORS)
        return D64Result(bytes(data), errors if error_info else None, bad)
