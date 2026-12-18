"""The Atmel DFU frames (doc 7618) and status handling."""

import pytest

from xumer.dfu import (
    CHIP_ERASE,
    START_JUMP_0,
    Dfu,
    DfuState,
    DfuStatus,
    display,
    program_payload,
    prog_start,
)
from xumer.errors import DfuError
from xumer.fake import FakeBackend


def test_frames():
    assert prog_start(0x0100, 0x01FF) == bytes([1, 0, 0x01, 0x00, 0x01, 0xFF])
    assert display(0x0000, 0x6FFF) == bytes([3, 0, 0x00, 0x00, 0x6F, 0xFF])
    assert display(0x0020, 0x003F, blank_check=True) == bytes([3, 1, 0, 0x20, 0, 0x3F])
    assert CHIP_ERASE == bytes([4, 0, 0xFF])
    assert START_JUMP_0 == bytes([4, 3, 1, 0, 0])


def test_program_payload_layout():
    payload = program_payload(0x00AF, b"\x11\x22")
    assert payload[:6] == bytes([1, 0, 0x00, 0xAF, 0x00, 0xB0])
    assert payload[6:32] == bytes(26)
    assert payload[32 : 32 + 15] == bytes(15)
    assert payload[47:49] == b"\x11\x22"
    assert payload[49:] == bytes(16)


def open_dfu(board, clock):
    board.switch("bootloader", 0)
    backend = FakeBackend(clock, [board])
    handle = backend.open(backend.devices()[0])
    return Dfu(handle, clock, 0.5)


def test_security_then_erase(board, clock):
    dfu = open_dfu(board, clock)
    with pytest.raises(DfuError, match="ERR_WRITE"):
        dfu.read(0, 16)
    dfu.erase()
    assert dfu.blank_check(0, 0x6FFF)
    dfu.program(0x40, b"\xa5" * 32)
    assert not dfu.blank_check(0, 0x6FFF)
    assert dfu.read(0x40, 32).tolist() == [0xA5] * 32
    assert dfu.get_status()[0] == DfuStatus.OK


def test_busy_is_polled(board, clock):
    board.faults.add("busy_once")
    dfu = open_dfu(board, clock)
    before = clock.monotonic()
    dfu.erase()
    assert clock.monotonic() - before == pytest.approx(0.005)


def test_error_status_is_cleared(board, clock):
    board.faults.add("erase_fails")
    dfu = open_dfu(board, clock)
    with pytest.raises(DfuError) as caught:
        dfu.erase()
    assert caught.value.status == DfuStatus.ERR_ERASE
    assert dfu.get_status()[2] == DfuState.DFU_IDLE


def test_still_busy_times_out(board, clock, monkeypatch):
    dfu = open_dfu(board, clock)
    monkeypatch.setattr(dfu, "get_status", lambda timeout=None: (0, 100, DfuState.DFU_DNBUSY))
    with pytest.raises(DfuError, match="busy"):
        dfu.wait_status("x", timeout=1.0)


def test_short_status_and_read(board, clock, monkeypatch):
    dfu = open_dfu(board, clock)
    dfu.erase()
    monkeypatch.setattr(dfu.handle, "control_in", lambda *args: b"\0\0")
    with pytest.raises(DfuError, match="GETSTATUS"):
        dfu.get_status()
    with pytest.raises(DfuError, match="read"):
        dfu.read(0, 16)


def test_abort_and_out_of_range(board, clock):
    dfu = open_dfu(board, clock)
    dfu.erase()
    with pytest.raises(DfuError, match="ERR_ADDRESS"):
        dfu.program(0x6FF0, b"\0" * 32)
    dfu.abort()
    assert dfu.get_status()[2] == DfuState.DFU_IDLE
