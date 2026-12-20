"""The XB and SRQ transports against FakeAdapter's drive-code model."""

import pytest

from tests.helpers import FULL_CAPS, image_data
from xumer import hexfile
from xumer.adapter import Adapter
from xumer.constants import Caps, Op, Status, StatusFlag
from xumer.errors import InDataLost, NotSupported, ReplayMismatch, TransferError, XumerTimeout
from xumer.fake import FakeBackend, FakeBoard, Outcome
from xumer.fakedrive import FakeDrive
from xumer.fakefast import TRANSPORT_OPS, FastDrive
from xumer.identity import STATUS, STATUS_MAGIC
from xumer.models import Recording

TX = bytes(range(256)) * 2
FLAG_CLK2 = 1


class Counter:
    """A progress sink that adds up updates."""

    def __init__(self):
        self.total = 0

    def update(self, n):
        self.total += n


def full_board(clock):
    """A powered board whose full image has the xb and srq capabilities."""
    data = image_data(kind=1, caps=FULL_CAPS | int(Caps.xb | Caps.srq))
    board = FakeBoard(clock, image=hexfile.parse(hexfile.dump(data)))
    board.iec.powered = True
    return board


def xb_board(clock, drive=None):
    board = full_board(clock)
    drive = FastDrive(tx=bytearray(TX)) if drive is None else drive
    drive.attach(board)
    return board, drive


def opened(clock, board):
    return Adapter.open(backend=FakeBackend(clock, [board]), clock=clock)


def test_xb_needs_a_model(clock):
    board = full_board(clock)
    with opened(clock, board) as adapter:
        assert not adapter.caps & Caps.xb
        with pytest.raises(NotSupported):
            adapter.xb()
        _, status = adapter.command(Op.xb_read, in_len=8)
        assert status.code == Status.not_supported
    FastDrive().attach(board)
    with opened(clock, board) as adapter:
        assert adapter.caps & Caps.xb


def test_xb_round_trip(clock):
    board, drive = xb_board(clock)
    data = bytes((i * 13) & 0xFF for i in range(100))
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        start = clock.now
        xb.open(timeout=1.0)
        reading, writing = Counter(), Counter()
        got = xb.read(300, timeout=5.0, progress=reading)
        xb.write(data, timeout=5.0, progress=writing)
        assert xb.read(0, timeout=1.0) == b""
        xb.close(timeout=1.0)
    assert got == TX[:300]
    assert drive.rx == data
    assert (reading.total, writing.total) == (300, 100)
    assert drive.opened == 1 and not drive.is_open
    assert clock.now - start >= 300 * 67e-6


def test_xb_counts_bursts(clock):
    board, _ = xb_board(clock)
    with opened(clock, board) as adapter:
        adapter.xb().open(timeout=1.0)
        data, status = adapter.command(Op.xb_read, in_len=130)
    assert len(data) == 130
    assert (status.count, status.detail, status.flags) == (130, 3, 0)


def test_xb_without_drive_code(clock):
    board, drive = xb_board(clock)
    drive.running = False
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        with pytest.raises(XumerTimeout):
            xb.open(timeout=0.5)
        with pytest.raises(XumerTimeout) as caught:
            xb.read(10, timeout=0.5)
        assert caught.value.partial == b""
        _, status = adapter.command(Op.xb_write, out=b"x", timeout=0.5)
    assert status.code == Status.timeout
    assert status.flags & StatusFlag.retracted and status.count == 0


def test_xb_stops_mid_transfer(clock):
    board, drive = xb_board(clock, FastDrive(tx=bytearray(TX), stop_after=100))
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        xb.open(timeout=1.0)
        with pytest.raises(XumerTimeout) as caught:
            xb.read(300, timeout=1.0)
        assert caught.value.partial == TX[:64]
        drive.moved, drive.stop_after = 0, 70
        with pytest.raises(XumerTimeout) as caught:
            xb.write(TX[:200], timeout=1.0)
    assert caught.value.partial == TX[:64]
    assert drive.rx == TX[:64]


def test_xb_transfer_errors(clock):
    board, _ = xb_board(clock)
    board.models[Op.xb_write] = lambda *args: (b"", Outcome(Status.out_underrun, count=0))
    board.models[Op.xb_read] = lambda *args: (b"ab", Status.timeout)
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        resyncs = []
        adapter.resync = lambda: resyncs.append(clock.now)
        with pytest.raises(TransferError) as caught:
            xb.write(b"abc", timeout=1.0)
        assert caught.value.status.code == Status.out_underrun
        assert len(resyncs) == 1
        with pytest.raises(XumerTimeout) as caught:
            xb.read(4, timeout=1.0)
    assert caught.value.partial == b"ab"
    with pytest.raises(ValueError):
        xb.read(-1, timeout=1.0)


def test_xb_fake_verdicts(clock):
    board, _ = xb_board(clock)
    with opened(clock, board) as adapter:
        _, status = adapter.command(Op.xb_read, flags=FLAG_CLK2, in_len=8)
        assert status.code == Status.not_supported
        _, status = adapter.command(Op.srq_stream, flags=FLAG_CLK2, in_len=100)
        assert status.code == Status.bad_request
        _, status = adapter.command(Op.srq_stream, flags=FLAG_CLK2, in_len=128)
        assert status.code == Status.not_supported


