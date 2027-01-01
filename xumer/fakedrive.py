"""Simulated IEC drives for FakeAdapter: a DOS-like responder over a synthetic disk and ROM.

The disk and ROM are generated from a seed; nothing here is a copy of a real
image. The responder answers channels, the directory, files, block reads and
memory commands at the transaction level (docs/spec/notes.md).
"""

import dataclasses
import hashlib
import re

import numpy as np
from retrochipmap import cbm1541
from vagrant_moses.images.gcr import speed_zone
from vagrant_moses.roms import Rom

from xumer.dos import CR, sectors_per_track

PAD = 0xA0
PRG = 0x82
LOAD_ADDRESS = 0x0801
DIR_ENTRIES = 8
ENTRY_BYTES = 32
SECTOR_BYTES = 256
CHAIN_DATA = SECTOR_BYTES - 2
RTS = 0x60
MEMORY = 1 << 16
STATUS_TEXT = {
    0: "OK",
    20: "READ ERROR",
    21: "READ ERROR",
    22: "READ ERROR",
    23: "READ ERROR",
    24: "READ ERROR",
    25: "WRITE ERROR",
    26: "WRITE PROTECT ON",
    27: "READ ERROR",
    28: "WRITE ERROR",
    29: "DISK ID MISMATCH",
    30: "SYNTAX ERROR",
    31: "SYNTAX ERROR",
    62: "FILE NOT FOUND",
    66: "ILLEGAL TRACK OR SECTOR",
}
ENTRY_TEXT = 28
BLOCK_READ = re.compile(rb"^(?:U1|UA|B-R)[: ]*(\d+)[ ,]+(\d+)[ ,]+(\d+)[ ,]+(\d+)")
BUFFER_POINTER = re.compile(rb"^B-P[: ]*(\d+)[ ,]+(\d+)")
FLIP_AT = 100


@dataclasses.dataclass(frozen=True)
class Model:
    """What differs between drive models in the fake."""

    name: str
    rom_size: int
    tracks: int
    header: tuple
    directory: tuple
    name_offset: int
    id_offset: int
    dos_type: int
    power_on: str
    ram_end: int
    write_protect: tuple

    def sectors(self, track):
        """Sectors on a track."""
        return 40 if self.name == "1581" else sectors_per_track(track)

    def total(self):
        """Sectors on the disk."""
        return sum(self.sectors(track) for track in range(1, self.tracks + 1))


MODELS = {
    "1541": Model(
        "1541",
        0x4000,
        35,
        (18, 0),
        (18, 1),
        0x90,
        0xA2,
        0x41,
        "CBM DOS V2.6 1541",
        0x0800,
        (0x1C00, 4),
    ),
    "1571": Model(
        "1571",
        0x8000,
        35,
        (18, 0),
        (18, 1),
        0x90,
        0xA2,
        0x41,
        "CBM DOS V3.0 1571",
        0x0800,
        (0x1C00, 4),
    ),
    "1581": Model(
        "1581",
        0x8000,
        80,
        (40, 0),
        (40, 3),
        0x04,
        0x16,
        0x44,
        "COPYRIGHT CBM DOS V10 1581",
        0x2000,
        (0x4001, 6),
    ),
}


def synthetic_rom(model, seed=0):
    """A ROM image of the model's size from a seed, with plausible 6502 vectors."""
    size = MODELS[model].rom_size
    rom = np.random.default_rng([seed, int(model)]).integers(0, 256, size, dtype=np.uint8)
    rom[-6:] = [0x00, 0xFF, 0x00, 0xFF, 0x00, 0xFF]
    return rom


def rom_entries(seed=0):
    """A DRIVE_ROMS-like mapping for the synthetic ROMs of every model."""
    out = {}
    for model, spec in MODELS.items():
        digest = hashlib.sha256(synthetic_rom(model, seed).tobytes()).hexdigest()
        out[f"dos{model}"] = Rom(f"fake{model}.bin", MEMORY - spec.rom_size, spec.rom_size, digest)
    return out


def page_wrapped(addr, count):
    """Addresses a DOS memory-read or -write of count bytes at addr touches.

    Only the low byte of the address advances, so the range wraps within the page.
    """
    return (addr & 0xFF00) | ((addr + np.arange(count)) & 0xFF)


def raw_name(name):
    """A file or disk name as bytes: str is ASCII, bytes are kept."""
    return name.encode("ascii") if isinstance(name, str) else bytes(name)


def padded(name, length=16):
    """Name bytes padded with 0xA0, as the directory stores them."""
    raw = raw_name(name)[:length]
    return raw + bytes([PAD] * (length - len(raw)))


