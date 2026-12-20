"""The capture stream: framing, the queued IN reads and srq_stream against FakeAdapter."""

import numpy as np
import pytest

from tests.helpers import FULL_CAPS, USB1, Wire, image_data
from tests.test_fast import Counter, opened
from xumer import errors, hexfile, stream
from xumer.backend import DeviceInfo, Handle, LibusbHandle
from xumer.constants import Caps, EP_IN, Op
from xumer.errors import NotSupported, ProtocolError, TransferError, XumerTimeout
from xumer.fake import FakeBoard
from xumer.fakefast import StreamDrive

UNIT = stream.UNIT
END = stream.DRIVE_ENDS


def sample(n, seed=1):
    """n payload bytes with random metadata flags; metadata never a drive end."""
    rng = np.random.default_rng(seed)
    payload = rng.integers(0, 256, n, dtype=np.uint8)
    meta = rng.random(n) < 0.2
    payload[meta & np.isin(payload, list(END))] = 0
    return payload, meta


def reference(payload, meta):
    """(data, positions, values) by a per-byte walk."""
    data, positions, values = [], [], []
    for byte, flag in zip(payload.tolist(), meta.tolist()):
        if flag:
            positions.append(len(data))
            values.append(byte)
        else:
            data.append(byte)
    return data, positions, values


