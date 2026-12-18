"""Intel HEX images for the application area, and their identify block."""

import argparse
import dataclasses
import pathlib
import sys

import numpy as np

from xumer.constants import APP_MAX_BYTES, BOARD_ID, IDENTIFY_BYTES, IDENTIFY_MAGIC, ImageKind
from xumer.errors import XumerError
from xumer.identity import caps_names, parse_identify

ERASED = 0xFF
BOARD_OFFSET = 21
DATA, END, EXT_SEGMENT, START_SEGMENT, EXT_LINEAR, START_LINEAR = range(6)


class HexError(XumerError, ValueError):
    """The file is not an Intel HEX image that fits the application area."""


@dataclasses.dataclass
class Image:
    """An application image: flash bytes 0..APP_MAX_BYTES-1 and what was written."""

    data: np.ndarray
    used: np.ndarray

    @property
    def end(self):
        """One past the highest written address, 0 for an empty image."""
        written = np.flatnonzero(self.used)
        return int(written[-1]) + 1 if written.size else 0

    def identity(self):
        """The identify block template inside the image."""
        return find_identity(self.data[: self.end])


def _record(line, number):
    text = line.strip()
    if not text.startswith(":") or len(text) % 2 == 0:
        raise HexError(f"line {number}: not an Intel HEX record")
    try:
        raw = np.frombuffer(bytes.fromhex(text[1:]), dtype=np.uint8)
    except ValueError as err:
        raise HexError(f"line {number}: bad hex digits") from err
    if raw.size < 5 or raw.size != int(raw[0]) + 5:
        raise HexError(f"line {number}: wrong record length")
    if int(raw.sum(dtype=np.uint32)) & 0xFF:
        raise HexError(f"line {number}: bad checksum")
    return int(raw[3]), (int(raw[1]) << 8) | int(raw[2]), raw[4:-1]


def parse(text, limit=APP_MAX_BYTES):
    """Parse Intel HEX text into an Image of limit bytes."""
    data = np.full(limit, ERASED, dtype=np.uint8)
    used = np.zeros(limit, dtype=bool)
    base = 0
    ended = False
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if ended:
            raise HexError(f"line {number}: data after the end record")
        kind, offset, payload = _record(line, number)
        if kind == DATA:
            start = base + offset
            stop = start + payload.size
            if stop > limit:
                raise HexError(
                    f"line {number}: data at 0x{start:05x}-0x{stop - 1:05x} is outside "
                    f"0x00000-0x{limit - 1:05x}"
                )
            if used[start:stop].any():
                raise HexError(f"line {number}: overlapping data at 0x{start:05x}")
            data[start:stop] = payload
            used[start:stop] = True
        elif kind == END:
            ended = True
        elif kind in (EXT_SEGMENT, EXT_LINEAR):
            value = (int(payload[0]) << 8) | int(payload[1])
            base = value << 4 if kind == EXT_SEGMENT else value << 16
        elif kind not in (START_SEGMENT, START_LINEAR):
            raise HexError(f"line {number}: unknown record type {kind}")
    if not ended:
        raise HexError("no end record")
    return Image(data, used)


def load(path, limit=APP_MAX_BYTES):
    """Read and parse a hex file."""
    try:
        text = pathlib.Path(path).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as err:
        raise HexError(f"{path}: {err}") from err
    return parse(text, limit)


def find_identity(data):
    """Decode the single identify block template in data (magic and board id)."""
    data = np.asarray(data, dtype=np.uint8)
    magic = np.frombuffer(IDENTIFY_MAGIC, dtype=np.uint8)
    if data.size < IDENTIFY_BYTES:
        raise HexError("image too small for an identify block")
    windows = np.lib.stride_tricks.sliding_window_view(data, magic.size)
    starts = np.flatnonzero((windows == magic).all(axis=1))
    starts = starts[starts + IDENTIFY_BYTES <= data.size]
    found = []
    for start in starts:
        block = data[start : start + IDENTIFY_BYTES].tobytes()
        if block[BOARD_OFFSET] != BOARD_ID:
            continue
        try:
            found.append(parse_identify(block))
        except XumerError:
            continue
    if len(found) != 1:
        raise HexError(f"expected one identify block template, found {len(found)}")
    return found[0]


def dump(data, start=0, record_bytes=16):
    """Intel HEX text for data placed at start (16-bit addresses)."""
    data = np.asarray(data, dtype=np.uint8)
    lines = []
    for offset in range(0, data.size, record_bytes):
        chunk = data[offset : offset + record_bytes]
        address = start + offset
        head = np.array([chunk.size, address >> 8, address & 0xFF, DATA], dtype=np.uint8)
        body = np.concatenate([head, chunk])
        checksum = (-int(body.sum(dtype=np.uint32))) & 0xFF
        lines.append(":" + body.tobytes().hex().upper() + f"{checksum:02X}")
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def main(argv=None):
    """Check a hex image: fits, has an identify block, and optionally its kind and build id."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("hex", type=pathlib.Path)
    parser.add_argument("--kind", choices=[kind.name for kind in ImageKind])
    parser.add_argument("--build-id")
    args = parser.parse_args(argv)
    try:
        image = load(args.hex)
        ident = image.identity()
    except HexError as err:
        print(f"{args.hex}: {err}", file=sys.stderr)
        return 1
    print(
        f"{args.hex}: {image.end} bytes, kind {ident.image_kind_name}, "
        f"build {ident.build_id}{' dirty' if ident.dirty else ''}, caps {caps_names(ident.caps)}"
    )
    failures = []
    if args.kind and ident.image_kind_name != args.kind:
        failures.append(f"image kind {ident.image_kind_name}, expected {args.kind}")
    if args.build_id and ident.build_id != args.build_id.lower():
        failures.append(f"build id {ident.build_id}, expected {args.build_id}")
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
