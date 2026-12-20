"""Run host selftest through USB framing with DOS ROMs on the raw lines."""

import pytest

from tests.test_emubus import ROM_SETS
from tests.test_selftest import run
from xumer.adapter import Adapter
from xumer.constants import Lines
from xumer.emubus import D, EmuBus
from xumer.emuraw import EmuBoard
from xumer.fake import FakeBackend
from xumer.selftest import IDLE_S


@pytest.mark.parametrize("roms", ROM_SETS)
def test_shared_loopback(clock, roms):
    bus = EmuBus.build(roms())
    board = EmuBoard.on_bus(bus, clock)
    ok, test, checks = run(clock, board, require_powered=True)
    assert ok, test.summary()
    loop = checks["loopback"].values
    assert loop["presence"] == {"idle": True, "answer": "DATA", "released": True}
    assert loop["drives_present"] and loop["ATN"]["released"]
    assert loop["RESET"]["reset"]["lines"] == "none"
    assert not bus.out and not bus.settled()


@pytest.mark.parametrize("roms", ROM_SETS)
def test_atn_alone_loses_answer(clock, roms):
    bus = EmuBus.build(roms())
    board = EmuBoard.on_bus(bus, clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        adapter.set_lines(assert_=Lines.ATN)
        assert adapter.lines() & Lines.DATA
        assert bus.wait(D, 0, IDLE_S * 1e6) is not None
        assert adapter.lines() == Lines.ATN
        adapter.set_lines(release=Lines.ATN)


@pytest.mark.parametrize("roms", ROM_SETS)
def test_wait_releases_clock(clock, roms):
    bus = EmuBus.build(roms())
    board = EmuBoard.on_bus(bus, clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        adapter.set_lines(assert_=Lines.CLK | Lines.ATN)
        clock.sleep(IDLE_S)
        assert adapter.lines() == Lines.ATN | Lines.CLK | Lines.DATA
        adapter.set_lines(release=Lines.ATN)
        assert bus.out == Lines.CLK
        assert adapter.released(Lines.DATA, timeout=IDLE_S)
        assert not adapter.line_state().outputs and not bus.out
