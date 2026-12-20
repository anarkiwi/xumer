"""Drive stream contents (docs/spec/drivecode.md#1571-stream, #1581-stream).

The 1571 stream carries GCR bytes between sync marks; the 1581 stream
carries WD177x data bytes framed by records sent as 6-bit chunks. Each
has a decoder for stage 3 and an encoder for FakeAdapter's drive models.
"""

import dataclasses

import numpy as np
from vagrant_moses.images import gcr, sector

from xumer.errors import ProtocolError

META_START = 0x04
META_INDEX_1571 = 0x08
SYNC_START, SYNC_CONTINUE, SYNC_END = 1, 2, 3
CHUNK = 1
CHUNK_BITS = 6
REC, INDEX_1581, KEEP = 0x0C, 0x1C, 0x14
REC_CHUNKS, INDEX_CHUNKS = 19, 7
REC_BYTES, STAMP_BYTES = 14, 5
ID_BYTES = 6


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
    """(start, end) data positions of the bytes after each sync, up to the next sync start.

    No byte arrives while a sync lasts, so the bytes from a sync's start on
    are its block's: the drive may send the block's first byte before the
    sync end.
    """
    kinds = result.meta_values & 3
    ends = result.meta_positions[kinds == SYNC_END]
    starts = result.meta_positions[kinds == SYNC_START]
    if not starts.size:
        return [(end, -1) for end in ends.tolist()]
    own = np.searchsorted(starts, ends, side="right") - 1
    first = np.where(own >= 0, starts[np.maximum(own, 0)], ends)
    nxt = own + 1
    stop = np.where(nxt < starts.size, starts[np.minimum(nxt, starts.size - 1)], -1)
    return list(zip(first.tolist(), stop.tolist()))


def decode_1571(result):
    """Decode the GCR sectors of a 1571 stream's StreamResult."""
    data = result.data
    sectors, headers, unparsed, header = {}, 0, [], None
    for index, (start, stop) in enumerate(_sync_spans(result)):
        segment = data[start : stop if stop >= 0 else len(data)]
        block, valid = gcr.decode(segment[: sector.HEADER_GCR_BYTES])
        if block.size and block[0] == sector.HEADER_ID:
            if (
                len(segment) >= sector.HEADER_GCR_BYTES
                and valid.all()
                and sector.valid_headers(block[None], valid[None])[0]
            ):
                headers += 1
                header = (int(block[3]), int(block[2]))
                continue
        if (index == 0 or header is not None) and len(segment) >= sector.DATA_GCR_BYTES:
            block, valid = gcr.decode(segment[: sector.DATA_GCR_BYTES])
            if (
                valid[: sector.DATA_CHECKED_BYTES].all()
                and block[0] == sector.DATA_ID
                and not np.bitwise_xor.reduce(block[1 : sector.DATA_CHECKED_BYTES])
            ):
                if header is None:
                    continue
                sectors.setdefault(header, block[1 : 1 + sector.SECTOR_DATA].tobytes())
                header = None
                continue
        if stop >= 0:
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

    headers = sector.header_blocks(track, np.arange(len(sectors)), disk_id)
    blocks = sector.data_blocks(np.frombuffer(b"".join(sectors), np.uint8))
    pairs = np.concatenate((headers, blocks), axis=1)
    encoded = gcr.encode(pairs).reshape(len(sectors), -1)
    for index, row in enumerate(encoded):
        for ident, block in enumerate(np.split(row, [sector.HEADER_GCR_BYTES])):
            add(sync_marks(index * 2 + ident, long_sync=ident == 1), True)
            add(block, False)
            add([sector.GAP_BYTE] * (sector.HEADER_GAP_BYTES - ident), False)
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