def dos_name(name):
    """The name DOS matches on: the stored bytes before the first 0xA0."""
    return padded(name).split(bytes([PAD]))[0]


def listed_field(name):
    """The 16-byte name field and closing column a listing shows for a stored name."""
    stored = padded(name)
    end = stored.find(bytes([PAD]))
    if end < 0:
        return stored, b'"'
    return stored[:end] + b'"' + stored[end + 1 :], b" "


@dataclasses.dataclass
class Disk:
    """A synthetic disk: sectors by (track, sector), its header, and its files."""

    model: Model
    sectors: dict
    name: str
    disk_id: str
    files: dict
    listed: dict = dataclasses.field(default_factory=dict)

    def sector(self, track, sector):
        """One sector's bytes; zeros if unused; None if it does not exist."""
        if not 1 <= track <= self.model.tracks or not 0 <= sector < self.model.sectors(track):
            return None
        return self.sectors.get((track, sector), bytes(SECTOR_BYTES))

    def blocks_free(self):
        """Free blocks, the directory track excluded."""
        dir_track = self.model.directory[0]
        used = {key for key in self.sectors if key[0] != dir_track}
        return self.model.total() - self.model.sectors(dir_track) - len(used)

    def image(self):
        """Every sector in track order: a D64-ordered byte string."""
        out = bytearray()
        for track in range(1, self.model.tracks + 1):
            for sector in range(self.model.sectors(track)):
                out += self.sector(track, sector)
        return bytes(out)


def synthetic_disk(model, seed=0, files=(("HELLO", 600), ("DATA", 3000), ("TINY", 1))):
    """A disk with a header, a directory and PRG files of generated bytes."""
    spec = MODELS[model]
    rng = np.random.default_rng([seed, int(model)])
    sectors = {}
    name, disk_id = f"XUMER {model}", "X1"
    header = bytearray(SECTOR_BYTES)
    header[0], header[1] = spec.directory
    header[2] = spec.dos_type
    header[spec.name_offset : spec.name_offset + 16] = padded(name)
    header[spec.id_offset : spec.id_offset + 2] = disk_id.encode("ascii")
    sectors[spec.header] = bytes(header)
    directory = bytearray(SECTOR_BYTES)
    track, sector = spec.header[0] - 1, 0
    contents = {}
    for slot, (file_name, size) in enumerate(files):
        body = LOAD_ADDRESS.to_bytes(2, "little") + rng.integers(0, 256, size, np.uint8).tobytes()
        contents[file_name] = body
        chunks = [body[i : i + CHAIN_DATA] for i in range(0, len(body), CHAIN_DATA)]
        entry = directory[slot * ENTRY_BYTES : (slot + 1) * ENTRY_BYTES]
        entry[2], entry[3], entry[4] = PRG, track, sector
        entry[5:21] = padded(file_name)
        entry[30:32] = len(chunks).to_bytes(2, "little")
        directory[slot * ENTRY_BYTES : (slot + 1) * ENTRY_BYTES] = entry
        for index, chunk in enumerate(chunks):
            block = bytearray(SECTOR_BYTES)
            nxt = (track, sector + 1) if sector + 1 < spec.sectors(track) else (track - 1, 0)
            if index == len(chunks) - 1:
                block[0], block[1] = 0, len(chunk) + 1
            else:
                block[0], block[1] = nxt
            block[2 : 2 + len(chunk)] = chunk
            sectors[(track, sector)] = bytes(block)
            track, sector = nxt
    directory[0], directory[1] = 0, 0xFF
    sectors[spec.directory] = bytes(directory)
    return Disk(spec, sectors, name, disk_id, contents)


def basic_line(link, number, text):
    """One line of a BASIC listing."""
    return link.to_bytes(2, "little") + number.to_bytes(2, "little") + text + b"\x00"


def entry_text(blocks, name, kind=b"PRG", closed=True, locked=False):
    """The 28 text bytes of a 32-byte entry line, 0x00 included."""
    lead = b" " * (3 if blocks < 10 else 2 if blocks < 100 else 1)
    field, closing = listed_field(name)
    text = lead + b'"' + field + closing + (b" " if closed else b"*") + kind
    text += b"<" if locked else b" "
    return text.ljust(ENTRY_TEXT - 1, b" ")


