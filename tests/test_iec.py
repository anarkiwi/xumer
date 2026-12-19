"""Iec ops against fake drives: addressing, data, errors and the safety refusals."""

import pytest

from tests.helpers import drive_board, full_board
from xumer.adapter import Adapter
from xumer.constants import Caps, Lines, Op
from xumer.errors import (
    BusBusy,
    DeviceNotPresent,
    NotSupported,
    SafetyRefused,
    TransferError,
)
from xumer.fake import FakeBackend
from xumer.stage2 import CountingBackend


def opened(clock, board):
    backend = CountingBackend(FakeBackend(clock, [board]))
    return Adapter.open(backend=backend, clock=clock), backend.counter


def test_listen_write_and_talk_read(clock):
    board = drive_board(clock)
    adapter, _ = opened(clock, board)
    with adapter:
        iec = adapter.iec
        iec.open(8, 2, b"#")
        iec.listen(8, 15)
        assert iec.write(b"U1:2 0 18 0") == len(b"U1:2 0 18 0")
        iec.unlisten()
        iec.talk(8, 2)
        data, eoi = iec.read(256)
        iec.untalk()
        iec.close(8, 2)
    drive = board.iec.devices[8]
    assert data == drive.disk.sector(18, 0) and eoi
    assert drive.commands[-1] == b"U1:2 0 18 0"
    assert drive.status[0] == 0


def test_read_in_pieces_and_without_eoi(clock):
    board = drive_board(clock)
    with opened(clock, board)[0] as adapter:
        adapter.iec.talk(10, 15)
        first, eoi = adapter.iec.read(4)
        rest, last = adapter.iec.read()
        adapter.iec.untalk()
    assert first == b"73, " and not eoi
    assert rest.startswith(b"CBM DOS V2.6 1541") and last


def test_atn_after_modes(clock):
    board = drive_board(clock)
    with opened(clock, board)[0] as adapter:
        adapter.iec.atn(bytes([0x48, 0x6F]), after="listener")
        data, eoi = adapter.iec.read()
        adapter.iec.atn(b"\x5f", after="release")
        adapter.iec.atn(bytes([0x28, 0x6F]))
        adapter.iec.write(b"I")
        adapter.iec.unlisten()
        with pytest.raises(ValueError):
            adapter.iec.atn(b"\x3f", after="sideways")
        with pytest.raises(ValueError):
            adapter.iec.atn(b"")
    assert data.startswith(b"73,") and eoi
    assert board.iec.devices[8].commands == [b"I"]


def test_absent_devices(clock):
    board = drive_board(clock, {8: "1541"})
    with opened(clock, board)[0] as adapter:
        with pytest.raises(DeviceNotPresent):
            adapter.iec.talk(12, 15)
        with pytest.raises(DeviceNotPresent):
            adapter.iec.listen(12, 0)
        adapter.iec.listen(12)
        with pytest.raises(DeviceNotPresent):
            adapter.iec.write(b"abc")
        with pytest.raises(TransferError) as err:
            adapter.iec.read()
        assert err.value.status.code == 3
        assert [info.device for info in adapter.dos.drives(range(8, 13), hash_rom=False)] == [8]
    empty = full_board(clock, powered=True)
    with opened(clock, empty)[0] as adapter:
        with pytest.raises(DeviceNotPresent):
            adapter.iec.listen(8)


def test_unpowered_bus_is_busy(clock):
    with opened(clock, full_board(clock))[0] as adapter:
        with pytest.raises(BusBusy, match="bus unpowered"):
            adapter.iec.listen(8)


def test_nothing_to_say_is_a_frame_error_before_any_byte(clock):
    board = drive_board(clock, {8: "1541"})
    with opened(clock, board)[0] as adapter:
        adapter.iec.talk(8, 3)
        with pytest.raises(TransferError) as err:
            adapter.iec.read()
        assert err.value.status.code == 3 and err.value.status.count == 0


