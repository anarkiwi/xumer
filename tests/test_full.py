"""The full image's ops through the adapter, against the fake board's IEC bus."""

import struct

import numpy as np
import pytest

from tests.helpers import full_board, identify_bytes
from xumer.adapter import RESET_ATTEMPTS, Adapter, unpowered
from xumer.constants import ALL_LINES, Caps, Lines, Op, Status
from xumer.errors import BusBusy, NotSupported, ProtocolError, ResetFailed, XumerTimeout
from xumer.fake import FakeBackend
from xumer.fakedrive import FakeDrive


@pytest.fixture(name="full")
def fixture_full(clock):
    return full_board(clock)


def opened(clock, board, raw=True):
    return Adapter.open(backend=FakeBackend(clock, [board]), raw=raw, clock=clock)


def test_identity_and_caps(clock, full):
    with opened(clock, full) as adapter:
        assert adapter.identity.image_kind_name == "full"
        assert adapter.caps == (
            Caps.dfu_entry
            | Caps.echo
            | Caps.bus_reset
            | Caps.raw
            | Caps.iec
            | Caps.trace_active
            | Caps.trace_sniff
            | Caps.release_time
        )


def test_minor_mismatch_is_refused(clock, full):
    full.flash[700:764] = list(identify_bytes(kind=1, minor=2))
    full.switch("app", 0)
    with pytest.raises(NotSupported, match="device protocol 0.2"):
        opened(clock, full)


@pytest.mark.parametrize("size", [0, 1, 31, 32, 33, 64, 65, 200, 4096])
def test_echo_sizes(clock, full, size):
    data = np.random.default_rng(size).integers(0, 256, size, dtype=np.uint8).tobytes()
    with opened(clock, full) as adapter:
        assert adapter.echo(data) == data


def test_echo_needs_the_cap(backend):
    with Adapter.open(backend=backend, raw=True) as adapter:
        with pytest.raises(NotSupported, match="echo"):
            adapter.echo(b"x")
        with pytest.raises(NotSupported, match="raw"):
            adapter.lines()


def test_raw_needs_raw_open(clock, full):
    with opened(clock, full, raw=False) as adapter:
        with pytest.raises(NotSupported, match="raw=True"):
            adapter.set_lines(assert_=Lines.CLK)
        assert adapter.echo(b"ok") == b"ok"


def test_unpowered_bus_reads_atn_clk_data(clock, full):
    with opened(clock, full) as adapter:
        state = adapter.line_state()
        assert state.bus == Lines.ATN | Lines.CLK | Lines.DATA
        assert state.outputs == 0
        assert unpowered(adapter.lines())


def test_lines_set_holds_until_the_next_command(clock, full):
    full.iec.powered = True
    with opened(clock, full) as adapter:
        assert adapter.set_lines(assert_=Lines.CLK | Lines.SRQ) == Lines.CLK | Lines.SRQ
        assert adapter.set_lines(release=Lines.SRQ) == Lines.CLK
        state = adapter.line_state()
        assert (state.bus, state.outputs) == (Lines.CLK, Lines.CLK)
        assert adapter.echo(b"") == b""
        assert adapter.line_state().outputs == 0
        adapter.set_lines(assert_=ALL_LINES)
        assert adapter.abort().was_running is False
        assert adapter.line_state().outputs == 0
        with pytest.raises(ValueError):
            adapter.set_lines(assert_=Lines.CLK, release=Lines.CLK)


def test_bad_request_releases(clock, full):
    with opened(clock, full) as adapter:
        adapter.set_lines(assert_=ALL_LINES)
        _, status = adapter.command(Op.lines_set, params=b"\x1f")
        assert status.code == Status.bad_request
        assert adapter.line_state().outputs == 0
        with pytest.raises(ProtocolError, match="bad_request"):
            adapter.run(Op.lines_set, params=b"\x20\x20")
        _, status = adapter.command(Op.fast_close, in_len=4)
        assert status.code == Status.not_supported
        with pytest.raises(NotSupported):
            adapter.checked(status)


