"""Drive stream contents (docs/spec/drivecode.md#1571-stream, #1581-stream).

The 1571 stream carries GCR bytes between sync marks; the 1581 stream
carries WD177x data bytes framed by records sent as 6-bit chunks. Each
has a decoder for stage 3 and an encoder for FakeAdapter's drive models.
"""

import dataclasses

import numpy as np

from xumer.errors import ProtocolError

GCR_CODES = np.array(
    [
        0x0A,
        0x0B,
        0x12,
        0x13,
        0x0E,
        0x0F,
        0x16,
        0x17,
        0x09,
        0x19,
        0x1A,
        0x1B,
        0x0D,
        0x1D,
        0x1E,
        0x15,
    ],
    dtype=np.uint8,
)
GCR_NYBBLE = np.full(32, -1, dtype=np.int16)
GCR_NYBBLE[GCR_CODES] = np.arange(16)
HEADER_ID = 0x08
DATA_ID = 0x07
HEADER_BYTES = 8
DATA_BYTES = 260
SECTOR_BYTES = 256
GAP = 0x55
META_START = 0x04
META_INDEX_1571 = 0x08
SYNC_START, SYNC_CONTINUE, SYNC_END = 1, 2, 3
CHUNK = 1
CHUNK_BITS = 6
REC, INDEX_1581, KEEP = 0x0C, 0x1C, 0x14
REC_CHUNKS, INDEX_CHUNKS = 19, 7
REC_BYTES, STAMP_BYTES = 14, 5
ID_BYTES = 6


def gcr_encode(data):
    """GCR of data, a multiple of 4 bytes: 5 bytes for every 4."""
    data = np.frombuffer(bytes(data), dtype=np.uint8)
    nybbles = np.stack([data >> 4, data & 0x0F], axis=1).ravel()
    codes = GCR_CODES[nybbles]
    bits = np.unpackbits(codes[:, None], axis=1)[:, 3:]
    return np.packbits(bits.ravel()).tobytes()


def gcr_decode(gcr):
    """(bytes, valid) of GCR data, a multiple of 5 bytes; valid is False on a bad code."""
    gcr = np.frombuffer(bytes(gcr), dtype=np.uint8)
    groups = np.unpackbits(gcr).reshape(-1, 5)
    codes = groups @ (1 << np.arange(4, -1, -1))
    nybbles = GCR_NYBBLE[codes]
    pairs = nybbles.reshape(-1, 2)
    return ((pairs[:, 0] << 4) | pairs[:, 1]).astype(np.uint8).tobytes(), bool(np.all(nybbles >= 0))


def xor(data):
    """XOR of every byte."""
    values = np.frombuffer(bytes(data), dtype=np.uint8)
    return int(np.bitwise_xor.reduce(values)) if values.size else 0


def header_block(track, sector, disk_id):
    """A sector header's 8 bytes."""
    id2, id1 = disk_id[1], disk_id[0]
    return bytes([HEADER_ID, sector ^ track ^ id2 ^ id1, sector, track, id2, id1, 0x0F, 0x0F])


def data_block(data):
    """A data block's 260 bytes."""
    return bytes([DATA_ID]) + bytes(data) + bytes([xor(data), 0, 0])


@dataclasses.dataclass(frozen=True)
class Track1571:
    """Sectors decoded from a 1571 stream, and its metadata summary."""

    sectors: dict
    headers: int
    starts: int
    indexes: int
    syncs: int
    unparsed: list


def _sync_spans(result):
    """(start, end) data positions of the bytes between each sync end and the next sync start."""
    kinds = result.meta_values & 3
    ends = result.meta_positions[kinds == SYNC_END]
    starts = result.meta_positions[kinds == SYNC_START]
    nxt = np.searchsorted(starts, ends, side="right")
    stop = np.where(nxt < starts.size, starts[np.minimum(nxt, starts.size - 1)], -1)
    return list(zip(ends.tolist(), stop.tolist()))


def _block(segment, size, ident):
    """The decoded block of size bytes at the head of segment, or None when it is not one."""
    need = size * 5 // 4
    if len(segment) < need:
        return None
    block, valid = gcr_decode(segment[:need])
    return block if valid and block[0] == ident else None


def decode_1571(result):
    """Decode the GCR sectors of a 1571 stream's StreamResult."""
    data = result.data.tobytes()
    sectors, headers, unparsed, header = {}, 0, [], None
    for start, stop in _sync_spans(result):
        segment = data[start : stop if stop >= 0 else len(data)]
        found = _block(segment, HEADER_BYTES, HEADER_ID)
        if found is not None and xor(found[1:6]) == 0:
            headers += 1
            header = (found[3], found[2])
            continue
        found = _block(segment, DATA_BYTES, DATA_ID)
        if found is not None and header is not None and xor(found[1:258]) == 0:
            sectors.setdefault(header, found[1 : 1 + SECTOR_BYTES])
        elif stop >= 0:
            unparsed.append(start)
        header = None
    values = result.meta_values
    return Track1571(
        sectors=sectors,
        headers=headers,
        starts=int(np.sum(values == META_START)),
        indexes=int(np.sum(values == META_INDEX_1571)),
        syncs=int(np.sum((values & 3) == SYNC_START)),
        unparsed=unparsed,
    )


