"""The step list against emulated 1541, 1571 and 1581 drives sharing one bus."""

import os
import pathlib
import struct

import pytest
from vagrant_moses.roms import drive_rom

from xumer import emubus
from xumer.dos import in_page
from xumer.emubus import A, C, D, R, BusError, EmuBus, Timing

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
    eoi_detect_us=250,
    eoi_ack_hold_us=120,
    bit_wait_us=1000,
    ack_gap_us=0,
    turn_atn_last=True,
)


def stock_roms():
    """The drives' DOS ROMs through vagrant-moses' fetch."""
    return {model: drive_rom(model) for model in set(emubus.MODELS.values())}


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


def expected(bus, dev, addr, count):
    """What M-R gives: the bytes up to the end of addr's page, then CR."""
    count = in_page(addr, count)
    return bytes(bus.drives[dev].read(addr, count)) + b"\r"


@pytest.fixture(name="roms", params=ROM_SETS, scope="module")
def roms_fixture(request):
    """Each ROM set the run has."""
    return request.param()


def exercise(bus):
    """Reset, M-R on every unit in turn ROUNDS times, then M-W with EOI on each;
    the transactions made."""
    bus.reset()
    transactions = 0
    for k in range(ROUNDS):
        for dev in UNITS:
            addr = 0x8000 + (k * 0x1F3 + dev * 0x40) % 0x7F00 & 0xFFC0
            count = 16 + k % 17
            assert memory_read(bus, dev, addr, count) == expected(bus, dev, addr, count)
            transactions += 1
    payload = bytes(range(0x30, 0x50))
    for dev in UNITS:
        bus.command(dev, b"M-W" + struct.pack("<HB", WRITE_AT, len(payload)) + payload)
        assert memory_read(bus, dev, WRITE_AT, len(payload)) == payload + b"\r"
        assert bytes(bus.drives[dev].read(WRITE_AT, len(payload))) == payload
        transactions += 1
    return transactions


def test_every_byte_arrives_on_a_shared_bus(roms):
    bus = EmuBus.build(roms)
    assert exercise(bus) >= 300
    assert bus.settled() == 0
    assert bus.out == 0


def test_earlier_schedule_fails(roms):
    bus = EmuBus.build(roms, EARLIER)
    with pytest.raises(BusError) as error:
        exercise(bus)
    assert error.value.status in {"frame", "no_device", "timeout"}
    assert bus.settled() == 0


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
