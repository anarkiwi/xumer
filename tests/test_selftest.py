"""`xumer selftest` against the fake full image and its IEC bus."""

import pytest

from tests.helpers import full_board
from xumer.adapter import Adapter
from xumer.constants import Lines
from xumer.fake import FakeBackend
from xumer.selftest import Selftest, echo_sizes


def run(clock, board, **kwargs):
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        test = Selftest(adapter, clock, progress=False, sniff_s=1.0, **kwargs)
        ok = test.run()
    return ok, test, {check.name: check for check in test.checks}


def test_echo_sizes_cover_bank_boundaries():
    sizes = echo_sizes()
    assert sizes[:6] == [0, 1, 31, 32, 33, 63]
    assert {95, 96, 97, 4095, 4096}.issubset(sizes) and max(sizes) == 4096


def test_unpowered_skips_what_needs_pull_ups(clock):
    ok, test, checks = run(clock, full_board(clock))
    assert ok and test.powered is False
    assert checks["power"].values["reason"] == "bus unpowered: no pull-ups"
    assert checks["power"].values["lines"] == "ATN|CLK|DATA"
    assert checks["stuck lines"].result == "skipped"
    assert checks["loopback"].result == "skipped"
    assert checks["timer"].result == "pass"
    assert checks["echo"].values["sizes"] == len(echo_sizes())
    assert checks["report"].values["powered"] is False


def test_require_powered_fails_unpowered(clock):
    ok, _, checks = run(clock, full_board(clock), require_powered=True)
    assert not ok and checks["power"].result == "fail"


def test_powered_bus_passes(clock):
    ok, test, checks = run(clock, full_board(clock, powered=True, drives=True))
    assert ok and test.powered
    loop = checks["loopback"].values
    assert loop["drives_present"] is True
    assert loop["CLK"] == {"asserted": True, "crosstalk": "none", "release_us": 0.375}
    assert set(loop) >= {"CLK", "DATA", "SRQ", "ATN", "RESET"}


def test_no_reset_skips_reset(clock):
    ok, _, checks = run(clock, full_board(clock, powered=True), no_reset=True)
    assert ok and "RESET" not in checks["loopback"].values


@pytest.mark.parametrize(
    "iec,step,detail",
    [
        ({"held": Lines.SRQ}, "stuck lines", "SRQ"),
        ({"crosstalk": Lines.SRQ}, "loopback", "CLK"),
        ({"release_clocks": 40}, "loopback", "CLK"),
    ],
)
def test_powered_faults_fail(clock, iec, step, detail):
    ok, _, checks = run(clock, full_board(clock, powered=True, **iec))
    assert not ok and checks[step].result == "fail"
    assert detail in str(checks[step].values)


def test_clock_error_fails(clock):
    board = full_board(clock)
    board.clock_ppm = 300.0
    ok, _, checks = run(clock, board)
    assert not ok and checks["timer"].values["clock_error_ppm"] == pytest.approx(300, abs=5)


def test_outputs_left_asserted_fail_power(clock):
    board = full_board(clock)
    board.faults.add("keep_outputs")
    board.present().outputs = Lines.CLK
    ok, _, checks = run(clock, board)
    assert not ok and checks["power"].values == {"outputs": int(Lines.CLK)}


def test_errors_are_reported(clock):
    board = full_board(clock)
    board.faults.add("drop_status")
    ok, _, checks = run(clock, board)
    assert not ok and checks["error"].values["type"] == "XumerTimeout"