def test_xb_traced_open(clock):
    board, drive = xb_board(clock)
    with opened(clock, board) as adapter:
        with adapter.traced() as log:
            adapter.xb().open(timeout=1.0)
    assert len(log.ops) == 1 and drive.is_open


def test_xb_lost_status_aborts(clock):
    board, _ = xb_board(clock)
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        xb.open(timeout=1.0)
        board.faults.add("drop_status")
        with pytest.raises(XumerTimeout) as caught:
            xb.read(40, timeout=0.5)
        assert caught.value.partial == TX[:40]
        with pytest.raises(XumerTimeout):
            xb.write(b"abc", timeout=0.5)


def srq_board(clock, drive=None):
    board = full_board(clock)
    drive = FastDrive(tx=bytearray(TX)) if drive is None else drive
    drive.attach(board, "srq")
    return board, drive


def test_srq_round_trip(clock):
    board, drive = srq_board(clock)
    with opened(clock, board) as adapter:
        assert adapter.caps & Caps.srq and not adapter.caps & Caps.xb
        with pytest.raises(ValueError):
            adapter.srq(3)
        srq = adapter.srq(2)
        srq.open(timeout=1.0)
        start = clock.now
        got = srq.read(200, timeout=1.0)
        assert drive.flags == FLAG_CLK2
        elapsed = clock.now - start
        srq.write(b"hello", timeout=1.0)
        srq.close(timeout=1.0)
        slow = adapter.srq()
        slow.open(timeout=1.0)
        start = clock.now
        slow.read(200, timeout=1.0)
        assert drive.flags == 0
    assert got == TX[:200] and drive.rx == b"hello"
    assert clock.now - start == pytest.approx(2 * elapsed)


def test_srq_sync_lost(clock):
    board, _ = srq_board(clock, FastDrive(tx=bytearray(TX), lose_after=70))
    with opened(clock, board) as adapter:
        srq = adapter.srq(2)
        srq.open(timeout=1.0)
        with pytest.raises(TransferError) as caught:
            srq.read(100, timeout=1.0)
    assert caught.value.status.code == Status.sync_lost
    assert caught.value.partial == TX[:70]


@pytest.mark.parametrize("passed, n", [(0, 200), (3, 200), (1, 64), (129, 8128)])
def test_srq_lost_in_packet(clock, passed, n):
    tx = TX * 16 + TX
    board, _ = srq_board(clock, FastDrive(tx=bytearray(tx)))
    with opened(clock, board) as adapter:
        events = []
        adapter.on_event = lambda kind, values: events.append((kind, values))
        srq = adapter.srq(2)
        srq.open(timeout=1.0)
        board.lose_in_after = passed
        start = clock.now
        with pytest.raises(InDataLost) as caught:
            srq.read(n, timeout=2.0)
        assert clock.now - start < 0.5
        assert srq.read(32, timeout=2.0) == tx[n : n + 32]
    at = passed * 32
    assert caught.value.partial == tx[:at] + tx[at + 32 : n]
    assert caught.value.status.count == n
    assert events == [("in data lost", {"op": "0x40", "bytes": 32})]


def test_command_lost_in_packet(clock):
    board, _ = srq_board(clock)
    with opened(clock, board) as adapter:
        adapter.srq(2).open(timeout=1.0)
        board.lose_in_after = 0
        with pytest.raises(InDataLost) as caught:
            adapter.command(Op.srq_read, in_len=64, timeout=1.0)
    assert caught.value.partial == TX[32:64]


def test_short_data_ending_like_another_status(clock):
    tx = bytes(16) + STATUS.pack(STATUS_MAGIC, Op.srq_read, 0, 0xFFFF, 0, 0, 0, 0)
    board, _ = srq_board(clock, FastDrive(tx=bytearray(tx), lose_after=32))
    with opened(clock, board) as adapter:
        srq = adapter.srq(2)
        srq.open(timeout=1.0)
        with pytest.raises(TransferError) as caught:
            srq.read(100, timeout=1.0)
    assert caught.value.status.code == Status.sync_lost
    assert caught.value.partial == tx


def test_client_models(clock):
    board = FakeBoard.full(clock)
    drive = FastDrive(tx=bytearray(TX))
    record = Recording(drive.model)
    ops = TRANSPORT_OPS["xb"]
    board.register(8, FakeDrive(), dict.fromkeys(ops, record))
    board.register(9, FakeDrive(), dict.fromkeys(ops, record.replay()))
    board.select(8)
    with opened(clock, board) as adapter:
        xb = adapter.xb()
        xb.open(timeout=1)
        assert xb.read(100, timeout=1) == TX[:100]
        replay = record.replay()
        board.register(9, board.iec.devices[9], dict.fromkeys(ops, replay))
        assert not replay.complete()
        xb.open(timeout=1)
        assert xb.read(100, timeout=1) == TX[:100]
        assert drive.moved == 100
        assert replay.complete()
        with pytest.raises(ReplayMismatch, match="unexpected"):
            xb.read(1, timeout=1)
    with pytest.raises(ValueError, match="invalid"):
        board.register(31, drive)
