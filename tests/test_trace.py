"""Trace record decoding (docs/spec/trace.md)."""

import numpy as np
import pytest

from xumer import trace
from xumer.errors import ProtocolError

TIME = 1 << 30
END = 3 << 30


def records(*values):
    return np.array(values, dtype="<u4").tobytes()


def test_edges_take_the_latest_time_count():
    data = records(TIME, 0x00070010, TIME | 1, 0x0002FFFF, TIME | 2, 0x00200005, END | 2)
    decoded = trace.parse(data)
    ticks, lines, outputs = decoded.edges
    assert ticks.tolist() == [0x10, 65536 + 0xFFFF, 2 * 65536 + 5]
    assert lines.tolist() == [7, 2, 0]
    assert outputs.tolist() == [0, 0, 1]
    assert decoded.continuous()
    assert decoded.end_name == "duration"
    assert decoded.seconds == pytest.approx(2 * 65536 / 16e6)
    assert decoded.summary() == {
        "records": 7,
        "time_records": 3,
        "edges": 3,
        "data": 0,
        "first_lines": "ATN|CLK|DATA",
        "end": "duration",
        "seconds": round(2 * 65536 / 16e6, 6),
        "continuous": True,
    }


def test_gaps_ends_and_empty():
    gap = trace.parse(records(TIME, TIME | 2, END | 1))
    assert not gap.continuous()
    assert gap.end_name == "overrun"
    empty = trace.parse(b"")
    assert empty.end is None and empty.end_name == "None"
    assert not empty.continuous() and empty.seconds == 0.0
    assert empty.summary()["first_lines"] is None
    assert empty.clock_error_ppm() is None
    with pytest.raises(ProtocolError):
        trace.parse(b"\0" * 6)


def test_clock_error_needs_time_dated_reads():
    data = records(*[TIME | n for n in range(10)])
    arrivals = [(n * 0.004096 * 1.0001, n + 1) for n in range(10)]
    assert trace.parse(data, arrivals).clock_error_ppm() == pytest.approx(-100, abs=0.5)
    assert trace.parse(data, arrivals[:2]).clock_error_ppm() is None
    assert trace.parse(data, [(0.0, 1), (1.0, 1), (2.0, 1)]).clock_error_ppm() is None


def test_save(tmp_path):
    decoded = trace.parse(records(TIME, 0x00070000, END), [(1.0, 3)])
    path = tmp_path / "t.npz"
    decoded.save(path)
    with np.load(path) as saved:
        stored = {name: np.asarray(saved[name]) for name in saved.files}
    assert stored["records"].tolist() == decoded.records.tolist()
    assert stored["events"]["lines"].tolist() == [7]
    assert stored["arrivals"].tolist() == [[1.0, 3.0]]
