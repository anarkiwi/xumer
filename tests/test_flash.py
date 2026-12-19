"""The flash flow against the fake bootloader, including its error paths."""

import numpy as np
import pytest

from tests.helpers import BUILD_A, BUILD_B, image_data, write_hex
from xumer import hexfile
from xumer.constants import CLAIM_RETRY_S
from xumer.errors import AdapterNotFound, Busy, DfuError, XumerTimeout
from xumer.flash import Flasher, FlashError


def flasher(backend, clock, steps=None):
    return Flasher(
        backend, clock=clock, progress=False, report=None if steps is None else steps.append
    )


def test_flash_from_app(backend, board, clock, hex_b):
    steps = []
    identity = flasher(backend, clock, steps).flash(hex_b)
    assert identity.build_id == BUILD_B
    assert [step.name for step in steps] == [
        "check hex",
        "enter",
        "erase",
        "blank check",
        "write",
        "verify",
        "start",
    ]
    assert all(step.ok for step in steps)
    assert f"was build {BUILD_A}" in steps[1].detail
    image = hexfile.load(hex_b)
    assert np.array_equal(board.flash, image.data)
    assert backend.devices()[0].ident == "1209:0001"


def test_flash_from_bootloader(backend, board, clock, hex_b):
    board.switch("bootloader", 0)
    steps = []
    flasher(backend, clock, steps).flash(hex_b)
    assert steps[1].detail == "bootloader already present"


def test_dry_run_leaves_app_running(backend, clock, hex_b):
    steps = []
    assert flasher(backend, clock, steps).flash(hex_b, dry_run=True) is None
    assert [step.name for step in steps] == ["check hex", "identify"]
    assert backend.devices()[0].ident == "1209:0001"


def test_progress_bars_run(backend, clock, hex_b, capsys):
    Flasher(backend, clock=clock, progress=True).flash(hex_b)
    err = capsys.readouterr().err
    assert "write" in err and "verify" in err


@pytest.mark.parametrize(
    "fault,error,message",
    [
        ("erase_fails", DfuError, "ERR_ERASE"),
        ("blank_fails", FlashError, "blank check"),
        ("corrupt_write", FlashError, "differs at 6 bytes"),
    ],
)
def test_failures_leave_bootloader(backend, board, clock, hex_b, fault, error, message):
    board.faults.add(fault)
    with pytest.raises(error, match=message):
        flasher(backend, clock).flash(hex_b)
    assert backend.devices()[0].ident == "03eb:2ff0"


def test_no_bootloader_appears(backend, board, clock, hex_b):
    board.faults.add("no_enter")
    start = clock.monotonic()
    with pytest.raises(XumerTimeout, match="bootloader"):
        flasher(backend, clock).flash(hex_b)
    assert clock.monotonic() - start == pytest.approx(30.0, abs=0.2)


def test_app_never_starts(backend, board, clock, hex_b):
    board.faults.add("no_start")
    with pytest.raises(XumerTimeout, match="application"):
        flasher(backend, clock).flash(hex_b)


def test_wrong_build_running(backend, board, clock, tmp_path, monkeypatch):
    path = write_hex(tmp_path / "c.hex", image_data(BUILD_B))
    real = hexfile.load(path)
    other = hexfile.parse(hexfile.dump(image_data(BUILD_A)))
    monkeypatch.setattr("xumer.flash.hexfile.load", lambda _path: real)
    flash = flasher(backend, clock)
    monkeypatch.setattr(
        flash, "program", lambda image: board.flash.__setitem__(slice(None), other.data)
    )
    with pytest.raises(FlashError, match="running build"):
        flash.flash(path)


def test_enter_only_and_states(backend, board, clock):
    flash = flasher(backend, clock)
    assert flash.enter().build_id == BUILD_A
    assert flash.state() == "bootloader"
    assert flash.enter() is None
    assert flash.start_app().build_id == BUILD_A
    board.switch("upstream", 0)
    with pytest.raises(AdapterNotFound, match="other firmware"):
        flash.enter()
    board.switch("off", 0)
    with pytest.raises(AdapterNotFound):
        flash.enter()


def test_two_bootloaders_refused(clock, board):
    from xumer.fake import FakeBackend, FakeBoard  # pylint: disable=import-outside-toplevel

    second = FakeBoard(clock, mode="bootloader", bus=2)
    board.switch("bootloader", 0)
    with pytest.raises(FlashError, match="attach only one"):
        flasher(FakeBackend(clock, [board, second]), clock).wait_for(
            lambda info: info.ident == "03eb:2ff0", 1, "bootloaders"
        )


def test_bootloader_claim_waits_out_a_probe(backend, board, clock, hex_b):
    board.claim_busy_s = 0.3
    flasher(backend, clock).flash(hex_b)
    assert np.array_equal(board.flash, hexfile.load(hex_b).data)


def test_bootloader_claim_busy_past_the_bound(backend, board, clock, hex_b):
    board.switch("bootloader", 0)
    board.present()
    board.claim_busy_s = 60
    start = clock.now
    with pytest.raises(Busy):
        flasher(backend, clock).program(hexfile.load(hex_b))
    assert clock.now - start >= CLAIM_RETRY_S
    assert all(handle.closed for handle in backend.opened)