def test_wait_lines(clock, full):
    full.iec.powered = True
    with opened(clock, full) as adapter:
        assert adapter.wait_lines(Lines.CLK, Lines(0), timeout=1.0) == Lines(0)
        start = clock.now
        with pytest.raises(XumerTimeout):
            adapter.wait_lines(Lines.CLK, Lines.CLK, timeout=0.5)
        assert clock.now - start == pytest.approx(0.5)
        assert adapter.echo(b"after") == b"after"


def test_abort_of_a_wait(clock, full):
    with opened(clock, full) as adapter:
        adapter.send(Op.lines_wait, params=bytes([31, 0]), timeout=60)
        result = adapter.abort()
        assert result.was_running and result.op == Op.lines_wait
        assert adapter.echo(b"next") == b"next"


def test_release_time(clock, full):
    with opened(clock, full) as adapter:
        with pytest.raises(XumerTimeout):
            adapter.release_time(Lines.CLK)
        full.iec.powered = True
        assert adapter.release_time(Lines.SRQ, hold_us=50) == pytest.approx(0.375)
        full.iec.held = Lines.DATA
        with pytest.raises(XumerTimeout):
            adapter.release_time(Lines.DATA)
        with pytest.raises(XumerTimeout):
            adapter.release_time(Lines.CLK, hold_us=2000, timeout=0.001)
        with pytest.raises(ValueError):
            adapter.release_time(Lines.CLK | Lines.DATA)
        with pytest.raises(ValueError):
            adapter.release_time(Lines.CLK, hold_us=1 << 16)


def test_reset_bus_follows_the_boot(clock, full):
    full.iec.powered = True
    full.iec.devices = {8: FakeDrive("1541")}
    full.iec.boot_s = 1.03
    with opened(clock, full) as adapter:
        start = clock.now
        result = adapter.reset_bus()
        assert (result.attempts, result.failed, result.lines) == (1, (), Lines(0))
        assert result.clk_s == pytest.approx(0.083) and result.settle_s == pytest.approx(1.03)
        assert clock.now - start == pytest.approx(0.5 + 1.03, abs=0.01)
        full.iec.stick = [Lines.CLK | Lines.DATA]
        result = adapter.reset_bus()
        assert result.attempts == 2 and result.failed == ((1, Lines.CLK | Lines.DATA),)
        full.iec.stick = [Lines.CLK | Lines.DATA] * RESET_ATTEMPTS
        with pytest.raises(
            ResetFailed, match="did not start in 10 attempts, CLK|DATA held"
        ) as hung:
            adapter.reset_bus()
        assert [attempt for attempt, _ in hung.value.failed] == list(range(1, 11))
        assert hung.value.lines == Lines.CLK | Lines.DATA
        full.iec.held = Lines.DATA
        with pytest.raises(ResetFailed, match="not done within 2 s, DATA held"):
            adapter.reset_bus(settle=2.0)
        full.iec.held = Lines(0)
        no_settle = adapter.reset_bus(settle=None)
        assert no_settle.settle_s is None and no_settle.lines == Lines.CLK | Lines.DATA
        _, status = adapter.command(Op.bus_reset, params=struct.pack("<HH", 100, 2000))
        assert status.code == Status.ok and status.detail == 1030


def test_reset_bus(clock, full):
    with opened(clock, full) as adapter:
        result = adapter.reset_bus()
        assert unpowered(result.lines) and (result.settle_s, result.attempts) == (0.0, 1)
        full.iec.powered = True
        result = adapter.reset_bus()
        assert (result.settle_s, result.clk_s, result.lines) == (0.0, 0.0, Lines(0))
        full.iec.held = Lines.RESET
        with pytest.raises(BusBusy, match="lines") as caught:
            adapter.reset_bus()
        assert caught.value.lines == int(Lines.RESET)
        full.iec.powered = False
        with pytest.raises(BusBusy, match="bus unpowered: no pull-ups"):
            adapter.reset_bus()
        with pytest.raises(ValueError):
            adapter.reset_bus(hold_ms=0)
        with pytest.raises(ValueError):
            adapter.reset_bus(settle=0)


