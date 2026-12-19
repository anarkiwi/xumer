"""The SRQ capture stream's USB framing (docs/spec/transports.md#framing-on-usb).

parse() decodes a stream with whole-array numpy operations; encode() builds
one, for FakeAdapter's stream model and for tests.
"""

import dataclasses

import numpy as np

from xumer.errors import ProtocolError
from xumer.spec import SPEC

FRAMING = SPEC["stream"]
UNIT = FRAMING["unit_bytes"]
PAYLOAD = FRAMING["payload_bytes"]
BITMAP = slice(FRAMING["bitmap_offset"], FRAMING["bitmap_offset"] + FRAMING["bitmap_bytes"])
SEQ = FRAMING["seq_offset"]
TAG = FRAMING["tag_offset"]
TAG_END = FRAMING["tag_end"]
ENDS = FRAMING["end"]
END_NAMES = {code: name for name, code in ENDS.items()}
END_UNIT = FRAMING["end_unit"]
COUNTS = np.dtype("<u4")
DRIVE_ENDS = dict(zip(SPEC["drive"]["stream"]["drive_end"], ("done", "no_index_or_timeout", "atn")))


def in_len_for(max_bytes):
    """in_len for up to max_bytes payload bytes: its data units and the terminal unit."""
    units = max(1, -(-max_bytes // PAYLOAD))
    return (units + 1) * UNIT


@dataclasses.dataclass(frozen=True)
class StreamResult:  # pylint: disable=too-many-instance-attributes
    """A decoded stream: drive data bytes, metadata and the terminal unit.

    meta_positions holds each metadata byte's position: the data bytes
    before it. drive_end names the last metadata byte when it is a drive end.
    """

    raw: bytes
    data: np.ndarray
    meta_positions: np.ndarray
    meta_values: np.ndarray
    status: str
    payload_count: int
    meta_count: int
    units: int
    drive_end: str | None


def _counts(terminal):
    """(payload count, metadata count, data units) of the terminal unit."""
    return tuple(
        int(terminal[END_UNIT[key] : END_UNIT[key] + 4].view(COUNTS)[0])
        for key in ("payload_count_offset", "meta_count_offset", "units_offset")
    )


def _check_rows(rows):
    """ProtocolError unless rows are data units then one terminal unit in sequence."""
    if rows[-1, TAG] != TAG_END:
        raise ProtocolError("stream: the last unit is not the terminal unit")
    tags = rows[:-1, TAG]
    if np.any((tags == 0) | (tags > PAYLOAD)) or np.any(tags[:-1] != PAYLOAD):
        raise ProtocolError("stream: a data unit has a bad tag")
    wrong = np.flatnonzero(rows[:, SEQ] != np.arange(len(rows)) % 256)
    if wrong.size:
        raise ProtocolError(f"stream: unit {wrong[0]} is out of sequence")
    if rows[-1, 0] not in END_NAMES:
        raise ProtocolError(f"stream: terminal status {rows[-1, 0]}")


def parse(raw):
    """Decode IN data of the stream (bytes or a uint8 array) into a StreamResult."""
    buf = np.frombuffer(bytes(raw), dtype=np.uint8)
    if not buf.size or buf.size % UNIT:
        raise ProtocolError(f"stream: {buf.size} bytes is not whole units")
    rows = buf.reshape(-1, UNIT)
    _check_rows(rows)
    units = rows[:-1]
    flags = np.unpackbits(units[:, BITMAP], axis=1, bitorder="little").astype(bool)
    valid = np.arange(flags.shape[1]) < units[:, TAG, None]
    if np.any(flags & ~valid):
        raise ProtocolError("stream: a metadata flag is set past a unit's payload")
    payload = units[:, :PAYLOAD][valid[:, :PAYLOAD]]
    meta = flags[:, :PAYLOAD][valid[:, :PAYLOAD]]
    counts = _counts(rows[-1])
    if counts != (payload.size, int(meta.sum()), len(units)):
        raise ProtocolError(f"stream: terminal counts {counts} do not match the units")
    values = payload[meta]
    last = int(values[-1]) if values.size else None
    return StreamResult(
        raw=buf.tobytes(),
        data=payload[~meta],
        meta_positions=np.cumsum(~meta)[meta],
        meta_values=values,
        status=END_NAMES[int(rows[-1, 0])],
        payload_count=counts[0],
        meta_count=counts[1],
        units=counts[2],
        drive_end=DRIVE_ENDS.get(last),
    )


def encode(payload, meta, end):
    """The IN data of a stream of payload bytes, meta flags marking metadata, ended by end."""
    payload = np.asarray(payload, dtype=np.uint8)
    meta = np.asarray(meta, dtype=bool)
    n = payload.size
    count = -(-n // PAYLOAD)
    rows = np.zeros((count + 1, UNIT), dtype=np.uint8)
    flat = np.zeros(count * PAYLOAD, dtype=np.uint8)
    flat[:n] = payload
    rows[:count, :PAYLOAD] = flat.reshape(count, PAYLOAD)
    flags = np.zeros((count, (BITMAP.stop - BITMAP.start) * 8), dtype=bool)
    flags[:, :PAYLOAD].flat[:n] = meta
    rows[:count, BITMAP] = np.packbits(flags, axis=1, bitorder="little")
    rows[:count, TAG] = PAYLOAD
    if count:
        rows[count - 1, TAG] = n - (count - 1) * PAYLOAD
    rows[:, SEQ] = np.arange(count + 1) % 256
    terminal = rows[count]
    terminal[END_UNIT["status_offset"]] = ENDS[end]
    for key, value in (
        ("payload_count_offset", n),
        ("meta_count_offset", int(meta.sum())),
        ("units_offset", count),
    ):
        terminal[END_UNIT[key] : END_UNIT[key] + 4] = np.array([value], dtype=COUNTS).view(np.uint8)
    terminal[TAG] = TAG_END
    return rows.tobytes()