def test_argument_checks(clock):
    with opened(clock, drive_board(clock))[0] as adapter:
        iec = adapter.iec
        for call in (
            lambda: iec.listen(3),
            lambda: iec.talk(31),
            lambda: iec.open(8, 16, b"x"),
            lambda: iec.close(8, None),
            lambda: iec.read(0),
        ):
            with pytest.raises(ValueError):
                call()


@pytest.mark.parametrize(
    "call",
    [
        lambda iec: iec.open(8, 2, b"FILE,S,W"),
        lambda iec: iec.open(8, 2, b"FILE,P,A"),
        lambda iec: iec.open(8, 2, b"FILE,S,M"),
        lambda iec: iec.open(8, 2, b"@0:FILE"),
        lambda iec: iec.open(8, 1, b"FILE"),
        lambda iec: iec.open(8, 15, b"N0:DISK,ID"),
        lambda iec: iec.listen(8, 1),
        lambda iec: iec.atn(bytes([0x28, 0xF1])),
        lambda iec: iec.atn(bytes([0x28, 0x61])),
    ],
)
def test_refused_before_any_bulk_command(clock, call):
    adapter, counter = opened(clock, drive_board(clock))
    with adapter:
        before = counter["bulk_out"]
        with pytest.raises(SafetyRefused):
            call(adapter.iec)
        assert counter["bulk_out"] == before


def test_command_channel_write_is_checked(clock):
    board = drive_board(clock)
    with opened(clock, board)[0] as adapter:
        adapter.dos.drives([8], hash_rom=False)
        adapter.iec.listen(8, 15)
        with pytest.raises(SafetyRefused):
            adapter.iec.write(b"S0:FILE")
        adapter.iec.write(b"S0:FILE", allow_disk_write=True, confirm=True)
        adapter.iec.unlisten()
        board.iec.devices[8].write_protected = True
        board.iec.devices[8].reset()
        board.iec.devices[8]._sense()  # pylint: disable=protected-access
        adapter.iec.listen(8, 15)
        with pytest.raises(Exception, match="WRITE PROTECT"):
            adapter.iec.write(b"S0:FILE", allow_disk_write=True, confirm=True)
    assert board.iec.devices[8].commands[-1] == b"M-R\x00\x1c\x01"


def test_iec_needs_the_capability(clock):
    board = drive_board(clock)
    with opened(clock, board)[0] as adapter:
        adapter.caps &= ~Caps.iec
        with pytest.raises(NotSupported):
            adapter.iec.unlisten()


def test_fake_checks_iec_parameters(clock):
    with opened(clock, drive_board(clock))[0] as adapter:
        for op, params in (
            (Op.iec_listen, b"\x1f\x00"),
            (Op.iec_talk, b"\x08\x20"),
            (Op.iec_open, b"\x08\x10"),
            (Op.iec_atn, b"\x03"),
        ):
            _, status = adapter.command(op, params=params)
            assert status.name == "bad_request"
        _, status = adapter.command(Op.iec_read, out=b"x", in_len=4)
        assert status.name == "bad_request"
        _, status = adapter.command(Op.echo, flags=0x80, out=b"x", in_len=12)
        assert status.name == "not_supported"
        _, status = adapter.command(Op.iec_unlisten, flags=0x80, in_len=8)
        assert status.name == "bad_request"


def test_held_role_ends_at_the_next_non_iec_command(clock):
    board = drive_board(clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), clock=clock, raw=True) as adapter:
        adapter.set_lines(assert_=Lines.ATN)
        adapter.iec.listen(8, 15)
        assert adapter.line_state().outputs == Lines.CLK
        adapter.echo(b"x")
        assert adapter.line_state().outputs == Lines(0)
        adapter.iec.talk(8, 15)
        assert adapter.line_state().outputs == Lines.DATA
        assert adapter.set_lines(assert_=Lines.CLK) == Lines.CLK
        adapter.set_lines(release=Lines.CLK)
        adapter.iec.listen(8, 15)
        board.iec.devices.clear()
        with pytest.raises(DeviceNotPresent):
            adapter.iec.listen(9, 15)
        assert adapter.line_state().outputs == Lines(0)
