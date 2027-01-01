"""DOS helpers over standard IEC (docs/spec/host-api.md#dos-helpers)."""

import contextlib
import dataclasses
import hashlib
import re
import struct

import numpy as np
from retrochipmap import cbm1541, cbm1571, cbm1581
from vagrant_moses.images.d64 import D64, track_offsets, write_d64
from vagrant_moses.images.gcr import sectors_per_track
from vagrant_moses.images.sector import SectorError
from vagrant_moses.roms import DRIVE_ROMS

from xumer import safety
from xumer.constants import HOST, Caps, Lines, line_names
from xumer.errors import (
    DeviceNotPresent,
    DriveError,
    NotSupported,
    SafetyRefused,
    TransferError,
    XumerError,
    XumerTimeout,
)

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
D64_TRACKS = 35
D64_SECTORS = int(track_offsets(D64_TRACKS)[-1])
D64_ERRORS = {e.dos_code: e for e in SectorError if ERROR_MIN <= e.dos_code <= 29}
PAGE = 256
CR = 0x0D
SHORTEST_STATUS = len(b"00, OK,00,00")
MEMORY_TRIES = 3
DOS_TIMEOUT_S = HOST["dos_command_timeout_s"]
MEMORY_TIMEOUT_S = HOST["command_timeout_s"]
TALKER_RELEASE_S = 0.1
ROM_PREFIX = "dos"
STATUS = re.compile(rb"^\s*(\d+)\s*,\s*([^,]*?)\s*,\s*(\d+)\s*,\s*(\d+)")
MODEL = re.compile(r"(15[478]1)")
LOAD_BYTES = 2
LINE_LINK = 2
LINE_TEXT = 4
HEADER_LINE = 30
ENTRY_LINE = 32
NAME_FIELD = 16
ENTRY_TAIL = 1 + NAME_FIELD + 6
QUOTE = b'"'
SPLAT = b"*"
LOCK = b"<"
IO_RULES = {
    "1541": lambda a: (a < 0x8000) & ((a & 0x1800) != 0),
    "1571": lambda a: (a >= cbm1571.RAM_END) & (a < cbm1571.ROM_BASE),
    "1581": lambda a: (a >= cbm1581.RAM_END) & (a < cbm1581.ROM_BASE),
}
RAM_END = {"1541": cbm1541.RAM_END, "1571": cbm1571.RAM_END, "1581": cbm1581.RAM_END}
WRITE_PROTECT = {
    "1541": (cbm1541.VIA2_PB, cbm1541.VIA2_PB_WPRT.bit_length() - 1),
    "1571": (cbm1571.VIA2_PB, cbm1571.VIA2_PB_WPRT.bit_length() - 1),
    "1581": (cbm1581.CIA_PRB, cbm1581.CIA_PRB_WPRT.bit_length() - 1),
}


def drive_roms():
    """vagrant-moses's DRIVE_ROMS: name to Rom(filename, base, size, sha256, url)."""
    return DRIVE_ROMS


def in_page(addr, count):
    """count, cut so that [addr, addr + count) stays within addr's 256-byte page."""
    return min(count, PAGE - (addr & (PAGE - 1)))


def memory_chunk(addr, count):
    """in_page's count, never 12 or 13: DOS ends a command at a CR, and a reply of
    12 bytes and a CR could be the status a lost command leaves."""
    count = in_page(addr, count)
    return SHORTEST_STATUS - 1 if count in (SHORTEST_STATUS, CR) else count


def memory_read_chunk(addr, count):
    """A CR in the address high byte leaves DOS using the default M-R count of one."""
    return min(count, 1) if addr // PAGE == CR else memory_chunk(addr, count)


def memory_chunks(addr, length, limit):
    """(offset, size) of each memory_chunk of length bytes from addr, at most limit each."""
    start = 0
    while start < length:
        size = memory_chunk(addr + start, min(limit, length - start))
        yield start, size
        start += size


def rom_model(name):
    """The drive model a ROM name gives: dos1541 is a 1541."""
    return name.removeprefix(ROM_PREFIX)


def d64_locations():
    """(track, sector) of each sector of a 35-track image, in image order."""
    return [(t, s) for t in range(1, D64_TRACKS + 1) for s in range(sectors_per_track(t))]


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
    field: bytes = b""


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

    def to_image(self):
        """Serialize with the requested error table, including on clean reads."""
        image = D64(np.frombuffer(self.data, np.uint8), self.errors)
        return write_d64(image, errors=self.errors is not None)


def _line_number(program, pos):
    return struct.unpack_from("<H", program, pos + LINE_LINK)[0]


