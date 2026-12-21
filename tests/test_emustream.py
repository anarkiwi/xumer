"""Mixed-bus captures and interrupted streams using exported drive programs."""

import os

import pytest
from vagrant_moses.drive import Disk, MfmDisk
from vagrant_moses.images import d64, d81

from tests.test_emubus import ROM_SETS
from xumer import capture, stream
from xumer.constants import ALL_LINES, BANK_BYTES
from xumer.drivecode import DriveCode
from xumer.emubanks import Drain
from xumer.emubus import EmuBus, MODELS
from xumer.emustream import StreamSession
from xumer.monitor import MonitorError
from xumer.spec import SPEC

TRACK = 18
SECTORS = {(TRACK, i): bytes([i]) * 256 for i in range(d64.sectors_per_track(TRACK))}
BUDGET = SPEC["budgets"]


def media(unit):
    if unit == 9:
        return MfmDisk.from_image(bytes(d81.D81_BYTES), "d81", write_protect=True)
    image = bytearray(d64.D64_SIZES[0])
    offset = int(d64.track_offsets(35)[TRACK - 1]) * 256
    track = b"".join(SECTORS.values())
    image[offset : offset + len(track)] = track
    return Disk.from_image(bytes(image), "d64", write_protect=True)


@pytest.fixture(name="machine", params=ROM_SETS, scope="module")
def fixture_machine(request):
    return request.param()


@pytest.fixture(name="boot", params=[(8, 8), (9, 9), (10, 8), (10, 9)], scope="module")
def fixture_boot(request, machine):
    leader, unit = request.param
    bus = EmuBus.build(machine, models={leader: MODELS[leader], **MODELS})
    bus.drives[unit].insert(media(unit))
    return bus, unit, bus.save()


def start_session(boot, code, stop, stop_clock=False):
    bus, unit, state = boot
    bus.load(state)
    session = StreamSession(bus, DriveCode.load(code), unit, stop_clock=stop_clock, drain=not stop)
    session.start()
    return session


def run_stream(session, *, run=None):
    monitor = session.monitor
    if monitor.model == "1571":
        done = monitor.stream_1571(1, TRACK, run=run)
    else:
        done = monitor.stream_1581(10, run=run)
    session.close()
    return done


@pytest.mark.skipif(not os.getenv("XUMER_DRIVE_CODE"), reason="set XUMER_DRIVE_CODE")
@pytest.mark.parametrize("stop,stop_clock", [(False, False), (True, False), (True, True)])
def test_stream(boot, stop, stop_clock):
    bus, unit, _ = boot
    session = start_session(boot, os.environ["XUMER_DRIVE_CODE"], stop, stop_clock)
    done = run_stream(session)
    held = session.hold_us
    assert done.response[0] == (0x48 if stop else 0x40)
    assert done.result.meta_values[0] == capture.META_START
    if stop:
        assert done.error == "overrun"
        assert done.result.status == "overrun" and done.result.payload_count == stream.PAYLOAD
        assert BUDGET["atn_hold_min_us"] <= held <= BUDGET["atn_hold_max_us"]
    else:
        assert held is None and done.result.drive_end == "done"
        if unit == 8:
            track = capture.decode_1571(done.result)
            assert track.indexes == 2 and not track.unparsed and track.sectors == SECTORS
        else:
            ids = capture.decode_1581(done.result)
            assert ids.indexes == 3 and len(ids.records) == 10
            assert all(size == 6 and not forced for size, _, forced in ids.records)
    for dev in bus.drives:
        assert bus.talk(dev).startswith((b"00,", b"73,"))
    assert bus.wait(int(ALL_LINES), 0, BUDGET["atn_hold_max_us"], release=True) == 0


@pytest.mark.skipif(not os.getenv("XUMER_LEGACY_DRIVE_CODE"), reason="set XUMER_LEGACY_DRIVE_CODE")
@pytest.mark.parametrize("stop_clock", [False, True])
def test_legacy_stop(boot, stop_clock):
    bus, _, _ = boot
    session = start_session(boot, os.environ["XUMER_LEGACY_DRIVE_CODE"], True, stop_clock)
    with pytest.raises(MonitorError, match="timeout"):
        run_stream(session)
    assert session.hold_us is not None
    assert bus.drives[10].drive_lines["data"] == (not stop_clock)


@pytest.mark.skipif(not os.getenv("XUMER_DRIVE_CODE"), reason="set XUMER_DRIVE_CODE")
def test_partial_drain(boot):
    session = start_session(boot, os.environ["XUMER_DRIVE_CODE"], False)
    session.drain = Drain(pause_after=1)
    done = run_stream(session)
    assert done.error == "overrun"
    assert done.result.payload_count == stream.PAYLOAD + BANK_BYTES
    ep = session.endpoint
    assert len(ep.acks) == len(done.result.raw) // BANK_BYTES
    assert ep.acks[0] < ep.commits[2] < ep.overrun < ep.acks[1]
    assert ep.commits[3] == ep.acks[1]
    assert done.response[0] == 0x48


@pytest.mark.skipif(not os.getenv("XUMER_DRIVE_CODE"), reason="set XUMER_DRIVE_CODE")
def test_capacity_precedes_overrun(boot):
    session = start_session(boot, os.environ["XUMER_DRIVE_CODE"], True)
    done = run_stream(session, run=lambda entry: session.monitor.stream(entry, stream.PAYLOAD))
    assert done.error == "truncated"
    assert done.result.payload_count == stream.PAYLOAD
    assert session.endpoint.overrun is None
