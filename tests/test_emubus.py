"""The step list against emulated 1541, 1571 and 1581 drives sharing one bus."""

import os
import pathlib
import struct

import pytest
from fixturecache import Cache, Manifest
from vagrant_moses.roms import DRIVE_ROMS

from xumer import emubus
from xumer.dos import CR, MR_CHUNK, in_page, memory_read_chunk
from xumer.emubus import A, C, D, R, BusError, EmuBus, Timing
from xumer.spec import SPEC

IEC_PUBLIC = SPEC["iec"]["public"]

UNITS = (10, 8, 9)
ROUNDS = 102
WRITE_AT = 0x0500
# The schedule of the firmware before the step list (spec 0.x, PR 55).
EARLIER = Timing(
    atn_response_us=1000,
    ready_delay_us=0,
    bit_setup_us=1050 / 16,
    data_setup_us=5,
    data_valid_us=60,
    frame_ack_wait_us=1000,
    between_bytes_us=200,
    atn_end_us=40,
    turnaround_us=100,
    talker_ready_wait_us=20_000,
    listener_ready_us=20_000,
    eoi_detect_us=250,
    eoi_ack_hold_us=120,
    bit_wait_us=1000,
    ack_gap_us=0,
    listener_byte_us=1e9,
    atn_gap_us=0,
    turn_atn_last=True,
)
# The host's spacing between ops the earlier firmware relied on.
EARLIER_HOST_GAP_US = 1000


def stock_roms():
    """Resolve the ROMs by the same digests used by drive identification."""
    manifest = Manifest.load(pathlib.Path(__file__).parents[1] / "fixtures.toml")
    cache = Cache()
    result = {}
    for model in emubus.MODELS.values():
        key = f"dos{model}"
        assert manifest[key].sha256 == DRIVE_ROMS[key].sha256
        result[model] = cache.resolve(manifest[key]).read_bytes()
    return result


def jiffydos_roms(folder):
    """jd1541.bin, jd1571.bin and jd1581.bin from folder."""
    path = pathlib.Path(folder)
    return {model: (path / f"jd{model}.bin").read_bytes() for model in set(emubus.MODELS.values())}


ROM_SETS = [pytest.param(stock_roms, id="stock")]
if os.environ.get("XUMER_JD_ROMS"):
    ROM_SETS.append(pytest.param(lambda: jiffydos_roms(os.environ["XUMER_JD_ROMS"]), id="jiffydos"))


def memory_read(bus, dev, addr, count):
    """M-R through the command channel: the bytes read to EOI."""
    bus.command(dev, b"M-R" + struct.pack("<HB", addr, count))
    return bus.talk(dev, count + 8)


def read_memory(bus, dev, addr, count):
    """Dos.read_memory's chunks (memory_read_chunk) as M-R each; every reply ends in CR."""
    out = b""
    while len(out) < count:
        at = addr + len(out)
        size = memory_read_chunk(at, min(MR_CHUNK, count - len(out)))
        reply = memory_read(bus, dev, at, size)
        assert len(reply) == size + 1 and reply[-1] == CR
        out += reply[:-1]
    return out


def expected(bus, dev, addr, count):
    """What M-R gives: the bytes up to the end of addr's page, then CR."""
    count = in_page(addr, count)
    return bytes(bus.drives[dev].read(addr, count)) + b"\r"


@pytest.fixture(name="roms", params=ROM_SETS, scope="module")
def roms_fixture(request):
    """Each ROM set the run has."""
    return request.param()


def exercise(bus):
    """Reset, memory reads on every unit in turn ROUNDS times, then M-W with EOI
    on each, read back; the TALK transactions made (a count of 13 takes two)."""
    bus.reset()
    for k in range(ROUNDS):
        for dev in UNITS:
            addr = 0x8000 + (k * 0x1F3 + dev * 0x40) % 0x7F00 & 0xFFC0
            count = 8 + k % 25
            assert read_memory(bus, dev, addr, count) == bytes(bus.drives[dev].read(addr, count))
    payload = bytes(range(0x30, 0x50))
    for dev in UNITS:
        bus.command(dev, b"M-W" + struct.pack("<HB", WRITE_AT, len(payload)) + payload)
        assert read_memory(bus, dev, WRITE_AT, len(payload)) == payload
        assert bytes(bus.drives[dev].read(WRITE_AT, len(payload))) == payload
    return bus.talks


