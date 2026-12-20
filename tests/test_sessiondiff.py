"""Semantic comparison of captured stream and recovery traffic."""

import os
from pathlib import Path

import pytest

from tools import sessiondiff
from xumer import capture, stream
from xumer.adapter import COMMAND
from xumer.constants import COMMAND_MAGIC, STATUS_MAGIC, Op, Status
from xumer.errors import ProtocolError
from xumer.identity import STATUS


def exchange(op, params=b"", data=b"", code=Status.ok, detail=0, lost=0):
    header = COMMAND.pack(COMMAND_MAGIC, op, 0, 7, len(params), 0, 0, len(data), 2000)
    status = STATUS.pack(STATUS_MAGIC, op, code, 7, 0, 0, len(data) + lost, detail)
    yield {"kind": "bulk_out", "t": 0.0, "payload": (header + params).hex()}
    for at in range(0, len(data), 64):
        yield {"kind": "bulk_in", "result": data[at : at + 64].hex()}
    yield {"kind": "bulk_in", "result": status.hex()}


def stop(reset=False, lost=0):
    yield from exchange(Op.iec_listen, bytes([9, 15]))
    raw = stream.encode(
        [capture.META_START] + [capture.KEEP] * (stream.PAYLOAD - 1),
        [True] * stream.PAYLOAD,
        "overrun",
    )
    yield from exchange(
        Op.srq_stream, data=raw, code=Status.stream_end, detail=stream.ENDS["overrun"], lost=lost
    )
    yield from exchange(Op.srq_read, data=b"H\x00\x00")
    for unit in [9, 8, 10]:
        if reset and unit == 10:
            yield from exchange(Op.bus_reset)
        yield from exchange(Op.iec_talk, bytes([unit, 15]))
        yield from exchange(Op.iec_read, data=b"00, OK,00,00\r")
        yield from exchange(Op.iec_untalk)


def test_recovery_before_reset(capsys):
    sessiondiff.compare(
        stop(), ["stop1581"], lambda _: ("overrun", 0x48, stream.PAYLOAD, [(8, 0), (9, 0), (10, 0)])
    )
    assert "stop1581 matched" in capsys.readouterr().out


@pytest.mark.parametrize(
    "entries, case, message",
    [
        (stop(reset=True), "stop1581", "peer recovery"),
        (stop(lost=64), "stop1581", "IN bytes"),
        (stop(), "stop1571", "LISTEN"),
        ([], "stop1571", "0 streams"),
        (list(stop())[:5], "stop1581", "missing monitor"),
    ],
)
def test_incomplete_recording(entries, case, message):
    with pytest.raises(ProtocolError, match=message):
        sessiondiff.compare(entries, [case], lambda _: None)


def test_gcr_different_phase_same_geometry():
    sectors = [bytes([k]) * 256 for k in range(19)]
    track = capture.track_1571(sectors, b"X1", 18)
    for offset in (1, 350):
        raw = stream.encode(*capture.stream_1571(track, 2, offset, 0x40), "done")
        result = stream.parse(raw)
        assert sessiondiff.signature(result, 0x40, {}, "gcr1") == (2, [(18, i) for i in range(19)])
        with pytest.raises(ProtocolError, match="indexes"):
            sessiondiff.signature(result, 0x40, {}, "gcr5")


def test_mfm_id_difference():
    ids = [bytes([39, 0, k, 2, 0, 0]) for k in range(1, 11)]
    raw = stream.encode(*capture.stream_1581([(0, 1), (0xC8, 10), (0, 2)], ids, 0x40), "done")
    entries = [
        *exchange(Op.iec_listen, bytes([9, 15])),
        *exchange(Op.srq_stream, data=raw),
        *exchange(Op.srq_read, data=b"@\0\0"),
    ]
    with pytest.raises(ProtocolError, match="recorded"):
        sessiondiff.compare(entries, ["ids10"], lambda _: (3, [(6, 0, 0)] * 10, bytes(60).hex()))


@pytest.mark.skipif(
    not all(os.getenv(name) for name in ("XUMER_SESSION_A", "XUMER_JD_ROMS", "XUMER_DRIVE_CODE")),
    reason="requires private sessions, ROMs and exported monitor programs",
)
@pytest.mark.parametrize(
    "session,cases",
    [
        ("streams", ["gcr1", "gcr5"]),
        ("recovery", ["ids10", "stop1571"]),
        ("stop81", ["stop1581"]),
    ],
)
def test_recorded_captures(session, cases, capsys):
    path = Path(os.environ["XUMER_SESSION_A"]) / f"{session}.jsonl"
    args = [
        str(path),
        *cases,
        "--roms",
        os.environ["XUMER_JD_ROMS"],
        "--drive-code",
        os.environ["XUMER_DRIVE_CODE"],
    ]
    assert sessiondiff.main(args) == 0
    assert capsys.readouterr().out.count(" matched ") == len(cases)