def directory_listing(disk):
    """The `$` program: header line, one line per file, blocks free."""
    name = raw_name(disk.name)[:16].ljust(16, b" ")
    lines = [basic_line(0x0101, 0, b'\x12"' + name + b'" ' + disk.disk_id.encode() + b" 2A")]
    for file_name, body in disk.files.items():
        blocks = disk.listed.get(file_name, -(-len(body) // CHAIN_DATA))
        lines.append(basic_line(0x0101, blocks, entry_text(blocks, file_name)))
    lines.append(basic_line(0x0101, disk.blocks_free(), b"BLOCKS FREE."))
    return LOAD_ADDRESS.to_bytes(2, "little") + b"".join(lines) + b"\x00\x00"


VIA2_PORT_B = cbm1541.VIA2_PB
DENSITY_SHIFT = 5
DENSITY_MASK = cbm1541.VIA2_PB_DENSITY
GCR_MODELS = ("1541", "1571")
MOTOR_BIT = cbm1541.VIA2_PB_MOTOR
MOTOR_DRIVE = 0x3E


class FakeDrive:  # pylint: disable=too-many-instance-attributes
    """A DOS-like drive on the simulated bus."""

    def __init__(self, model="1541", *, seed=0, rom=None, disk=None, write_protected=False):
        self.model = MODELS[model]
        self.memory = np.zeros(MEMORY, dtype=np.uint8)
        rom = synthetic_rom(model, seed) if rom is None else np.asarray(rom, dtype=np.uint8)
        self.memory[MEMORY - rom.size :] = rom
        self.disk = synthetic_disk(model, seed) if disk is None else disk
        self.errors = {}
        self.write_protected = write_protected
        self.channels = {}
        self.executed = []
        self.on_execute = None
        self.track = self.model.header[0]
        self.commands = []
        self.strings = 0
        self.lost = set()
        self.reads = 0
        self.status = (73, self.model.power_on, 0, 0)
        self.reply = None
        self.weak = {}
        self.flips = set()
        self.block_reads = {}
        self.transfers = {}
        self._sense()
        self._set_density(self.track)
        self.memory[MOTOR_DRIVE] = 0xFF

    def _sense(self):
        addr, bit = self.model.write_protect
        value = int(self.memory[addr]) | (1 << bit)
        if self.write_protected:
            value &= ~(1 << bit)
        self.memory[addr] = value

    def _set_density(self, track):
        """The VIA2 density bits DOS sets for a track before every job, head moved or not."""
        if self.model.name in GCR_MODELS:
            port = int(self.memory[VIA2_PORT_B]) & ~DENSITY_MASK
            self.memory[VIA2_PORT_B] = port | speed_zone(track) << DENSITY_SHIFT

    def _job_start(self, track):
        """DOS's job start; False when the motor is stopped but DOS's $3E says it runs."""
        if self.model.name not in GCR_MODELS:
            return True
        if self.memory[MOTOR_DRIVE] != 0:
            self.memory[MOTOR_DRIVE] = 0
            self.memory[VIA2_PORT_B] |= MOTOR_BIT
        self._set_density(track)
        return bool(self.memory[VIA2_PORT_B] & MOTOR_BIT)

    def reset(self):
        """Power-on state: the 73 message, no channels."""
        self.channels.clear()
        self.reply = None
        self.status = (73, self.model.power_on, 0, 0)

    def set_status(self, code, track=0, sector=0):
        """Set the error channel."""
        self.status = (code, STATUS_TEXT.get(code, "ERROR"), track, sector)

    def status_text(self):
        """The error channel's text, CR-terminated."""
        code, text, track, sector = self.status
        return f"{code:02d}, {text},{track:02d},{sector:02d}\r".encode("ascii")

    def open_start(self, sa):
        """OPEN sa under ATN: the name follows as data."""
        self.channels[sa] = {"name": bytearray(), "data": b"", "pos": 0, "open": True}

    def close(self, sa):
        """CLOSE sa under ATN."""
        self.channels.pop(sa, None)

    def receive(self, sa, data):
        """Bytes written to a channel while listening."""
        channel = self.channels.setdefault(sa, {"name": bytearray(), "data": b"", "pos": 0})
        channel["name"] += data

    def unlisten(self, sa):
        """UNLISTEN: an open completes, or a command string runs unless its number is lost."""
        channel = self.channels.get(sa)
        if channel is None:
            return
        name = bytes(channel["name"])
        channel["name"] = bytearray()
        if sa == 15:
            self.channels.pop(sa, None)
            if name:
                self.strings += 1
                if self.strings not in self.lost:
                    self.command(name)
            return
        if channel.pop("open", False):
            self._open(sa, name)

    def _open(self, sa, name):
        if name == b"$":
            bad = [key for key in (self.model.header, self.model.directory) if key in self.errors]
            if bad:
                self.channels.pop(sa, None)
                self.set_status(self.errors[bad[0]], *bad[0])
                return
            self.channels[sa] = {
                "data": directory_listing(self.disk),
                "pos": 0,
                "name": bytearray(),
            }
            self.set_status(0)
            return
        if name.startswith(b"#"):
            self.channels[sa] = {"data": bytes(SECTOR_BYTES), "pos": 0, "name": bytearray()}
            self.set_status(0)
            return
        base = name.split(b",")[0].removeprefix(b"0:")
        body = next((data for key, data in self.disk.files.items() if dos_name(key) == base), None)
        if body is None:
            self.channels.pop(sa, None)
            self.set_status(62)
            return
        self.channels[sa] = {"data": body, "pos": 0, "name": bytearray()}
        self.set_status(0)

    def command(self, cmd):
        """Run a command-channel string."""
        self.commands.append(bytes(cmd))
        if cmd.startswith(b"M-R") and len(cmd) >= 5:
            addr = cmd[3] | cmd[4] << 8
            count = cmd[5] if len(cmd) > 5 and CR not in cmd[4:6] else 1
            self.reads += 1
            self.reply = self.memory[page_wrapped(addr, count)].tobytes() + b"\r"
            return
        if cmd.startswith(b"M-W") and len(cmd) >= 6:
            addr, count = cmd[3] | cmd[4] << 8, cmd[5]
            payload = np.frombuffer(cmd[6 : 6 + count], dtype=np.uint8)
            self.memory[page_wrapped(addr, payload.size)] = payload
            self.set_status(0)
            return
        if cmd.startswith(b"M-E") and len(cmd) >= 5:
            self.executed.append(cmd[3] | cmd[4] << 8)
            self.set_status(0)
            if self.on_execute is not None:
                self.on_execute(self, self.executed[-1])
            return
        match = BLOCK_READ.match(cmd)
        if match:
            self._block_read(*(int(group) for group in match.groups()))
            return
        match = BUFFER_POINTER.match(cmd)
        if match:
            sa, pos = (int(group) for group in match.groups())
            if sa in self.channels:
                self.channels[sa]["pos"] = pos
            self.set_status(0 if sa in self.channels else 70)
            return
        if cmd in (b"UJ", b"UI", b"U:", b"U9"):
            self.reset()
            return
        if cmd.startswith(b"I"):
            self.set_status(0)
            return
        if self.write_protected:
            self.set_status(26)
            return
        self.set_status(0 if cmd[:1] in b"NSRCVBU&" else 31)

    def _block_read(self, sa, _drive, track, sector):
        data = self.disk.sector(track, sector)
        self.track = track
        if not self._job_start(track):
            self.set_status(21, track, sector)
            return
        if data is None:
            self.set_status(66, track, sector)
            return
        key = (track, sector)
        count = self.block_reads[key] = self.block_reads.get(key, 0) + 1
        if key in self.weak:
            variants = self.weak[key]
            data = variants[(count - 1) % len(variants)]
        code = self.errors.get(key, 0)
        self.channels[sa] = {"data": data, "pos": 0, "name": bytearray(), "block": key}
        self.set_status(code, track if code else 0, sector if code else 0)

    def talk_bytes(self, sa, limit):
        """Up to limit bytes from a channel as talker; (bytes, eoi), or None with nothing to say."""
        if sa == 15:
            if self.reply is not None:
                data, rest = self.reply[:limit], self.reply[limit:]
                self.reply = rest or None
                return data, not rest
            if self.channels.get(15) is None:
                self.channels[15] = {"data": self.status_text(), "pos": 0, "name": bytearray()}
            answer = self._channel_bytes(self.channels[15], limit)
            if answer[1]:
                self.channels.pop(15)
                self.set_status(0)
            return answer
        channel = self.channels.get(sa)
        if channel is None or not channel["data"]:
            return None
        block = channel.get("block")
        if block is not None and channel["pos"] == 0:
            nth = self.transfers[block] = self.transfers.get(block, 0) + 1
            clean = channel.setdefault("clean", channel["data"])
            channel["data"] = clean
            if (block, nth) in self.flips and len(clean) > FLIP_AT:
                channel["data"] = (
                    clean[:FLIP_AT] + bytes([clean[FLIP_AT] ^ 0xFF]) + clean[FLIP_AT + 1 :]
                )
        return self._channel_bytes(channel, limit)

    @staticmethod
    def _channel_bytes(channel, limit):
        start = channel["pos"]
        data = channel["data"][start : start + limit]
        channel["pos"] = start + len(data)
        return data, channel["pos"] >= len(channel["data"])
