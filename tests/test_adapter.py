"""Discovery, identify and bulk framing against the fake device layer."""

import pytest

from tests.helpers import identify_bytes
from xumer.adapter import STALE_PACKETS, STALE_WAIT_S, Adapter, Pending, candidates
from xumer.constants import CLAIM_POLL_S, CLAIM_RETRY_S, Op, Status
from xumer.errors import (
    AdapterNotFound,
    Busy,
    Disconnected,
    InBootloader,
    NotSupported,
    ProtocolError,
    Stalled,
    XumerTimeout,
)
from xumer.fake import FakeBackend, FakeBoard
from xumer.identity import parse_identify


def test_open_identifies(backend):
    with Adapter.open(backend=backend) as adapter:
        assert adapter.identity.serial == "0123456789ABCDEF0123"
        assert adapter.identity.image_kind_name == "minimal"
        assert adapter.identify().build_id == adapter.identity.build_id
    assert not backend.closed


def test_wrong_product_is_skipped_without_requests(backend, board, clock):
    board.product = "something else"
    board.switch("app", 0)
    with pytest.raises(AdapterNotFound):
        Adapter.open(backend=backend)
    assert all(handle.closed for handle in backend.opened)
    assert not board.present().identified
    assert board.present().queue == []
    del clock


def test_wrong_magic_is_not_xumer(backend, board):
    board.faults.add("bad_magic")
    with pytest.raises(ProtocolError, match="not xumer"):
        Adapter.open(backend=backend)
    assert all(handle.closed for handle in backend.opened)


def test_stalled_identify(backend, board):
    board.faults.add("identify_stall")
    with pytest.raises(Stalled):
        Adapter.open(backend=backend)


def test_bootloader_only_and_nothing(clock, board):
    board.switch("bootloader", 0)
    with pytest.raises(InBootloader):
        Adapter.open(backend=FakeBackend(clock, [board]))
    with pytest.raises(AdapterNotFound):
        Adapter.open(backend=FakeBackend(clock, []))


def test_serial_selects_among_several(clock, board):
    other = FakeBoard(clock, serial="FFFF", bus=2)
    other.flash[:] = board.flash
    other.switch("app", 0)
    backend = FakeBackend(clock, [board, other])
    with pytest.raises(AdapterNotFound, match="several"):
        Adapter.open(backend=backend)
    with Adapter.open("FFFF", backend=backend) as adapter:
        assert adapter.identity.serial == "FFFF"
    with pytest.raises(AdapterNotFound):
        Adapter.open("nope", backend=backend)


def test_protocol_major_mismatch(clock, board):
    board.flash[700:764] = list(identify_bytes(major=3))
    board.switch("app", 0)
    with pytest.raises(NotSupported) as caught:
        Adapter.open(backend=FakeBackend(clock, [board]))
    assert caught.value.identity.protocol == (3, 1)


def test_spec_digest_mismatch_warns(clock, board):
    board.flash[700:764] = list(identify_bytes(digest=b"\1" * 8))
    board.switch("app", 0)
    with pytest.warns(UserWarning, match="spec digest"):
        Adapter.open(backend=FakeBackend(clock, [board])).close()


def test_bulk_command_is_not_supported(backend):
    with Adapter.open(backend=backend) as adapter:
        data, status = adapter.command(Op.echo, out=b"abc", in_len=3)
        assert data == b""
        assert status.code == Status.not_supported
        _, second = adapter.command(Op.bus_reset, params=b"\x64\x00\x00\x00")
        assert second.tag == status.tag + 1
        with pytest.raises(ValueError):
            adapter.command(Op.echo, params=b"\0" * 9)


def test_bulk_before_identify_and_version(backend, board):
    info = backend.devices()[0]
    adapter = Adapter(backend.open(info), parse_identify(identify_bytes()))
    _, status = adapter.command(Op.echo)
    assert status.name == "not_identified"
    board.present().identified = True
    _, status = adapter.command(Op.echo)
    assert status.name == "version"


def test_missing_status_aborts_and_times_out(backend, board):
    with Adapter.open(backend=backend) as adapter:
        board.faults.add("drop_status")
        with pytest.raises(XumerTimeout):
            adapter.command(Op.echo, timeout=0.1)


def test_status_for_another_command(backend, board):
    with Adapter.open(backend=backend) as adapter:
        board.present().queue.append((0.0, b"XS\x01\x05\x63\x00" + b"\0" * 10))
        board.faults.add("drop_status")
        with pytest.raises(ProtocolError, match="tag"):
            adapter.command(Op.echo)


