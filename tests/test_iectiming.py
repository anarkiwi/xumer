"""Active traces: the fake's synthesized records, attribution and the timing analysis."""

import numpy as np
import pytest

from tests.helpers import drive_board, full_board
from xumer import iectiming, trace
from xumer.adapter import Adapter
from xumer.constants import Lines
from xumer.errors import NotSupported
from xumer.fake import FakeBackend
from xumer.fakebus import Synth

US = iectiming.US


def status_traces(clock, board=None, budget=1 << 16):
    board = board or drive_board(clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), clock=clock) as adapter:
        with adapter.traced(budget) as log:
            status = adapter.dos.status(8)
    return status, log


def test_status_read_meets_the_obligations(clock):
    status, log = status_traces(clock)
    assert status.code == 73
    assert [t.summary()["end"] for t in log.ops] == ["done"] * 3
    assert [s["op"] for s in log.summary()] == ["iec_talk", "iec_read", "iec_untalk"]
    analysis = iectiming.analyse(log.ops, ["talk", "read", "untalk"])
    report = analysis.report()
    assert analysis.ok, report
    assert analysis.bytes == 2 + len(b"73, CBM DOS V3.0 1571,00,00\r") + 1
    assert report["rules"]["listener_frame_ack"]["count"] == analysis.bytes - 3
    assert report["rules"]["turnaround"]["observed_us"] == [30.0, 30.0]
    assert report["rules"]["eoi_detect"]["count"] == 1
    assert log.ops[1].data_bytes(from_bus=True).startswith(b"73,")
    assert log.ops[0].data_bytes(from_bus=False) == bytes([0x48, 0x6F])


def test_write_with_eoi_is_checked(clock):
    board = drive_board(clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), clock=clock) as adapter:
        with adapter.traced() as log:
            adapter.iec.listen(8, 15)
            adapter.iec.write(b"I")
            adapter.iec.unlisten()
    analysis = iectiming.analyse(log.ops)
    assert analysis.ok, analysis.report()
    rules = analysis.report()["rules"]
    assert rules["eoi_talker_resume"]["count"] == 1
    assert rules["frame_to_atn_release"]["count"] == 2
    assert rules["talker_bit_hold"]["count"] == 8 * 4
    assert rules["talker_bit_hold"]["limit_us"] == 90
    zeros = sum(8 - bin(b).count("1") for b in (0x28, 0x6F, ord("I"), 0x3F))
    assert rules["talker_data_setup"]["count"] == zeros
    assert rules["talker_data_setup"]["observed_us"] == [2.0, 2.0]
    assert rules["talker_data_setup"]["kind"] == "exact"
    assert board.iec.devices[8].commands == [b"I"]


def shifted(records, index, clocks):
    out = records.copy()
    low = (int(out[index]) & 0xFFFF) + clocks
    out[index] = (int(out[index]) & ~0xFFFF) | low
    return out


def test_slow_and_short_timing_is_caught():
    synth = Synth(0, 0)
    synth.play([("atn",), ("byte", 0x48, False, False, True), ("turn", True)])
    records, _ = synth.finish(4096)
    good = trace.parse(records.tobytes(), active=True)
    assert iectiming.analyse([good]).ok
    kinds = records >> 30
    edges = np.flatnonzero(kinds == 0)
    lines = (records[edges] >> 16) & 0x1F
    outputs = (records[edges] >> 21) & 0x1F
    clk_back = [
        i
        for k, i in enumerate(edges[1:], 1)
        if outputs[k] & Lines.CLK and not outputs[k - 1] & Lines.CLK and outputs[k] & Lines.ATN
    ]
    late = trace.parse(shifted(records, clk_back[1], 50 * US).tobytes(), active=True)
    report = iectiming.analyse([late]).report()
    assert not report["ok"]
    assert report["rules"]["ready_to_clk"]["problems"]
    early = trace.parse(shifted(records, clk_back[2], -20 * US).tobytes(), active=True)
    assert iectiming.analyse([early]).report()["rules"]["talker_data_valid"]["problems"]
    clk_off = [
        i
        for k, i in enumerate(edges[1:], 1)
        if outputs[k - 1] & Lines.CLK and not outputs[k] & Lines.CLK and outputs[k] & Lines.ATN
    ]
    held = trace.parse(shifted(records, clk_off[2], 25 * US).tobytes(), active=True)
    assert iectiming.analyse([held]).report()["rules"]["talker_bit_hold"]["problems"]
    data_on = [
        i
        for k, i in enumerate(edges[1:], 1)
        if outputs[k] & Lines.CLK and outputs[k] & Lines.DATA and not outputs[k - 1] & Lines.DATA
    ]
    early = trace.parse(shifted(records, data_on[0], -20 * US).tobytes(), active=True)
    assert iectiming.analyse([early]).report()["rules"]["talker_data_setup"]["problems"]
    assert lines.size == outputs.size


def test_malformed_bytes_are_reported():
    synth = Synth(0, 0)
    synth.data(0x41, False, False, False)
    synth.data(0x42, True, False, False)
    records, _ = synth.finish(64)
    analysis = iectiming.analyse([trace.parse(records.tobytes(), active=True)])
    assert not analysis.ok
    assert len(analysis.problems) == 2


def test_overrun_and_attribution(clock):
    board = drive_board(clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), clock=clock) as adapter:
        with adapter.traced(64) as log:
            adapter.iec.talk(8, 15)
            data, _ = adapter.iec.read()
            adapter.iec.untalk()
    assert all(t.end_name == "overrun" for t in log.ops)
    assert all(t.status.flags & 2 for t in log.ops)
    assert len(data) < 16
    _, log = status_traces(clock)
    events = log.ops[1].events(device=8)
    assert set(np.unique(events["driver"])) <= {-1, 0, 8}
    assert (events["driver"] == 8).any() and (events["driver"] == 0).any()
    assert events["inferred"][events["driver"] == 8].all()
    sniffed = trace.parse(log.ops[1].records.tobytes())
    assert (sniffed.events()["driver"] == -1).all()


def test_attribution_rules():
    lines = np.array([0, 2, 0, 4, 5, 4], dtype=np.uint8)
    outputs = np.array([0, 2, 0, 0, 1, 0], dtype=np.uint8)
    driver, inferred = trace.attribute(lines, outputs, 9)
    assert driver.tolist() == [-1, 0, 0, 9, 0, 0]
    assert inferred.tolist() == [False, False, False, True, False, False]
    driver, _ = trace.attribute(lines, outputs, -1)
    assert driver.tolist()[3] == -1


def test_traced_needs_the_capability_and_does_not_nest(clock):
    board = drive_board(clock)
    with Adapter.open(backend=FakeBackend(clock, [board]), clock=clock) as adapter:
        with adapter.traced():
            with pytest.raises(ValueError):
                with adapter.traced():
                    pass
        adapter.caps &= ~adapter.caps.trace_active
        with pytest.raises(NotSupported):
            with adapter.traced():
                pass


def test_traced_raw_and_reset_ops(clock):
    board = full_board(clock, powered=True)
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        with adapter.traced() as log:
            adapter.bus_command(0x10, params=bytes([2, 2]))
        assert log.ops[0].end_name == "done"
        assert adapter.line_state().outputs == Lines.CLK
