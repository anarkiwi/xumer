"""RESET pulse filtering, threshold crossings and drive-local boot ownership."""

import math

import pytest

from tests.test_emubus import ROM_SETS, stock_roms
from xumer.adapter import RESET_ATTEMPTS, Adapter
from xumer.emubus import C, D, R, EmuBus
from xumer.emuraw import EmuBoard
from xumer.emureset import ResetCircuit
from xumer.errors import ResetFailed
from xumer.fake import FakeBackend


def test_divider():
    circuit = ResetCircuit(3000, 10, falling=1.5, rising=2.5, series=1000)
    # 3 kΩ and 1 kΩ divide 5 V to 1.25 V with a parallel resistance of 750 Ω.
    assert circuit.voltage(True, 5, 7500 * math.log(2)) == pytest.approx(3.125)
    assert circuit.delay(True, 5) == pytest.approx(7500 * math.log(15))
    assert circuit.delay(False, 0) == pytest.approx(30000 * math.log(2))
    with pytest.raises(ValueError, match="threshold"):
        ResetCircuit(3000, 10, series=3000)


def test_short_pulses_and_checkpoint():
    bus = EmuBus.build(stock_roms(), models={8: "1571"})
    drive = bus.drives[8]
    bus.put(R)
    bus.idle(100)
    assert bus.lines() == R
    bus.put(0)
    bus.idle(10000)
    assert not drive.halted and bus.lines() == 0
    bus.put(R)
    bus.idle(3000)
    bus.put(0)
    assert not drive.halted
    checkpoint = bus.save()
    bus.idle(500000)
    bus.put(R)
    bus.idle(3000)
    assert not drive.halted
    bus.load(checkpoint)
    bus.idle(100)
    bus.put(R)
    assert bus.wait(C | D, C | D, 3000) == R | C | D
    assert drive.halted and drive.peek(0x1802) == 0


@pytest.mark.parametrize("roms", ROM_SETS)
def test_board_release_order(roms):
    bus = EmuBus.build(roms())
    bus.put(R)
    bus.idle(500000)
    assert bus.lines() == R | C | D
    assert all(d.halted and d.drive_lines["clk"] for d in bus.drives.values())
    bus.put(0)
    start = bus.t
    bus.idle(20000)
    assert bus.reset_state.held == {8, 9}
    assert bus.drives[10].drive_lines["data"] and not bus.drives[10].drive_lines["clk"]
    bus.idle(40000)
    assert bus.reset_state.held == {8}
    assert not bus.drives[9].drive_lines["clk"] and not bus.drives[9].drive_lines["data"]
    saved = bus.save()
    assert bus.wait(C, 0, 50000) == D
    clk = bus.t
    # R32/C28 at the nominal rising threshold, then the 1571 ROM enables DDRB.
    crossing = -4700 * 47 * math.log1p(-1.6 / 5)
    assert crossing < clk - start < crossing + 100
    bus.idle(700000)
    assert bus.lines() == D and bus.drives[10].drive_lines["data"]
    assert not bus.drives[8].drive_lines["data"]
    assert bus.wait(C | D, 0, 500000) == 0
    bus.load(saved)
    assert bus.wait(C, 0, 50000) == D
    assert bus.t == clk


def test_reassert_during_charge():
    bus = EmuBus.build(stock_roms(), models={9: "1581"})
    bus.put(R)
    bus.idle(500000)
    bus.put(0)
    bus.idle(30000)
    bus.put(R)
    bus.idle(10000)
    bus.put(0)
    assert bus.wait(C, 0, 30000) is None
    assert bus.drives[9].halted and bus.lines() == C | D
    assert bus.wait(C | D, 0, 30000) == 0


def test_slow_start():
    slow = ResetCircuit(4700, 470)
    with pytest.raises(ValueError, match="absent drive"):
        EmuBus.build(stock_roms(), models={8: "1571"}, reset_circuits={9: slow})
    bus = EmuBus.build(stock_roms(), models={8: "1571"}, reset_circuits={8: slow})
    bus.put(R)
    bus.idle(500000)
    bus.put(0)
    assert bus.wait(C, 0, 500000) is None
    assert bus.lines() == C | D and bus.drives[8].halted
    assert bus.wait(C, 0, 500000) == D


def test_raw_reset(clock):
    board = EmuBoard.on_bus(EmuBus.build(stock_roms()), clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        assert adapter.reset_bus(settle=None).lines == C | D
        assert not adapter.line_state().outputs
        assert adapter.wait_lines(C, 0, timeout=0.5) == D
        assert adapter.wait_lines(C | D, 0, timeout=2) == 0
        assert adapter.echo(b"ready") == b"ready"


def test_persistent_clk_timeout(clock):
    bus = EmuBus.build(stock_roms(), reset_circuits={8: ResetCircuit(4700, 470)})
    board = EmuBoard.on_bus(bus, clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        with pytest.raises(ResetFailed, match="boot did not start") as failure:
            adapter.reset_bus()
        assert failure.value.failed == tuple((n, C | D) for n in range(1, RESET_ATTEMPTS + 1))
        assert failure.value.lines == C | D
        assert not adapter.line_state().outputs
        assert adapter.wait_lines(C | D, 0, timeout=2) == 0
        assert adapter.echo(b"ready") == b"ready"


def test_clk_released_before_deadline(clock):
    bus = EmuBus.build(stock_roms(), reset_circuits={9: ResetCircuit(2700, 470)})
    board = EmuBoard.on_bus(bus, clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        result = adapter.reset_bus()
        crossing = -2700 * 470e-6 * math.log1p(-1.6 / 5)
        assert crossing <= result.clk_s < 0.5
        assert result.attempts == 1 and not result.failed
        assert result.settle_s > 0.5 and result.lines == 0