STALE = b"XS\x41\x01\xb4\xb2" + b"\0" * 10


def test_open_drops_a_stale_status(backend, board, clock):
    board.present().queue.append((0.0, STALE))
    with Adapter.open(backend=backend) as adapter:
        assert adapter.stale == 1
        assert adapter.command(Op.echo)[1].op == Op.echo
    board.present().queue.extend([(0.0, STALE)] * (STALE_PACKETS + 1))
    start = clock.now
    with Adapter.open(backend=backend, clock=clock) as adapter:
        assert adapter.stale == STALE_PACKETS
        assert clock.now - start < STALE_WAIT_S
    with Adapter.open(backend=backend) as adapter:
        assert adapter.stale == 1


def test_mismatch_resyncs(backend, board):
    with Adapter.open(backend=backend) as adapter:
        board.present().queue.extend([(0.0, STALE), (0.0, STALE)])
        with pytest.raises(ProtocolError, match="tag 45748"):
            adapter.command(Op.echo)
        assert adapter.command(Op.echo)[1].op == Op.echo


def test_status_deadline_covers_the_whole_command(backend, clock):
    with Adapter.open(backend=backend, clock=clock) as adapter:
        pending = adapter.send(Op.echo, timeout=1.0)
        assert adapter.left(pending) == pytest.approx(1.0 + adapter.timeout)
        clock.sleep(1.0 + adapter.timeout)
        with pytest.raises(XumerTimeout, match="no status in time"):
            adapter.left(pending)
        with pytest.raises(XumerTimeout, match="no status in time"):
            adapter.receive_in(pending, 4, chunk=4)
        assert adapter.left(Pending(Op.echo, 1, clock.now + 0.25)) == pytest.approx(0.25)


def test_abort_reply(backend, board):
    with Adapter.open(backend=backend) as adapter:
        assert not adapter.abort().was_running
        board.present().queue.append((1e9, b"pending"))
        assert adapter.abort().was_running


def test_enter_dfu_and_reboot(backend, board, clock):
    with Adapter.open(backend=backend) as adapter:
        adapter.enter_dfu()
        with pytest.raises(Disconnected):
            adapter.identify()
    assert backend.devices() == []
    clock.sleep(board.dfu_delay)
    assert backend.devices()[0].ident == "03eb:2ff0"
    board.switch("app", 0)
    with Adapter.open(backend=backend) as adapter:
        adapter.reboot()
    clock.sleep(board.reboot_delay)
    with Adapter.open(backend=backend) as adapter:
        assert adapter.identity.reset_cause == 0x08


def test_candidates_skip_unreadable_strings(backend, board, monkeypatch):
    board.product = None
    board.switch("app", 0)
    assert not candidates(backend)

    def unreadable(_self):
        raise Disconnected("gone")

    monkeypatch.setattr("xumer.fake.FakeHandle.product", unreadable)
    assert not candidates(backend)


def test_claim_retries_while_busy(backend, board, clock):
    board.claim_busy_s = 0.12
    start = clock.now
    with Adapter.open(backend=backend, clock=clock) as adapter:
        assert adapter.identity.serial == "0123456789ABCDEF0123"
    assert 0.12 <= clock.now - start <= 0.12 + CLAIM_POLL_S


def test_claim_busy_at_the_bound_raises(backend, board, clock):
    board.claim_busy_s = 60
    start = clock.now
    with pytest.raises(Busy):
        Adapter.open(backend=backend, clock=clock)
    assert clock.now - start == pytest.approx(CLAIM_RETRY_S, abs=CLAIM_POLL_S)
    assert all(handle.closed for handle in backend.opened)


def test_command_slot(backend):
    with Adapter.open(backend=backend) as adapter:
        pending = adapter.send(Op.echo)
        with pytest.raises(Busy, match="pending"):
            adapter.send(Op.echo)
        assert adapter.receive_status(pending).tag == pending.tag
        assert adapter.command(Op.echo)[1].op == Op.echo


@pytest.mark.parametrize("length", [-1, 1 << 32])
def test_bulk_length_limits(backend, length):
    with Adapter.open(backend=backend) as adapter:
        with pytest.raises(ValueError, match="32-bit"):
            adapter.send(Op.echo, in_len=length)
        with pytest.raises(ValueError, match="32-bit"):
            adapter.send(Op.echo, out_len=length)
        assert adapter.command(Op.echo)[1].tag == 1
