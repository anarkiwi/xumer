"""The identify block and the status block (docs/spec/usb.md)."""

import dataclasses
import struct

from xumer.constants import (
    IDENTIFY_BYTES,
    IDENTIFY_MAGIC,
    STATUS_BYTES,
    STATUS_MAGIC,
    Caps,
    ImageKind,
    Status,
)
from xumer.errors import ProtocolError

IDENTIFY = struct.Struct("<4sBBHQBBHBBHI20s8sBBBBB3s")
STATUS = struct.Struct("<HBBHBBII")
ABORT = struct.Struct("<HBBI")
BUILD_ID_OFFSET = 28
BUILD_ID_BYTES = 20

assert IDENTIFY.size == IDENTIFY_BYTES
assert STATUS.size == STATUS_BYTES


@dataclasses.dataclass(frozen=True)
class Identity:
    """A decoded identify block."""

    protocol: tuple[int, int]
    caps: Caps
    firmware: tuple[int, int, int]
    image_kind: int
    board: int
    board_revision: int
    clock_hz: int
    build_id: str
    spec_digest: bytes
    banks: tuple[int, int, int]
    reset_cause: int
    dirty: bool
    raw: bytes
    serial: str | None = None

    @property
    def image_kind_name(self):
        """Name of the image kind, or its number when unknown."""
        try:
            return ImageKind(self.image_kind).name
        except ValueError:
            return str(self.image_kind)

    def as_dict(self):
        """JSON-friendly fields."""
        return {
            "protocol": f"{self.protocol[0]}.{self.protocol[1]}",
            "firmware": ".".join(str(part) for part in self.firmware),
            "image_kind": self.image_kind_name,
            "caps": caps_names(self.caps),
            "build_id": self.build_id,
            "dirty": self.dirty,
            "spec_digest": self.spec_digest.hex(),
            "board": self.board,
            "board_revision": self.board_revision,
            "clock_hz": self.clock_hz,
            "serial": self.serial,
            "reset_cause": f"0x{self.reset_cause:02x}",
        }


def caps_names(caps):
    """Names of the capability bits set, in bit order."""
    return [flag.name for flag in Caps if flag & caps]


def parse_identify(raw, serial=None):
    """Decode a 64-byte identify block; ProtocolError if it is not one."""
    raw = bytes(raw)
    if len(raw) != IDENTIFY_BYTES:
        raise ProtocolError(f"identify block of {len(raw)} bytes, not {IDENTIFY_BYTES}")
    fields = IDENTIFY.unpack(raw)
    magic, major, minor, length, caps, fw_major, fw_minor, fw_patch, kind, board = fields[:10]
    if magic != IDENTIFY_MAGIC or length != IDENTIFY_BYTES:
        raise ProtocolError("not xumer: bad identify magic or length")
    revision, clock, build_id, digest, in_bank, out_bank, banks, cause, flags = fields[10:19]
    return Identity(
        protocol=(major, minor),
        caps=Caps(caps),
        firmware=(fw_major, fw_minor, fw_patch),
        image_kind=kind,
        board=board,
        board_revision=revision,
        clock_hz=clock,
        build_id=build_id.hex(),
        spec_digest=digest,
        banks=(in_bank, out_bank, banks),
        reset_cause=cause,
        dirty=bool(flags & 1),
        raw=raw,
        serial=serial,
    )


@dataclasses.dataclass(frozen=True)
class CommandStatus:
    """A decoded status block."""

    op: int
    code: int
    tag: int
    flags: int
    lines: int
    count: int
    detail: int

    @property
    def name(self):
        """Name of the status code, or its number when unknown."""
        try:
            return Status(self.code).name
        except ValueError:
            return f"0x{self.code:02x}"


def parse_status(raw):
    """Decode a 16-byte status block; ProtocolError if it is not one."""
    raw = bytes(raw)
    if len(raw) != STATUS_BYTES:
        raise ProtocolError(f"status block of {len(raw)} bytes, not {STATUS_BYTES}")
    magic, op, code, tag, flags, lines, count, detail = STATUS.unpack(raw)
    if magic != STATUS_MAGIC:
        raise ProtocolError(f"bad status magic 0x{magic:04x}")
    return CommandStatus(op, code, tag, flags, lines, count, detail)


@dataclasses.dataclass(frozen=True)
class AbortResult:
    """The abort reply."""

    tag: int
    op: int
    was_running: bool
    count: int


def parse_abort(raw):
    """Decode the 8-byte abort reply."""
    raw = bytes(raw)
    if len(raw) != ABORT.size:
        raise ProtocolError(f"abort reply of {len(raw)} bytes, not {ABORT.size}")
    tag, op, state, count = ABORT.unpack(raw)
    return AbortResult(tag, op, bool(state), count)