def sync_marks(stamp, long_sync=False):
    """The metadata of one sync: start, a continue when long, end."""
    stamp = (stamp << 2) & 0xFC
    marks = [stamp | SYNC_START] + ([stamp | SYNC_CONTINUE] if long_sync else [])
    return marks + [stamp | SYNC_END]


def track_1571(sectors, disk_id, track):
    """One revolution of a 1571 track: (bytes, metadata flags), syncs as metadata."""
    out, meta = [], []

    def add(chunk, flag):
        out.extend(chunk)
        meta.extend([flag] * len(chunk))

    for sector, data in enumerate(sectors):
        for ident, block in ((0, header_block(track, sector, disk_id)), (1, data_block(data))):
            add(sync_marks(sector * 2 + ident, long_sync=ident == 1), True)
            add(gcr_encode(block), False)
            add([GAP] * (9 - ident), False)
    return np.array(out, dtype=np.uint8), np.array(meta, dtype=bool)


def stream_1571(revolution, revs, offset, end):
    """A 1571 stream starting offset bytes into a revolution: START, revs INDEX edges, then end."""
    data, meta = revolution
    parts = [(np.array([META_START], np.uint8), np.array([True]))]
    parts.append((data[offset:], meta[offset:]))
    for k in range(revs):
        parts.append((np.array([META_INDEX_1571], np.uint8), np.array([True])))
        if k < revs - 1:
            parts.append((data, meta))
    parts.append((np.array([end], np.uint8), np.array([True])))
    return np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])


def chunks(payload, count):
    """count chunk metadata bytes carrying payload, most significant bit first."""
    bits = np.unpackbits(np.frombuffer(bytes(payload), dtype=np.uint8))
    bits = np.concatenate([bits, np.zeros(count * CHUNK_BITS - bits.size, np.uint8)])
    groups = bits.reshape(count, CHUNK_BITS) @ (1 << np.arange(CHUNK_BITS - 1, -1, -1))
    return ((groups << 2) | CHUNK).astype(np.uint8)


def unchunk(values, nbytes):
    """The nbytes carried by chunk metadata values."""
    bits = np.unpackbits((np.asarray(values, np.uint8) >> 2)[:, None], axis=1)[:, 2:]
    return np.packbits(bits.ravel()[: nbytes * 8]).tobytes()


@dataclasses.dataclass(frozen=True)
class Records1581:
    """Records of a 1581 stream: (data count, WD status, flags) per REC, and the index waits."""

    records: list
    indexes: int
    keeps: int
    start_first: bool


def decode_1581(result):
    """Check that a 1581 stream's records frame its data; ProtocolError when they do not."""
    values, positions = result.meta_values, result.meta_positions
    if values.size == 0 or values[0] != META_START:
        raise ProtocolError("1581 stream: START is not the first metadata byte")
    records, indexes, keeps, last, i = [], 0, 0, int(positions[0]), 1
    while i < values.size:
        value = int(values[i])
        need = {REC: REC_CHUNKS, INDEX_1581: INDEX_CHUNKS}.get(value, 0)
        body = values[i + 1 : i + 1 + need]
        if body.size < need or np.any((body & 3) != CHUNK):
            raise ProtocolError(f"1581 stream: record 0x{value:02x} without its chunks")
        if value == REC:
            rec = unchunk(body, REC_BYTES)
            count = rec[12] | rec[13] << 8
            if count != positions[i] - last:
                raise ProtocolError(f"1581 stream: REC counts {count}, {positions[i] - last} came")
            records.append((count, rec[10], rec[11]))
            last = int(positions[i])
        indexes += value == INDEX_1581
        keeps += value == KEEP
        i += 1 + need
    return Records1581(records, indexes, keeps, True)


def stream_1581(entries, ids, end):
    """A 1581 stream for a command list: entries of (op, rep); Read Address gives the next ids."""
    data, meta = [np.array([META_START], np.uint8)], [np.array([True])]
    ids = iter(ids)
    stamp = bytes(STAMP_BYTES)
    for op, rep in entries:
        for _ in range(rep & 0x7F):
            if op == 0x00:
                data.append(np.concatenate([[INDEX_1581], chunks(stamp, INDEX_CHUNKS)]))
                meta.append(np.ones(1 + INDEX_CHUNKS, bool))
                continue
            found = next(ids)
            record = stamp + stamp + bytes([0, 0]) + len(found).to_bytes(2, "little")
            data.append(np.frombuffer(found, np.uint8))
            meta.append(np.zeros(len(found), bool))
            data.append(np.concatenate([[KEEP, REC], chunks(record, REC_CHUNKS)]))
            meta.append(np.ones(2 + REC_CHUNKS, bool))
    data.append(np.array([end], np.uint8))
    meta.append(np.array([True]))
    return np.concatenate(data).astype(np.uint8), np.concatenate(meta)
