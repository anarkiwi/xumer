"""Host framing, engine recovery and shared-bus IEC in the same process."""

import subprocess
from dataclasses import replace

import pytest
from hypothesis import settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.portable import LIBRARY, PortableBoard
from tests.test_emubus import ROM_SETS, UNITS, stock_roms
from xumer.adapter import FLAG_TRACE, RESET_BOOT_CLK_MS, TRACE_BYTES
from xumer.constants import ALL_LINES, BANK_BYTES, EP_IN, EP_OUT, TIMING, USB, Lines, Op, Status
from xumer.emubus import EmuBus
from xumer.emureset import REFERENCE
from xumer.errors import XumerTimeout


@pytest.fixture(scope="module", autouse=True)
def build_engine():
    firmware = LIBRARY.parents[2]
    subprocess.run(["make", LIBRARY.relative_to(firmware)], cwd=firmware, check=True)


@pytest.mark.parametrize("roms", ROM_SETS)
def test_shared_bus(roms):
    bus = EmuBus.build(roms())
    with PortableBoard.connect(bus) as adapter:
        _, status = adapter.command(Op.iec_talk, params=bytes([11, 15]))
        expected = Status.no_device if roms is stock_roms else Status.frame
        assert status.code == expected
        assert adapter.line_state().outputs == 0
        for unit in UNITS:
            addr, length = 0xC0F3, 45
            assert adapter.dos.read_memory(unit, addr, length) == bytes(
                bus.drives[unit].read(addr, length)
            )
            assert adapter.line_state().outputs == Lines.CLK
        assert not adapter.abort().was_running
        assert adapter.line_state().outputs == 0


def check_dos_recovery(adapter):
    assert not adapter.line_state().outputs
    for unit in UNITS:
        assert adapter.dos.status(unit).code == 73
        assert adapter.dos.status(unit).ok


def test_reset_and_dos_recovery():
    bus = EmuBus.build(stock_roms())
    with PortableBoard.connect(bus) as adapter:
        result = adapter.reset_bus(settle=2)
        assert result.attempts == 1 and not result.failed
        assert 0.08 < result.clk_s < 0.09
        assert result.clk_s < result.settle_s <= 2
        assert result.lines == 0 and adapter.lines() == 0
        check_dos_recovery(adapter)


@pytest.mark.parametrize("unit,model", [(10, "1541"), (8, "1571")])
def test_clk_timeout_retry(unit, model):
    """Inject a slow first boot, then remove the fault for the automatic retry."""
    normal = REFERENCE[model]
    bus = EmuBus.build(stock_roms(), reset_circuits={unit: replace(normal, capacitance=470)})
    with PortableBoard.connect(bus) as adapter:
        events = []

        def restore(kind, values):
            if kind == "timeout":
                events.append((values, bus.t - bus.reset_state.at))
                assert bus.reset_state.held == {unit}
                bus.circuits[unit] = normal

        adapter.on_event = restore
        result = adapter.reset_bus()
        assert len(events) == 1
        event, elapsed = events[0]
        assert event == {"op": f"0x{Op.lines_wait:02x}", "lines": "CLK|DATA"}
        assert RESET_BOOT_CLK_MS == 500
        assert 0 <= elapsed / 1000 - RESET_BOOT_CLK_MS < TIMING["service_pass_max_ms"]
        assert result.failed == ((1, Lines.CLK | Lines.DATA),)
        assert result.attempts == 2 and result.lines == 0
        assert 0 < result.clk_s < result.settle_s
        check_dos_recovery(adapter)


def test_blocked_echo():
    packet = bytes(range(BANK_BYTES))
    banks = USB["banks"]
    size = (2 * banks + 1) * BANK_BYTES
    with PortableBoard.connect() as adapter:
        pending = adapter.send(Op.echo, out_len=size, in_len=size)
        with pytest.raises(XumerTimeout, match="OUT banks full"):
            adapter.handle.bulk_out(EP_OUT, packet * (2 * banks + 1), 1)
        result = adapter.abort()
        assert result.was_running and result.tag == pending.tag
        assert result.count == banks * BANK_BYTES
        assert adapter.echo(b"recovered") == b"recovered"


def test_timeout_zlp_and_status():
    packet = bytes(range(BANK_BYTES))
    size = 2 * BANK_BYTES
    with PortableBoard.connect() as adapter:
        pending = adapter.send(Op.echo, out_len=size, in_len=size, timeout=0.01)
        adapter.handle.bulk_out(EP_OUT, packet, 1)
        adapter.clock.sleep(0.02)
        assert adapter.handle.bulk_in(EP_IN, size, 1) == packet
        status = adapter.receive_status(pending)
        assert status.code == Status.timeout and status.count == BANK_BYTES
        assert adapter.echo(packet) == packet


class Commands(RuleBasedStateMachine):
    """Model held lines across generated successful and interrupted transfers."""

    def __init__(self):
        super().__init__()
        self.adapter = PortableBoard.connect()
        self.held = 0

    @rule(mask=st.integers(1, int(ALL_LINES)), value=st.integers(0, int(ALL_LINES)))
    def change(self, mask, value):
        self.held = self.held & ~mask | value & mask
        assert self.adapter.set_lines(value & mask, mask & ~value) == self.held

    @rule(data=st.binary(max_size=3 * BANK_BYTES))
    def echo(self, data):
        assert self.adapter.echo(data) == data
        self.held = 0

    @rule()
    def interrupt(self):
        pending = self.adapter.send(Op.lines_wait, params=bytes([Lines.DATA, Lines.DATA]))
        reply = self.adapter.abort()
        assert reply.was_running and reply.tag == pending.tag
        self.held = 0

    @rule()
    def timeout(self):
        with pytest.raises(XumerTimeout):
            self.adapter.wait_lines(Lines.CLK, Lines.CLK, timeout=0.001)
        self.held = 0

    @rule()
    def malformed(self):
        data, status = self.adapter.command(Op.lines_set, params=b"\xff", in_len=BANK_BYTES)
        assert not data and status.code == Status.bad_request
        self.held = 0

    @invariant()
    def lines(self):
        state = self.adapter.line_state()
        assert state.bus == state.outputs == self.held

    def teardown(self):
        self.adapter.close()


TestCommands = Commands.TestCase
TestCommands.settings = settings(deadline=None, derandomize=True)


@pytest.mark.parametrize("polling", [True, False])
def test_talk_abort_and_bulk_banks(monkeypatch, polling):
    """Control requests still run when the configured-state gate stops bulk service."""
    params = bytes([8, 15])
    payload = bytes(range(65))
    with PortableBoard.connect() as adapter:
        talk = adapter.send(Op.iec_talk, params=params, timeout=30)
        if not polling:
            monkeypatch.setattr(adapter.handle.device, "poll", lambda: adapter.clock.sleep(0.001))
        aborted = adapter.abort()
        assert aborted.was_running and aborted.tag == talk.tag
        for _ in range(USB["banks"]):
            if polling:
                raw, status = adapter.command(
                    Op.iec_talk, params=params, flags=FLAG_TRACE, in_len=TRACE_BYTES, timeout=30
                )
                assert status.code == Status.no_device and raw
            else:
                with pytest.raises(XumerTimeout, match="no status"):
                    adapter.command(
                        Op.iec_talk, params=params, flags=FLAG_TRACE, in_len=TRACE_BYTES, timeout=30
                    )
            assert not adapter.abort().was_running
            assert adapter.line_state().outputs == 0
        if polling:
            assert adapter.echo(payload) == payload
        else:
            with pytest.raises(XumerTimeout, match="OUT banks full"):
                adapter.echo(payload)