def test_every_byte_arrives_on_a_shared_bus(roms):
    bus = EmuBus.build(roms)
    assert exercise(bus) >= 300
    assert bus.out == C and bus.settled() == C
    assert bus.wait(C | D, 0, 1000, release=True) == 0 and bus.out == 0


def test_earlier_schedule_fails(roms):
    bus = EmuBus.build(roms, EARLIER, host_gap_us=EARLIER_HOST_GAP_US)
    with pytest.raises(BusError) as error:
        exercise(bus)
    assert error.value.status in {"frame", "no_device", "timeout"}
    assert bus.settled() == 0


# SEI; LDA $1800; ORA #$08 (CLK out); STA $1800; JMP to itself.
CLK_PROGRAM = bytes([0x78, 0xAD, 0x00, 0x18, 0x09, 0x08, 0x8D, 0x00, 0x18, 0x4C, 0x09, 0x05])
RTS_PROGRAM = bytes([0x60])


@pytest.mark.parametrize("program, met", [(RTS_PROGRAM, False), (CLK_PROGRAM, True)])
def test_a_drive_programs_clk_is_not_the_adapters(roms, program, met):
    bus = EmuBus.build(roms, models={10: "1541"})
    bus.command(10, b"M-W" + struct.pack("<HB", 0x0500, len(program)) + program)
    bus.command(10, b"M-E" + struct.pack("<H", 0x0500))
    assert bus.out == C
    seen = bus.wait(C, C, 20_000, release=True)
    assert bus.out == 0
    assert (seen is not None) == met


@pytest.mark.parametrize("bound_us, reply", [(None, b"21,READ ERROR,18,00\r"), (1e6, None)])
def test_a_talk_after_a_long_command_waits_for_the_listener(roms, bound_us, reply):
    timing = Timing() if bound_us is None else Timing(listener_ready_us=bound_us)
    bus = EmuBus.build(roms, timing, models={10: "1541"})
    bus.command(10, b"I0")
    if reply is None:
        with pytest.raises(BusError, match="timeout"):
            bus.talk(10)
    else:
        assert bus.talk(10) == reply


def alone(roms, timing, unit):
    """Four chunked memory reads from unit alone on a bus: None, or what failed."""
    bus = EmuBus.build(roms, timing, models={unit: emubus.MODELS[unit]})
    try:
        for i in range(4):
            addr = 0x8000 + i * 0x100
            assert read_memory(bus, unit, addr, 16) == bytes(bus.drives[unit].read(addr, 16))
    except (BusError, AssertionError) as error:
        return str(error) or "data"
    return None


def test_bit_setup_window(roms):
    """Check a setup below the listener floor and the specified setup."""
    below = {unit: alone(roms, Timing(bit_setup_us=72), unit) for unit in UNITS}
    assert any(below.values()), below
    at = {unit: alone(roms, Timing(), unit) for unit in UNITS}
    assert Timing().bit_setup_us == 80
    assert not any(at.values()), at


def test_atn_phases_back_to_back_need_the_gap(roms):
    """With no host gap, the firmware's atn_gap_min_us is what lets a TALK
    follow the UNLISTEN of a command."""
    for unit in UNITS:
        assert alone(roms, Timing(atn_gap_us=0), unit) is not None
        assert alone(roms, Timing(), unit) is None


def bit_edges(edges):
    """(CLK released times, bit periods) from a receive's edges, eight bits a byte."""
    bits = [edges[i : i + 16] for i in range(0, len(edges), 16)]
    valid = [b[k + 1] - b[k] for b in bits for k in range(0, 16, 2)]
    periods = [b[k + 2] - b[k] for b in bits for k in range(0, 14, 2)]
    return valid, periods


def test_listener_edge_latency(roms):
    """docs/spec/iec.md#byte-sequences: every drive's talker holds CLK released
    longer than the public t_v_min that bounds the receive section's edge
    latency; a listener spending over half a bit period per edge loses bits."""
    for unit in UNITS:
        bus = EmuBus.build(roms, models={unit: emubus.MODELS[unit]})
        assert memory_read(bus, unit, 0x8000, 16) == expected(bus, unit, 0x8000, 16)
        valid, periods = bit_edges(bus.edges)
        assert min(valid) > IEC_PUBLIC["t_v_min"]
        assert alone(roms, Timing(edge_gap_us=IEC_PUBLIC["t_v_min"]), unit) is None
        slow = alone(roms, Timing(edge_gap_us=0.6 * min(periods)), unit)
        assert slow is not None and "frame" in slow


