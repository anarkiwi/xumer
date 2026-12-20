"""Compare recorded stage 3 captures with drive programs running on a shared EmuBus."""

import argparse
import json
from pathlib import Path

from tqdm import tqdm
from vagrant_moses.drive import Disk, MfmDisk
from vagrant_moses.images import d64, d81

from tools.sessiondump import transfers
from xumer import capture, dos, stream
from xumer.constants import BANK_BYTES, Lines, Op, Status
from xumer.drivecode import DriveCode
from xumer.emubanks import Drain
from xumer.emubus import MODELS, BusError, EmuBus
from xumer.emustream import StreamSession
from xumer.errors import ProtocolError, XumerError
from xumer.stage3 import FIRST_READ, STOP_REVOLUTIONS, STREAM_TRACK

# Unit, revolutions or Read Address count, stop draining.
CASES = {
    "gcr1": (8, 1, False),
    "gcr5": (8, 5, False),
    "ids10": (9, 10, False),
    "stop1571": (8, STOP_REVOLUTIONS, True),
    "stop1581": (9, 32, True),
}


def checked(row, op, code=Status.ok):
    """Require the matching USB completion and all IN bytes."""
    _, command, _, tag, data, status = row
    if command != op or not status or (status.op, status.tag, status.code) != (op, tag, code):
        raise ProtocolError(f"expected {op.name} {code.name} tag {tag}, got {status}")
    if status.count != len(data):
        raise ProtocolError(f"{op.name}: {len(data)} IN bytes, status counts {status.count}")
    return data


def recovery(rows):
    """First DOS status per drive before a reset or another stream."""
    peers = {}
    for i, (_, op, params, *_) in enumerate(rows):
        if op in (Op.bus_reset, Op.srq_stream):
            break
        if op == Op.lines_set and params[0] & params[1] & Lines.RESET:
            break
        if op == Op.release_time and 1 << params[0] == Lines.RESET:
            break
        if op == Op.iec_talk and params[1:] == bytes([dos.COMMAND_CHANNEL]):
            if i + 2 >= len(rows):
                raise ProtocolError("incomplete DOS status exchange")
            checked(rows[i], Op.iec_talk)
            reply = checked(rows[i + 1], Op.iec_read)
            checked(rows[i + 2], Op.iec_untalk)
            peers[params[0]] = dos.parse_status(reply).code
            if peers[params[0]]:
                raise ProtocolError(f"DOS error after stop: {peers}")
            if peers.keys() == MODELS.keys():
                break
    return peers


def signature(result, response, peers, case):
    """Compare only invariants of the requested command and media format."""
    unit, count, stop = CASES[case]
    if not result.meta_count or result.meta_values[0] != capture.META_START:
        raise ProtocolError("missing START")
    if stop:
        if result.status != "overrun" or response != 0x48 or result.drive_end is not None:
            raise ProtocolError(f"bad stop: {result.status}, response {response:#x}")
        if peers.keys() != MODELS.keys() or any(peers.values()):
            raise ProtocolError(f"peer recovery: {peers}")
        return result.status, response, result.payload_count, sorted(peers.items())
    if result.status != "done" or result.drive_end != "done" or response != 0x40:
        raise ProtocolError(f"bad end: {result.status}/{result.drive_end}, response {response:#x}")
    if unit == 8:
        track = capture.decode_1571(result)
        if track.unparsed or track.indexes != count + 1 or track.starts != 1:
            raise ProtocolError(f"GCR indexes {track.indexes}, unparsed {track.unparsed}")
        if set(track.sectors) != {
            (STREAM_TRACK, i) for i in range(dos.sectors_per_track(STREAM_TRACK))
        }:
            raise ProtocolError(f"incomplete GCR track: {sorted(track.sectors)}")
        return track.indexes, sorted(track.sectors)
    ids = capture.decode_1581(result)
    if len(ids.records) != count or result.data.size != capture.ID_BYTES * count:
        raise ProtocolError(f"expected {count} Read Address records")
    return ids.indexes, ids.records, result.data.tobytes().hex()


def simulate(roms, code, case):
    """Use blank formatted media at the directory track and execute the monitor."""
    unit, count, stop = CASES[case]
    bus = EmuBus.build(roms, models={unit: MODELS[unit], **MODELS})
    drive = bus.drives[unit]
    if unit == 8:
        drive.insert(Disk.from_image(bytes(d64.D64_SIZES[0]), "d64", write_protect=True))
    else:
        drive.insert(MfmDisk.from_image(bytes(d81.D81_BYTES), "d81", write_protect=True))
        drive.wd.cylinder = 39
    for dev in bus.drives:
        bus.talk(dev)
    pause = FIRST_READ if unit == 8 else stream.UNIT
    drain = Drain(pause_after=pause // BANK_BYTES if stop else None)
    session = StreamSession(bus, code, unit, drain=drain)
    session.start()
    monitor = session.monitor
    run = monitor.stream_1571(count, STREAM_TRACK) if unit == 8 else monitor.stream_1581(count)
    session.close()
    peers = {dev: dos.parse_status(bus.talk(dev)).code for dev in bus.drives} if stop else {}
    return signature(run.result, run.response[0], peers, case)


def compare(entries, cases, emulate):
    """Compare every stream in order, including its monitor reply."""
    rows = list(transfers(entries))
    positions, target = [], None
    for index, (_, op, params, *_) in enumerate(rows):
        if op == Op.iec_listen:
            target = params
        if op == Op.srq_stream:
            positions.append((index, target))
    if len(positions) != len(cases):
        raise ProtocolError(f"{len(positions)} streams, {len(cases)} cases")
    for (i, target), case in tqdm(zip(positions, cases), total=len(cases), unit="capture"):
        unit, _, stop = CASES[case]
        if target != bytes([unit, dos.COMMAND_CHANNEL]):
            raise ProtocolError(f"{case}: expected LISTEN {unit} on command channel")
        if i + 1 == len(rows):
            raise ProtocolError("missing monitor reply")
        code = Status.stream_end if stop else Status.ok
        result = stream.parse(checked(rows[i], Op.srq_stream, code))
        if rows[i][-1].detail != stream.ENDS[result.status]:
            raise ProtocolError("status detail disagrees with stream terminal")
        response = checked(rows[i + 1], Op.srq_read)
        if len(response) != 3:
            raise ProtocolError("incomplete monitor response")
        peers = recovery(rows[i + 2 :]) if stop else {}
        actual = signature(result, response[0], peers, case)
        expected = emulate(case)
        if actual != expected:
            raise ProtocolError(f"{case}: recorded {actual}, emulated {expected}")
        print(f"{rows[i][0]:.6f} {case} matched {actual}")


def main(argv=None):
    """Offline USB session differential check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("cases", nargs="+", choices=CASES)
    parser.add_argument("--drive-code", required=True, type=Path)
    parser.add_argument("--roms", required=True, type=Path, help="directory with jdMODEL.bin")
    args = parser.parse_args(argv)
    try:
        code = DriveCode.load(args.drive_code)
        roms = {m: (args.roms / f"jd{m}.bin").read_bytes() for m in MODELS.values()}
        with args.session.open(encoding="utf-8") as source:
            compare(map(json.loads, source), args.cases, lambda case: simulate(roms, code, case))
    except (BusError, XumerError, ValueError, OSError, IndexError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    main()
