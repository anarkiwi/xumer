"""`xumer selftest` against the fake full image and its IEC bus."""

import pytest

from tests.helpers import full_board
from xumer.adapter import Adapter
from xumer.constants import Lines, line_names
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


@pytest.mark.parametrize("free_s, release_s", [(0.0, 0.0), (0.0005, 0.0002), (0.0003, 0.003)])
def test_presence_by_line_state(clock, free_s, release_s):
    board = full_board(clock, powered=True, drives=True, reset_answer=Lines.DATA, atn_free_s=free_s)
    board.iec.atn_release_s = release_s
    ok, test, checks = run(clock, board)
    loop = checks["loopback"].values
    assert ok and test.drives_present
    assert loop["presence"] == {"idle": True, "released": True, "answer": "DATA"}
    assert loop["RESET"]["crosstalk"] == "none" and "busy_before" not in loop["RESET"]


def test_no_drives_no_presence(clock):
    ok, test, checks = run(clock, full_board(clock, powered=True))
    loop = checks["loopback"].values
    assert ok and not test.drives_present and loop["presence"]["answer"] == "none"
    assert "drives_answer" not in loop["RESET"]


def test_held_data_is_not_presence(clock):
    board = full_board(clock, powered=True, held=Lines.DATA)
    ok, test, checks = run(clock, board)
    loop = checks["loopback"].values
    assert not ok and not test.drives_present and loop["presence"]["idle"] is False
    assert loop["CLK"]["busy_before"] == "DATA"


def test_drives_answering_reset_pass(clock):
    board = full_board(clock, powered=True, drives=True, reset_answer=Lines.DATA)
    ok, _, checks = run(clock, board)
    reset = checks["loopback"].values["RESET"]
    assert ok and reset["drives_answer"] == "DATA" and reset["crosstalk"] == "none"
    assert reset["reset"] == {"settle_s": 1.2, "attempts": 1, "lines": "none"}


@pytest.mark.parametrize("answer", [Lines.ATN, Lines.SRQ | Lines.DATA])
def test_reset_answer_on_atn_or_srq_fails(clock, answer):
    board = full_board(clock, powered=True, drives=True, reset_answer=answer)
    ok, _, checks = run(clock, board)
    reset = checks["loopback"].values["RESET"]
    assert not ok and checks["loopback"].values["failed"] == ["RESET"]
    assert reset["crosstalk"] == line_names(answer & ~Lines.DATA)


def test_reset_that_does_not_settle_fails(clock):
    board = full_board(clock, powered=True, drives=True, stick=[Lines.CLK | Lines.DATA] * 20)
    ok, _, checks = run(clock, board)
    reset = checks["loopback"].values["RESET"]
    assert not ok and "did not start" in reset["reset"]["error"]
    assert reset["reset"]["lines"] == "CLK|DATA"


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


def test_late_data_release_fails_probe(clock):
    board = full_board(clock, powered=True, drives=True)
    board.iec.atn_release_s = 0.15
    ok, _, checks = run(clock, board, no_reset=True)
    assert not ok and checks["loopback"].values["failed"] == ["presence", "ATN"]


def test_probe_releases_outputs_on_error(clock, monkeypatch):
    board = full_board(clock, powered=True, drives=True)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:

        def fail_sample():
            raise RuntimeError("sample failed")

        monkeypatch.setattr(adapter, "lines", fail_sample)
        with pytest.raises(RuntimeError, match="sample failed"):
            Selftest(adapter, clock).presence()
        assert not board.present().outputs


def test_clock_held_during_dos_attention(clock, monkeypatch):
    board = full_board(clock, powered=True, drives=True)
    edge = board.iec.atn_edge

    def require_clock(asserted, now):
        assert board.present().outputs & Lines.CLK
        edge(asserted, now)

    monkeypatch.setattr(board.iec, "atn_edge", require_clock)
    ok, _, checks = run(clock, board)
    assert ok and checks["loopback"].values["ATN"]["released"]