def test_bit_setup_below_the_drives_first_poll_fails():
    bus = EmuBus.build(stock_roms(), Timing(bit_setup_us=70), models={10: "1541"})
    with pytest.raises(BusError) as error:
        memory_read(bus, 10, 0x8000, 8)
    assert error.value.status == "frame"


def test_errors_and_bus_states():
    bus = EmuBus.build(stock_roms(), models={10: "1541"})
    with pytest.raises(BusError) as error:
        memory_read(bus, 11, 0x8000, 8)
    assert error.value.status == "no_device"
    bus.idle(20_000)
    bus.put(A | R)
    with pytest.raises(BusError) as error:
        bus.talker_start(True)
    assert error.value.status == "bus_busy"
    bus.put(C)
    assert bus.wait(C, 0, 100) is None
    bus.put(0)
    assert bus.settled() & D == 0
    assert memory_read(bus, 10, 0x8000, 4) == expected(bus, 10, 0x8000, 4)


def lines_after(bus, low, us):
    """Put low, run us microseconds, and read the lines."""
    bus.put(low)
    bus.idle(us)
    return bus.lines()


@pytest.mark.parametrize("unit", UNITS)
def test_dos_answers_atn_with_data_only_while_clk_is_held(roms, unit):
    bus = EmuBus.build(roms, models={unit: emubus.MODELS[unit]})
    assert lines_after(bus, A, 1000) == A
    assert lines_after(bus, 0, 20_000) == 0
    assert lines_after(bus, A | C, 1000) == A | C | D
    assert lines_after(bus, A | C, 10_000) == A | C | D
    assert lines_after(bus, C, 1000) == C
    assert lines_after(bus, 0, 1000) == 0


def test_restore_shared_bus(roms):
    bus = EmuBus.build(roms, options={8: {"expansion": [(0x2000, 0x3000)]}})
    bus.drives[8].write(0x2000, b"saved")
    bus.talk(9)
    checkpoint = bus.save()
    expected_reply = bus.talk(10)
    expected_end = (bus.t, bus.talks, bus.edges.copy(), bus.out, bus.frame)
    bus.drives[8].write(0x2000, b"other")
    bus.put(A | C)
    bus.idle(1000)
    bus.load(checkpoint)
    assert bytes(bus.drives[8].read(0x2000, 5)) == b"saved"
    assert bus.talk(10) == expected_reply
    assert (bus.t, bus.talks, bus.edges, bus.out, bus.frame) == expected_end
    with pytest.raises(ValueError, match="another bus"):
        EmuBus.build(roms, models={8: "1571"}).load(checkpoint)


def test_cr_address_page(roms):
    bus = EmuBus.build(roms)
    drive = bus.drives[9]
    address = 0x0CFE
    data = bytes(range(8))
    drive.write(address, data)
    assert read_memory(bus, 9, address, len(data)) == data


def test_full_page_memory_read(roms):
    """Compare the DOS count-zero convention with page-safe chunking."""
    bus = EmuBus.build(roms)
    for unit in UNITS:
        page = read_memory(bus, unit, 0xFF00, 256)
        bus.command(unit, b"M-R\x00\xff\x00")
        assert bus.talk(unit, 258) == page + bytes([CR])


class DoubleClockReceiver(EmuBus):
    """Change the VIA clock after DOS selects the standard IEC receiver."""

    def wait(self, mask, low, us, release=False):
        result = super().wait(mask, low, us, release)
        if mask == D and low == 0 and result is not None:
            self.go()
            drive = self.drives[8]
            drive.write(0x180F, bytes([drive.cpu_read(0x180F) | 0x20]))
        return result


@pytest.mark.parametrize("extended", [False, True])
def test_1571_double_clock(roms, extended):
    """Trace the receive loop and JiffyDOS timeout check on a TALK address."""
    hold = emubus.IEC["talker_bit_hold_max_us"] * (2 if extended else 1)
    timing = Timing(bit_setup_us=hold - Timing().data_setup_us)
    bus = DoubleClockReceiver.build(roms, timing, models={8: "1571"})
    drive = bus.drives[8]
    bus.talker_start(True)
    drive.set_trace(True)
    bus.send(emubus.IEC["talk"] + 8, atn=True)
    bus.go()
    assert drive.hz == 2_000_000
    if roms["1571"] != stock_roms()["1571"]:
        pcs = drive.take_trace()["inst"]["pc"]
        assert 0xB140 in pcs
        assert (0xB3A8 in pcs) == extended