def test_sniff(clock, full):
    with opened(clock, full) as adapter:
        start = clock.now
        trace = adapter.sniff(1.0)
        assert clock.now - start == pytest.approx(1.0, abs=0.005)
    assert trace.continuous()
    assert trace.end_name == "duration"
    assert trace.time_counts.size == 245
    status = trace.status
    assert (status.detail, status.count) == (trace.records.size, 4 * trace.records.size)
    ticks, lines, outputs = trace.edges
    assert ticks.tolist() == [0] and lines.tolist() == [7] and outputs.tolist() == [0]
    assert abs(trace.clock_error_ppm()) < 1
    with pytest.raises(ValueError):
        adapter.sniff(0)


def test_sniff_edges_budget_and_timeout(clock, full):
    full.iec.edges = [(0.010, Lines.CLK), (0.0101, Lines(0))]
    with opened(clock, full) as adapter:
        trace = adapter.sniff(0.05)
        times = trace.events()["time_s"]
        assert times[1:] == pytest.approx([0.010, 0.0101], abs=1e-6)
        assert trace.events()["driver"].tolist() == [-1, -1, -1]
        short = adapter.sniff(1.0, max_bytes=64)
        assert short.end_name == "done" and short.records.size == 16
        _, status = adapter.command(
            Op.sniff, params=struct.pack("<I", 1000), in_len=4096, timeout=0.2
        )
        assert status.code == Status.timeout
        _, status = adapter.command(Op.sniff, params=struct.pack("<I", 10), in_len=8)
        assert status.code == Status.bad_request


def test_clock_error_is_measured(clock, full):
    full.clock_ppm = 500.0
    with opened(clock, full) as adapter:
        assert adapter.sniff(2.0).clock_error_ppm() == pytest.approx(500.0, abs=5)


def test_close_aborts_and_releases(clock, full):
    full.iec.powered = True
    with opened(clock, full) as adapter:
        adapter.set_lines(assert_=Lines.ATN)
    assert full.present().outputs == 0


def test_outputs_kept_by_a_faulty_image(clock, full):
    full.faults.add("keep_outputs")
    with opened(clock, full) as adapter:
        adapter.set_lines(assert_=Lines.CLK)
        adapter.abort()
        assert adapter.line_state().outputs == Lines.CLK


def test_lines_request_stalls_on_minimal(backend, board):
    handle = backend.open(backend.devices()[0])
    with pytest.raises(Exception, match="stalled"):
        handle.control_in(0xC0, 0xA1, 0, 0, 2, 1.0)
    del board


def test_status_after_abort_of_a_wait_that_follows_a_status(clock, full):
    with opened(clock, full) as adapter:
        with pytest.raises(XumerTimeout):
            adapter.wait_lines(Lines(31), Lines(0), timeout=0.05)
        adapter.send(Op.lines_wait, params=bytes([31, 0]), timeout=60)
        assert adapter.abort().was_running
        assert adapter.set_lines(assert_=Lines.ATN) & Lines.ATN
        assert adapter.echo(b"next") == b"next"


def test_echo_uses_advertised_banks(clock, full, monkeypatch):
    with opened(clock, full) as adapter:
        device = full.present()
        block = bytearray(device.identify_block)
        block[58] = 1
        device.identify_block = bytes(block)
        adapter.identify()
        with pytest.raises(NotSupported, match="two banks"):
            adapter.send(Op.srq_stream, in_len=128)
        data = bytes(range(65))
        with pytest.raises(ValueError, match="capacity"):
            adapter.command(Op.echo, out=data, in_len=len(data))
        writes = []
        original = adapter.handle.bulk_out

        def record(endpoint, packet, timeout):
            writes.append(len(packet))
            return original(endpoint, packet, timeout)

        monkeypatch.setattr(adapter.handle, "bulk_out", record)
        assert adapter.echo(data) == data
        assert writes[1:] == [32, 32, 1]
        block[58] = 0
        device.identify_block = bytes(block)
        adapter.identify()
        with pytest.raises(NotSupported, match="banks"):
            adapter.send(Op.echo)
        assert len(writes) == 4
