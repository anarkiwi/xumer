"""Timing of first IEC service on drives sharing CLK and DATA."""

import pytest

from tests.test_emubus import ROM_SETS, stock_roms
from xumer.emuboot import profile
from xumer.emubus import EmuBus, Timing


@pytest.mark.parametrize("roms", ROM_SETS)
def test_first_status_is_independent_of_probe_order(roms):
    images = roms()
    bus = EmuBus.build(images)
    original = bus.save()
    result = profile(bus, duration_us=5_000_000, gaps_us=(0, 804), progress=False)
    assert bus.save() == original
    cpu = result.cpu_release_us
    assert cpu[10] < cpu[9] < cpu[8] < result.clk_us < result.idle_us
    assert [row.unit for row in result.transactions] == [8, 9, 10] * 2
    for row in result.transactions:
        assert row.reply.startswith(b"73,") and row.error is None
        assert row.start_us < row.first_bit_us < row.end_us
        assert bus.drives[row.unit].model.encode() in row.reply
    first, delayed = result.transactions[0], result.transactions[3]
    assert delayed.start_us - first.start_us == pytest.approx(804)
    assert any(s.motor for t, s in result.changes[8] if t < first.start_us)
    assert not result.changes[8][-1][1].motor
    assert any(s.motor for t, s in result.changes[9] if first.start_us < t < first.end_us)
    pair = EmuBus.build(images, models={8: "1571", 10: "1541"})
    without = profile(pair, duration_us=2_000_000, progress=False)
    assert without.idle_us == pytest.approx(result.idle_us)
    assert without.transactions[0].end_us < first.end_us


def test_boot_observation_stops_before_data_release():
    bus = EmuBus.build(stock_roms())
    result = profile(bus, duration_us=200_000, progress=False)
    assert result.clk_us and result.idle_us is None
    assert not result.transactions
    assert result.changes[10][-1][1].data
    assert not result.changes[9][-1][1].data
    with pytest.raises(ValueError):
        profile(bus, duration_us=1, gaps_us=(-1,))


def test_failed_command_does_not_change_next_probe():
    bus = EmuBus.build(stock_roms(), timing=Timing(listener_ready_us=500_000))
    result = profile(bus, duration_us=4_000_000, gaps_us=(0, 2_000_000), progress=False)
    early, late = result.transactions[0], result.transactions[3]
    assert early.reply is None and "timeout" in early.error
    assert early.first_bit_us is None
    assert late.reply.startswith(b"73,") and late.error is None