def _entry(program, pos):
    """The DirEntry of the 32-byte line at pos, or None when it is not an entry."""
    text = program[pos + LINE_TEXT : pos + ENTRY_LINE]
    lead = len(text) - len(text.lstrip(b" "))
    if lead >= len(text) or text[lead : lead + 1] != QUOTE:
        return None
    if len(text) < ENTRY_LINE - LINE_TEXT or lead + ENTRY_TAIL > len(text):
        raise DriveError(-1, f"directory entry at {pos} is cut short")
    field = text[lead + 1 : lead + 1 + NAME_FIELD]
    after = lead + 1 + NAME_FIELD
    quote = field.find(QUOTE)
    return DirEntry(
        _line_number(program, pos),
        field if quote < 0 else field[:quote],
        text[after + 2 : after + 5].decode("ascii", "replace"),
        text[after + 1 : after + 2] != SPLAT,
        text[after + 5 : after + 6] == LOCK,
        field,
    )


def parse_directory(program):
    """A Directory from the `$` program, by its fixed layout (host-api.md#directory-listing)."""
    program = bytes(program)
    pos = LOAD_BYTES
    if (
        len(program) < pos + HEADER_LINE
        or program[pos + LINE_TEXT + 1 : pos + LINE_TEXT + 2] != QUOTE
    ):
        raise DriveError(-1, "no directory header line")
    text = program[pos + LINE_TEXT : pos + HEADER_LINE]
    header = text[2 : 2 + NAME_FIELD].rstrip(b" ")
    disk_id = text[3 + NAME_FIELD + 1 : 3 + NAME_FIELD + 3]
    pos += HEADER_LINE
    entries = []
    while pos + LINE_TEXT <= len(program):
        entry = _entry(program, pos)
        if entry is None:
            return Directory(header, disk_id, entries, _line_number(program, pos))
        entries.append(entry)
        pos += ENTRY_LINE
    raise DriveError(-1, "directory listing has no closing line")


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
        self.talkers_cleared = 0

    @property
    def iec(self):
        """The adapter's Iec."""
        return self.adapter.iec

    def _roms(self):
        if self.roms is None:
            self.roms = drive_roms()
        return self.roms

    @staticmethod
    def _end_quietly(end, timeout):
        """UNTALK or UNLISTEN after a failed transfer, so no drive is left talking or listening."""
        try:
            end(timeout=timeout)
        except XumerError:
            pass

    def _read_channel(self, dev, sa, limit, timeout, progress=None):
        self.iec.talk(dev, sa, timeout=timeout)
        out = bytearray()
        eoi = False
        while not eoi and len(out) < limit:
            try:
                data, eoi = self.iec.read(min(READ_CHUNK, limit - len(out)), timeout=timeout)
            except XumerError as err:
                if not self._clear_talker(dev, timeout, str(err)):
                    self._end_quietly(self.iec.untalk, timeout)
                if isinstance(err, TransferError):
                    raise TransferError(str(err), bytes(out) + err.partial, err.status) from err
                raise
            out += data
            if progress is not None:
                progress(len(out), None)
            if not data:
                break
        self.iec.untalk(timeout=timeout)
        return bytes(out)

    def _send(self, dev, cmd, timeout, allow_disk_write=False, confirm=False):
        self.iec.listen(dev, COMMAND_CHANNEL, timeout=timeout)
        try:
            self.iec.write(cmd, allow_disk_write=allow_disk_write, confirm=confirm, timeout=timeout)
        except XumerError:
            self._end_quietly(self.iec.unlisten, timeout)
            raise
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
        """One memory-read, sent again while the reply is not count bytes and a CR.

        Any other reply (the drive's status) means the drive lost the command.
        """
        for _ in range(MEMORY_TRIES):
            reply = self._memory_read_once(dev, addr, count, timeout)
            if len(reply) == count + 1 and reply[-1] == CR:
                return reply[:count]
            values = {"command": f"M-R 0x{addr:04x}+{count}", "reply_bytes": len(reply)}
            self.adapter.notify("command lost", {"device": dev, **values})
        raise TransferError(
            f"device {dev}: M-R 0x{addr:04x}+{count}: reply of {len(reply)} bytes", reply
        )

    def _memory_read_once(self, dev, addr, count, timeout):
        """One memory-read's whole reply; a drive left holding CLK is cleared, and a failed
        read tried again."""
        for attempt in range(2):
            cleared = self.talkers_cleared
            try:
                self._send(dev, b"M-R" + struct.pack("<HB", addr, count), timeout)
                reply = self._read_channel(dev, COMMAND_CHANNEL, count + STATUS_MAX, timeout)
            except XumerError as err:
                if attempt or (
                    self.talkers_cleared == cleared
                    and not self._clear_talker(dev, timeout, str(err), addr)
                ):
                    raise
                continue
            self._clear_talker(dev, timeout, addr=addr)
            return reply
        return b""

    def _clear_talker(self, dev, timeout, error=None, addr=None):
        """A drive holding CLK: ATN and UNTALK, then a reset by state if a line stays held.

        Returns whether CLK was held (docs/spec/iec.md#jiffydos-detection).
        """
        adapter = self.adapter
        if not (adapter.raw and adapter.caps & Caps.raw):
            return False
        state = adapter.line_state()
        held = state.bus & ~state.outputs & (Lines.CLK | Lines.DATA)
        if not held & Lines.CLK:
            return False
        self._end_quietly(self.iec.untalk, timeout)
        values = {"device": dev, "held": line_names(held), "error": error}
        if addr is not None:
            values["address"] = f"0x{addr:04x}"
        try:
            adapter.wait_lines(Lines.CLK | Lines.DATA, Lines(0), timeout=TALKER_RELEASE_S)
            values["cleared_by"] = "UNTALK"
        except XumerTimeout:
            result = adapter.reset_bus()
            values["cleared_by"] = "reset by state"
            values["reset"] = {"attempts": result.attempts, "settle_s": result.settle_s}
        self.talkers_cleared += 1
        adapter.notify("talker recovered", values)
        return True

    def read_memory(  # pylint: disable=too-many-arguments
        self, dev, addr, length, *, allow_io=False, progress=None, timeout=None
    ):
        """Memory-read in chunks within one page each; I/O ranges need allow_io.

        DOS advances only the low byte of a memory-read's address, so a chunk
        never crosses a 256-byte page; nor is a count 12 or 13 (memory_chunk).
        """
        if addr < 0 or length < 0 or addr + length > MEMORY_END:
            raise ValueError("range outside 0x0000-0xFFFF")
        if not allow_io and io_refused(self.models.get(dev), addr, length):
            raise SafetyRefused(f"0x{addr:04x}+{length} touches I/O; needs allow_io=True")
        timeout = timeout or MEMORY_TIMEOUT_S
        out = bytearray()
        while len(out) < length:
            at = addr + len(out)
            count = memory_read_chunk(at, min(MR_CHUNK, length - len(out)))
            out += self._memory_read(dev, at, count, timeout)[:count]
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
        """Memory-write in chunks within one page each: RAM only without allow_io.

        The job queue needs both flags.
        """
        data = bytes(data)
        if addr < 0 or addr + len(data) > MEMORY_END:
            raise ValueError("range outside 0x0000-0xFFFF")
        ram_end = RAM_END.get(self.models.get(dev), min(RAM_END.values()))
        if not allow_io and addr + len(data) > ram_end:
            raise SafetyRefused(f"0x{addr:04x}+{len(data)} is not drive RAM; needs allow_io=True")
        queue = safety.touches_job_queue(addr, len(data))
        safety.check("writes to the job queue" if queue else None, allow_disk_write, confirm)
        timeout = timeout or MEMORY_TIMEOUT_S
        for start, size in memory_chunks(addr, len(data), MW_CHUNK):
            chunk = data[start : start + size]
            cmd = b"M-W" + struct.pack("<HB", addr + start, size) + chunk
            self._send(dev, cmd, timeout, allow_disk_write, confirm)

    def write_verified(self, dev, addr, data, *, timeout=None):
        """write_memory to RAM, then a read-back; a chunk that differs (its M-W lost)
        is written again, up to MEMORY_TRIES writes in all."""
        data = bytes(data)
        self.write_memory(dev, addr, data, timeout=timeout)
        for attempt in range(MEMORY_TRIES):
            back = self.read_memory(dev, addr, len(data), timeout=timeout)
            wrong = [
                (start, size)
                for start, size in memory_chunks(addr, len(data), MW_CHUNK)
                if back[start : start + size] != data[start : start + size]
            ]
            if not wrong:
                return
            if attempt == MEMORY_TRIES - 1:
                start, size = wrong[0]
                raise TransferError(
                    f"device {dev}: M-W 0x{addr + start:04x}+{size}: read back differs", back
                )
            for start, size in wrong:
                differs = sum(a != b for a, b in zip(back[start : start + size], data[start:]))
                values = {"command": f"M-W 0x{addr + start:04x}+{size}", "differs": differs}
                self.adapter.notify("command lost", {"device": dev, **values})
                self.write_memory(dev, addr + start, data[start : start + size], timeout=timeout)

    def execute(self, dev, addr, *, timeout=None):
        """Memory-execute at addr."""
        self._send(dev, b"M-E" + struct.pack("<H", addr), timeout or DOS_TIMEOUT_S)

    def upload_and_run(self, dev, addr, code, *, entry=None, timeout=None):
        """write_verified of code at addr, then execute at entry (default addr)."""
        self.write_verified(dev, addr, code, timeout=timeout)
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

    def _identify(self, dev, progress, timeout, model=None):
        """(matched ROM name or None, SHA-256 by candidate size).

        With model (the 73 text's, else the one found before), only its ROMs are candidates.
        """
        last = self.read_memory(dev, MEMORY_END - PAGE, PAGE, timeout=timeout)
        self.pages[dev] = last
        key = (dev, hashlib.sha256(last).hexdigest(), model)
        if key in self._cache:
            return self._cache[key]
        data, name, digests = last, None, {}
        roms = self._roms().items()
        if model is not None and any(rom_model(name) == model for name, _ in roms):
            roms = [(name, rom) for name, rom in roms if rom_model(name) == model]
        for candidate, rom in sorted(roms, key=lambda item: item[1].size):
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
            return rom_model(rom), roms[rom].sha256
        match = MODEL.search(status.text)
        model = match.group(1) if match else None
        sizes = [entry.size for name, entry in roms.items() if rom_model(name) == model]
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
            named = MODEL.search(status.text)
            named = named.group(1) if named else self.models.get(dev)
            rom, digests = self._identify(dev, progress, timeout, named) if hash_rom else (None, {})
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
            program = self._load(dev, MEMORY_END, timeout)
        finally:
            self.iec.close(dev, LOAD_SA, timeout=timeout)
        return parse_directory(program)

    def read_file(self, dev, name, *, progress=None, timeout=None):
        """A file's bytes (load address included), read on secondary 0."""
        timeout = timeout or DOS_TIMEOUT_S
        self.iec.open(dev, LOAD_SA, safety.as_bytes(name), timeout=timeout)
        try:
            self._succeeded(dev, timeout)
            return self._load(dev, MEMORY_END * 16, timeout, progress)
        finally:
            self.iec.close(dev, LOAD_SA, timeout=timeout)

    def _load(self, dev, limit, timeout, progress=None):
        """Read the load channel; when it fails before a byte, the drive's error status."""
        try:
            return self._read_channel(dev, LOAD_SA, limit, timeout, progress)
        except TransferError as err:
            if err.partial:
                raise
            status = self.status(dev, timeout=timeout)
            if not status.ok:
                raise status.error() from err
            raise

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

    def buffer_transfers(self, dev, track, sector, *, count=2, timeout=None):
        """Read a block into a `#` buffer once, then transfer that buffer count times.

        B-P sets the buffer pointer back to 0 between transfers; the disk is read
        once. Returns (the transfers, the block read's status).
        """
        timeout = timeout or DOS_TIMEOUT_S
        with self._buffer(dev, timeout):
            data, status = self._block(dev, track, sector, timeout)
            transfers = [data]
            for _ in range(count - 1):
                self._send(dev, f"B-P:{BUFFER_SA} 0".encode("ascii"), timeout)
                transfers.append(self._read_channel(dev, BUFFER_SA, SECTOR_BYTES, timeout))
        return transfers, status

    def read_d64(self, dev, *, progress=None, error_info=True, timeout=None):
        """A 35-track image of a 1541 or 1571 disk, with the per-sector error info."""
        if self.models.get(dev) == "1581":
            raise NotSupported("read_d64 reads 1541 and 1571 disks only")
        timeout = timeout or DOS_TIMEOUT_S
        data = bytearray()
        errors = np.full(D64_SECTORS, SectorError.OK, dtype=np.uint8)
        bad = []
        with self._buffer(dev, timeout):
            for track in range(1, D64_TRACKS + 1):
                for sector in range(sectors_per_track(track)):
                    block, status = self._block(dev, track, sector, timeout)
                    if not status.ok:
                        if status.code not in D64_ERRORS:
                            raise status.error()
                        errors[len(data) // SECTOR_BYTES] = D64_ERRORS[status.code]
                        bad.append((track, sector, status.code))
                    data += block.ljust(SECTOR_BYTES, b"\x00")[:SECTOR_BYTES]
                    if progress is not None:
                        progress(len(data) // SECTOR_BYTES, D64_SECTORS)
        return D64Result(bytes(data), errors if error_info else None, bad)