@pytest.mark.parametrize("n", [0, 1, 54, 55, 56, 110, 300, 256 * 55 + 3])
def test_round_trip(n):
    payload, meta = sample(n)
    raw = stream.encode(payload, meta, "timeout")
    assert len(raw) == (-(-n // stream.PAYLOAD) + 1) * UNIT
    result = stream.parse(np.frombuffer(raw, dtype=np.uint8))
    data, positions, values = reference(payload, meta)
    assert result.data.tolist() == data
    assert result.meta_positions.tolist() == positions
    assert result.meta_values.tolist() == values
    assert (result.payload_count, result.meta_count) == (n, int(meta.sum()))
    assert result.units == -(-n // stream.PAYLOAD)
    assert result.status == "timeout" and result.drive_end is None
    assert result.raw == raw


def test_drive_end():
    payload, meta = sample(100)
    payload[-1], meta[-1] = 0x48, True
    result = stream.parse(stream.encode(payload, meta, "done"))
    assert result.status == "done" and result.drive_end == "atn"
    assert result.meta_values[-1] == 0x48


def corrupt(raw, offset, value):
    buf = bytearray(raw)
    buf[offset] = value
    return bytes(buf)


def test_parse_errors():
    payload, meta = sample(120)
    raw = stream.encode(payload, meta, "done")
    tail = 3 * UNIT
    cases = [
        raw[:-1],
        b"",
        raw[:-UNIT],
        corrupt(raw, stream.TAG, 54),
        corrupt(raw, stream.TAG, 0),
        corrupt(raw, UNIT + stream.SEQ, 5),
        corrupt(raw, tail, 9),
        corrupt(raw, tail + 4, 1),
        corrupt(raw, UNIT + stream.BITMAP.start + 6, 0x80),
    ]
    for bad in cases:
        with pytest.raises(ProtocolError):
            stream.parse(bad)


def test_in_len_for():
    assert stream.in_len_for(0) == 2 * UNIT
    assert stream.in_len_for(55) == 2 * UNIT
    assert stream.in_len_for(56) == 3 * UNIT


class Line(Handle):
    """A Handle whose bulk IN reads come from a list."""

    info = DeviceInfo(1, 2, 3, 4)

    def __init__(self, reads):
        self.reads = list(reads)

    def bulk_in(self, endpoint, length, timeout):
        return self.reads.pop(0)[:length]

    def product(self):
        return None

    serial = product

    def claim(self, interface=0):
        return None

    release = claim

    def control_in(self, request_type, request, value, index, length, timeout):
        return b""

    def control_out(self, request_type, request, value, index, data, timeout):
        return 0

    def bulk_out(self, endpoint, data, timeout):
        return 0

    def close(self):
        return None

    def clear_halt(self, endpoint, timeout):
        return 0


def test_queued_reads_default():
    counter = Counter()
    line = Line([b"a" * 8, b"b" * 3, b"status"])
    data, after = line.bulk_in_queued(
        0x82, [8, 8, 8], 16, inflight=4, timeout=1.0, on_data=counter.update
    )
    assert (data, after, counter.total) == (b"a" * 8 + b"b" * 3, None, 11)
    assert line.reads == [b"status"]
    assert Line([b"x" * 4]).bulk_in_queued(0x82, [4], 16, inflight=2, timeout=1.0) == (
        b"x" * 4,
        None,
    )


def queued(replies, sizes, inflight=3):
    wire = Wire(replies)
    handle = LibusbHandle(USB1, DeviceInfo(1, 2, 3, 4), wire, wire, wire.clock)
    return wire, handle.bulk_in_queued(0x82, sizes, 16, inflight=inflight, timeout=1.0)


def test_queued_reads_libusb():
    ok = USB1.TRANSFER_COMPLETED
    wire, got = queued([(ok, b"a" * 8), (ok, b"b" * 2), (ok, b"status")], [8] * 5)
    assert got == (b"a" * 8 + b"b" * 2, b"status")
    assert wire.most == 3 and wire.cancelled == 1
    wire, got = queued([(ok, b"a" * 8), (ok, b""), (ok, b"status")], [8] * 8, inflight=6)
    assert got == (b"a" * 8, b"status")
    assert wire.most == 6 and wire.cancelled == 4
    wire, got = queued([(ok, b"a" * 8), (ok, b"b" * 8), (ok, b"s" * 16)], [8, 8], inflight=8)
    assert got == (b"a" * 8 + b"b" * 8, b"s" * 16)
    wire, got = queued([(ok, b"")], [8], inflight=1)
    assert got == (b"", None)


@pytest.mark.parametrize(
    "status, error",
    [
        (USB1.TRANSFER_TIMED_OUT, errors.XumerTimeout),
        (USB1.TRANSFER_NO_DEVICE, errors.Disconnected),
        (USB1.TRANSFER_STALL, errors.Stalled),
        (USB1.TRANSFER_ERROR, errors.XumerError),
    ],
)
def test_queued_read_failures(status, error):
    with pytest.raises(error):
        queued([(status, b"")], [8, 8], inflight=2)


def stream_board(clock, drive=None, caps=Caps.stream):
    data = image_data(kind=1, caps=FULL_CAPS | int(caps))
    board = FakeBoard(clock, image=hexfile.parse(hexfile.dump(data)))
    board.iec.powered = True
    if drive is not None:
        drive.attach(board)
    return board


def drive_stream(n, end_value=0x40):
    payload, meta = sample(n)
    if end_value is not None:
        payload[-1], meta[-1] = end_value, True
    return StreamDrive(payload=payload.tobytes(), meta=tuple(meta))


def test_srq_stream(clock):
    drive = drive_stream(5000)
    with opened(clock, stream_board(clock, drive)) as adapter:
        counter = Counter()
        start = clock.now
        result = adapter.srq_stream(6000, timeout=1.0, progress=counter)
    data, positions, values = reference(
        np.frombuffer(drive.payload, dtype=np.uint8), np.array(drive.meta)
    )
    assert result.data.tolist() == data
    assert result.meta_positions.tolist() == positions
    assert result.meta_values.tolist() == values
    assert result.drive_end == "done" and result.status == "done"
    assert counter.total == len(result.raw)
    assert clock.now - start == pytest.approx(5000 * 20e-6, abs=0.05)


def test_srq_stream_ends(clock):
    drive = drive_stream(5000)
    drive.stop_after = 300
    board = stream_board(clock, drive)
    with opened(clock, board) as adapter:
        with pytest.raises(TransferError) as caught:
            adapter.srq_stream(6000, timeout=1.0)
        assert caught.value.partial.status == "timeout"
        assert caught.value.partial.payload_count == 300
        drive.stop_after = None
        with pytest.raises(TransferError) as caught:
            adapter.srq_stream(1000, timeout=1.0)
        assert caught.value.partial.status == "truncated"
        drive.end = "overrun"
        drive.payload = drive.payload[:500]
        with pytest.raises(TransferError) as caught:
            adapter.srq_stream(1000, timeout=1.0)
        assert caught.value.partial.status == "overrun"
        drive.running = False
        with pytest.raises(XumerTimeout):
            adapter.srq_stream(1000, timeout=0.5)
    assert drive.runs == 3


def test_srq_stream_needs_a_model(clock):
    with opened(clock, stream_board(clock)) as adapter:
        assert not adapter.caps & Caps.stream
        with pytest.raises(NotSupported):
            adapter.srq_stream(100, timeout=1.0)


@pytest.mark.parametrize("limit, passed", [(6000, 0), (1000, 2), (6000, 129)])
def test_stream_packet_loss(clock, limit, passed):
    board = stream_board(clock, drive_stream(5000))
    with opened(clock, board) as adapter:
        board.lose_in_after = passed
        with pytest.raises(errors.InDataLost) as caught:
            adapter.srq_stream(limit, timeout=1.0)
        assert caught.value.status.count == len(caught.value.partial) + 32
        assert adapter.srq_stream(6000, timeout=1.0).status == "done"


def test_queued_short_packet_includes_status():
    ok = USB1.TRANSFER_COMPLETED
    part = bytes(32) + bytes(16)
    wire, got = queued([(ok, part)], [64, 64])
    assert got == (part, None)
    assert wire.cancelled == 2


@pytest.mark.parametrize("read", [32, 4096])
def test_lost_stream_packet_with_prefix(clock, read):
    board = stream_board(clock, drive_stream(500))
    with opened(clock, board) as adapter:
        size = stream.in_len_for(600)
        pending = adapter.send(Op.srq_stream, flags=1, in_len=size, timeout=1.0)
        board.lose_in_after = 2
        first = adapter.handle.bulk_in(EP_IN, read, adapter.left(pending))
        remaining = size - read if len(first) == read else 0
        with pytest.raises(errors.InDataLost) as caught:
            adapter.receive_queued(pending, remaining, prefix=first)
        assert caught.value.partial.startswith(first)
        assert caught.value.status.count == len(caught.value.partial) + 32
