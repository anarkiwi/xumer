"""Stage 2 against fake drives: the full checklist, its refusals, and record and replay."""

import dataclasses
import hashlib
import io
import json

import numpy as np
import pytest

from tests.helpers import BUILD_A, BUILD_B, drive_board, full_data, write_hex
from xumer import cli
from xumer.adapter import RESET_ATTEMPTS
from xumer.constants import Lines
from xumer.dos import Dos
from xumer.errors import DriveError, XumerTimeout
from xumer.fake import FakeBackend
from xumer.fakedrive import FakeDrive, rom_entries, synthetic_disk, synthetic_rom
from xumer.session import RecordingBackend, ReplayBackend
from xumer.stage2 import Stage2, Stage2Config
from xumer.verify import StepFailed, passed_record, passed_stage1

STEPS = [
    "2.0 stage 1 record",
    "2.0a bus powered",
    "2.1 bus reset",
    "2.2 drives",
    "2.3 status",
    "2.4 directory and file",
    "2.5 sector",
    "2.6 memory",
    "2.7 execute",
    "2.8 safety",
    "2.9 write protect",
    "2.10 IEC timing",
    "2.11 loopback and release times",
    "2.12 read_d64",
]


def stage1_record(artifacts, build_id, last="pass"):
    artifacts.mkdir(parents=True, exist_ok=True)
    path = artifacts / f"stage1-{build_id[:12]}-T.jsonl"
    steps = [("1.0 stage 0 record", "pass"), ("1.5 loopback", "skipped")]
    steps.append(("1.8 reboot and boot-loop", last))
    lines = [{"step": step, "result": result, "build_id": build_id} for step, result in steps]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return path


@pytest.fixture(name="board")
def fixture_board(clock):
    board = drive_board(clock)
    board.iec.edges = [(0.2, Lines.CLK | Lines.DATA), (1.5, Lines(0))]
    return board


@pytest.fixture(name="full_hex")
def fixture_full_hex(tmp_path):
    return write_hex(tmp_path / "full.hex", full_data(BUILD_A))


def make(clock, backend, full_hex, tmp_path, **kwargs):
    config = Stage2Config(
        hex=full_hex, artifacts=tmp_path / "art", sniff_s=2.0, roms=rom_entries(), **kwargs
    )
    lines = []
    stage = Stage2(config, backend, clock, report=lines.append, progress=False)
    return stage, lines


def test_stage2_passes_and_replays(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    session = tmp_path / "stage2.session.jsonl"
    recording = RecordingBackend(FakeBackend(clock, [board]), session, clock.monotonic)
    stage, lines = make(clock, recording, full_hex, tmp_path)
    assert stage.run(), lines[-1]
    recording.recorder.close()
    steps = {line["step"]: line for line in lines}
    assert list(steps) == STEPS
    assert all(line["result"] == "pass" for line in lines)
    assert steps["2.2 drives"]["values"]["9"]["rom"] == "dos1581"
    assert steps["2.3 status"]["values"]["10"].startswith("73, CBM DOS V2.6 1541")
    assert steps["2.9 write protect"]["values"]["9"] == {
        "protected": False,
        "register": "0x4001",
        "bit": 6,
    }
    assert len(steps["2.8 safety"]["values"]["refused"]) == 20
    assert steps["2.10 IEC timing"]["values"]["8"]["ok"]
    assert steps["2.12 read_d64"]["values"]["bytes"] == 683 * 256
    path = stage.write("T")
    assert path.name == f"stage2-{BUILD_A[:12]}-T.jsonl"
    replayed, replay_lines = make(clock, ReplayBackend(session), full_hex, tmp_path)
    assert not replayed.run()
    assert [line["values"] for line in replay_lines[:12]] == [line["values"] for line in lines[:12]]
    failed = replay_lines[12]["values"]
    assert failed["error"] == "selftest failed: timer"
    assert failed["selftest"]["timer"]["result"] == "fail"
    assert failed["selftest"]["echo"] == lines[12]["values"]["echo"]


def test_stage2_refuses_an_unpowered_bus(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock, powered=False)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    assert lines[-1]["step"] == "2.0a bus powered"
    assert "bus unpowered" in lines[-1]["values"]["error"]


def test_stage2_needs_stage1(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A, last="fail")
    stage1_record(tmp_path / "other", BUILD_B)
    assert passed_stage1(tmp_path / "art", BUILD_A) is None
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    assert "run --stage 1" in lines[-1]["values"]["error"]


def test_stage2_names_missing_drives_and_wrong_build(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8, 11])
    assert not stage.run()
    assert lines[-1]["step"] == "2.2 drives" and "missing [11]" in lines[-1]["values"]["error"]
    other = write_hex(tmp_path / "b.hex", full_data(BUILD_B))
    stage1_record(tmp_path / "art", BUILD_B)
    stage, lines = make(clock, FakeBackend(clock, [board]), other, tmp_path)
    assert not stage.run()
    assert "build id" in lines[-1]["values"]["error"]


def test_stage2_records_unmatched_roms_and_fails_without_a_model(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock, {8: "1541"})
    board.iec.edges = [(0.2, Lines.CLK | Lines.DATA), (1.5, Lines(0))]
    board.iec.devices[8] = FakeDrive("1541", seed=7)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    stage.run()
    found = next(line for line in lines if line["step"] == "2.2 drives")
    assert found["result"] == "pass"
    assert found["values"]["8"] == {
        "rom": None,
        "sha256": hashlib.sha256(synthetic_rom("1541", 7).tobytes()).hexdigest(),
        "model": "1541",
    }
    drive = board.iec.devices[8]
    drive.model = dataclasses.replace(drive.model, power_on="OTHER DOS")
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert not stage.run()
    assert lines[-1]["step"] == "2.2 drives" and "no model [8]" in lines[-1]["values"]["error"]


def test_stage2_skips_d64_without_a_1541_or_1571(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock, {9: "1581"})
    board.iec.edges = [(0.2, Lines.DATA), (1.0, Lines(0))]
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, no_reset=True)
    assert stage.run(), lines[-1]
    assert lines[-1]["result"] == "skipped"


@pytest.mark.parametrize(
    "boot_s, edges, error",
    [
        (1.2, [], "CLK|DATA still held at the sniff's end"),
        (1.2, [(0.5, Lines.CLK)], "CLK still held"),
        (0.0, [], "released at the sniff's start"),
    ],
)
def test_stage2_fails_without_a_boot_release(clock, full_hex, tmp_path, boot_s, edges, error):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock)
    board.iec.boot_s = boot_s
    board.iec.boot_clk_s = min(boot_s, board.iec.boot_clk_s)
    board.iec.edges = edges
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    failed = next(line for line in lines if line["result"] == "fail")
    assert failed["step"] == "2.1 bus reset" and error in failed["values"]["error"]


def test_stage2_takes_one_wired_or_release_from_three_drives(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock)
    assert len(board.iec.devices) == 3
    board.iec.edges = [(1.5, Lines(0))]
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert stage.run(), lines[-1]
    sniff = lines[2]["values"]["sniff"]
    assert sniff["edges"] == 2 and sniff["first_lines"] == "CLK|DATA"


def test_cli_verify_stage2_and_active_trace(clock, board, full_hex, tmp_path, monkeypatch):
    monkeypatch.setattr("xumer.dos.drive_roms", rom_entries)
    stage1_record(tmp_path / "art", BUILD_A)
    backend = FakeBackend(clock, [board])
    out = io.StringIO()
    argv = ["--json", "verify", "--stage", "2", "--hex", str(full_hex), "--no-progress"]
    argv += ["--artifacts", str(tmp_path / "art"), "--drives", "8,9,10"]
    assert cli.main(argv, backend=backend, clock=clock, stdout=out) == 0, out.getvalue()[-600:]
    results = [json.loads(line) for line in out.getvalue().splitlines()]
    assert results[-1]["passed"]
    assert list((tmp_path / "art").glob("stage2-*.session.jsonl"))
    out = io.StringIO()
    argv = ["--json", "trace", "--active", "--", "status", "8"]
    assert cli.main(argv, backend=backend, clock=clock, stdout=out) == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines[0]["op"] == "iec_talk" and lines[-1]["timing"]["ok"]
    assert any(line.get("driver") == 8 for line in lines)
    saved = tmp_path / "t.npz"
    argv = ["trace", "--active", "--out", str(saved), "--", "dir", "8"]
    assert cli.main(argv, backend=backend, clock=clock, stdout=io.StringIO()) == 0
    assert saved.exists()
    assert (
        cli.main(
            ["trace", "--active", "--", "reset"], backend=backend, clock=clock, stdout=io.StringIO()
        )
        == 0
    )
    out = io.StringIO()
    argv = ["--json", "trace", "--active", "--", "mr", "10", "0xF900", "255"]
    assert cli.main(argv, backend=backend, clock=clock, stdout=out) == 0
    ops = [json.loads(line).get("op") for line in out.getvalue().splitlines()]
    assert "iec_read" in ops
    out = io.StringIO()
    argv = ["--json", "trace", "--active", "--", "mr", "11", "0xF900", "255"]
    assert cli.main(argv, backend=backend, clock=clock, stdout=out) == 1
    assert "error" in json.loads(out.getvalue().splitlines()[-1])
    assert (
        cli.main(
            ["trace", "--active", "--", "load"], backend=backend, clock=clock, stdout=io.StringIO()
        )
        == 2
    )


def test_stage2_records_a_listed_count_that_differs_from_the_file(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    for drive in board.iec.devices.values():
        drive.disk.listed["HELLO"] = 664
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert stage.run(), lines[-1]
    step = next(line for line in lines if line["step"] == "2.4 directory and file")
    size = len(board.iec.devices[8].disk.files["HELLO"])
    assert step["values"]["8"]["listed_blocks"] == 664
    assert step["values"]["8"]["bytes"] == size and size < 664 * 254


@pytest.mark.parametrize(
    "reads, error",
    [
        ([b"", b"", b""], "no PRG entry reads"),
        ([b"ab", b"ac"], "read 2 then 2 bytes, different"),
    ],
)
def test_stage2_fails_an_empty_or_unstable_read(
    clock, board, full_hex, tmp_path, monkeypatch, reads, error
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    stage1_record(tmp_path / "art", BUILD_A)
    answers = iter(reads)
    monkeypatch.setattr("xumer.dos.Dos.read_file", lambda *args, **kwargs: next(answers))
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    assert lines[-1]["step"] == "2.4 directory and file"
    assert error in lines[-1]["values"]["error"]


ODD_FILES = (
    (b"@SAVE", 10),
    (b"A,B", 10),
    (b"WILD*", 10),
    (b"GONE", 0),
    (b"GOOD", 500),
)


def odd_board(clock):
    board = drive_board(clock, {8: "1541"})
    board.iec.edges = [(0.2, Lines.CLK | Lines.DATA), (1.5, Lines(0))]
    disk = synthetic_disk("1541", files=ODD_FILES)
    disk.files[b"GONE"] = b""
    board.iec.devices[8] = FakeDrive("1541", disk=disk)
    return board


def test_stage2_tries_prg_entries_in_order_and_records_bytes(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = odd_board(clock)
    board.iec.devices[8].errors[(1, 0)] = 23
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert stage.run(), lines[-1]
    steps = {line["step"]: line for line in lines}
    found = steps["2.4 directory and file"]["values"]["8"]
    assert found["file"] == b"GOOD".hex() and found["bytes"] == 502
    assert [entry["name"] for entry in found["tried"]] == [name.hex() for name, _ in ODD_FILES[:4]]
    assert [entry.get("skipped", "")[:4] for entry in found["tried"]] == [
        "refu",
        "DOS ",
        "DOS ",
        "",
    ]
    assert "frame" in found["tried"][3]["error"]
    header = steps["2.5 sector"]["values"]["8"]
    assert header["name"] == b"XUMER 1541".hex() == header["listing_name"]
    d64 = steps["2.12 read_d64"]["values"]
    assert d64["error_sectors"] == [{"track": 1, "sector": 0, "codes": [23, 23]}]
    assert d64["clean_sectors"] == 682


def test_stage2_fails_an_unreadable_header_sector(clock, board, full_hex, tmp_path, monkeypatch):
    stage1_record(tmp_path / "art", BUILD_A)

    def unreadable(*_args, **_kwargs):
        raise DriveError(21, "READ ERROR", 18, 0)

    monkeypatch.setattr("xumer.dos.Dos.read_sector", unreadable)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    assert lines[-1]["step"] == "2.5 sector" and "18/0" in lines[-1]["values"]["error"]


def test_stage2_header_padded_with_spaces(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = odd_board(clock)
    disk = board.iec.devices[8].disk
    disk.name = b"\x14\x14XUMER"
    header = bytearray(disk.sector(18, 0))
    header[0x90:0xA0] = disk.name.ljust(16, b" ")
    disk.sectors[(18, 0)] = bytes(header)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert stage.run(), lines[-1]
    found = next(line for line in lines if line["step"] == "2.5 sector")["values"]["8"]
    assert found["name"] == found["listing_name"] == disk.name.hex()


def failing_after(stage, board, name, **lines):
    """Make step `name` hang or hold the given lines, then fail."""
    real = getattr(stage, name)

    def broken():
        real()
        for attr, value in lines.items():
            setattr(board.iec, attr, value)
        raise StepFailed("broken on purpose")

    setattr(stage, name, broken)


def test_stage2_recovers_a_hung_drive(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board.iec.hung = Lines.CLK | Lines.DATA
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert stage.run(), lines[-1]
    assert lines[2]["step"] == "2.1 bus reset: timeout"
    assert lines[3]["step"] == "recovery before 2.1 bus reset"
    assert lines[3]["result"] == "recovered"
    assert lines[3]["values"] == {
        "held": "CLK|DATA",
        "cleared_by": "reset by state",
        "reset": {"settle_s": 1.2, "attempts": 1, "lines": "none"},
    }
    path = stage.write("T")
    assert passed_record(tmp_path / "art", 2, BUILD_A, "2.12 read_d64") == path
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    failing_after(stage, board, "find_drives", hung=Lines.ATN)
    assert not stage.run()
    assert [line["step"] for line in lines[-2:]] == ["2.2 drives", "recovery after 2.2 drives"]
    assert lines[-1]["result"] == "recovered" and lines[-1]["values"]["held"] == "ATN"
    assert not board.iec.hung


@pytest.mark.parametrize(
    "lines, expected, cleared_by",
    [
        ({"talk_hold": Lines.CLK}, ["untalk"], "UNTALK"),
        ({"hung": Lines.CLK}, ["untalk", "reset"], "reset by state"),
        ({"hung": Lines.DATA}, ["reset"], "reset by state"),
    ],
)
def test_stage2_recovery_untalks_a_held_clk_before_a_reset(
    clock, board, full_hex, tmp_path, lines, expected, cleared_by
):
    stage1_record(tmp_path / "art", BUILD_A)
    stage, records = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    real, calls = stage.find_drives, []

    def broken():
        real()
        adapter = stage.adapter
        for name, owner, attr in (
            ("untalk", adapter.iec, "untalk"),
            ("reset", adapter, "reset_bus"),
        ):
            setattr(owner, attr, spy(calls, name, getattr(owner, attr)))
        for attr, value in lines.items():
            setattr(board.iec, attr, value)
        raise StepFailed("broken on purpose")

    stage.find_drives = broken
    assert not stage.run()
    assert records[-1]["step"] == "recovery after 2.2 drives"
    assert records[-1]["result"] == "recovered"
    assert records[-1]["values"]["cleared_by"] == cleared_by
    assert calls == expected
    assert not board.iec.read(0) & (Lines.CLK | Lines.DATA)


def spy(calls, name, real):
    """real, recording name in calls on each call."""

    def wrapped(*args, **kwargs):
        calls.append(name)
        return real(*args, **kwargs)

    return wrapped


def test_stage2_records_a_hold_the_reset_cannot_clear(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    find = stage.find_drives

    def find_then_hold():
        values = find()
        board.iec.held = Lines.DATA
        return values

    stage.find_drives = find_then_hold
    assert not stage.run()
    assert {line["step"] for line in lines if line["result"] == "noted"} == {"2.3 status: timeout"}
    lines = [line for line in lines if line["result"] != "noted"]
    assert [(line["step"], line["result"]) for line in lines[-2:]] == [
        ("2.3 status", "fail"),
        ("recovery after 2.3 status", "held"),
    ]
    assert lines[-2]["values"]["error"] == "bus reset: boot not done within 30 s, DATA held"
    assert lines[-1] == {
        **lines[-1],
        "step": "recovery after 2.3 status",
        "result": "held",
        "values": {"held": "DATA", "reset": "bus reset: boot not done within 30 s, DATA held"},
    }


def test_stage2_recovery_releases_its_own_outputs_first(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    real = stage.find_drives

    def talking():
        real()
        stage.adapter.set_lines(Lines.CLK)
        raise StepFailed("broken on purpose")

    stage.find_drives = talking
    assert not stage.run()
    assert lines[-1]["step"] == "2.2 drives"
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    find = stage.find_drives

    def unreachable():
        raise XumerTimeout("gone")

    def lost():
        find()
        stage.adapter.abort = unreachable
        raise StepFailed("broken on purpose")

    stage.find_drives = lost
    assert not stage.run()
    assert lines[-1]["step"] == "recovery after 2.2 drives"
    assert lines[-1]["result"] == "error" and lines[-1]["values"]["error"] == "gone"


def test_stage2_passes_blank_disks(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock)
    board.iec.edges = [(1.5, Lines(0))]
    for dev, drive in board.iec.devices.items():
        board.iec.devices[dev] = FakeDrive(
            drive.model.name, disk=synthetic_disk(drive.model.name, files=())
        )
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert stage.run(), lines[-1]
    steps = {line["step"]: line for line in lines}
    listed = steps["2.4 directory and file"]["values"]
    assert {dev: v["file"] for dev, v in listed.items()} == dict.fromkeys(
        ("8", "9", "10"), "not run: no PRG entry listed"
    )
    assert steps["2.5 sector"]["result"] == "pass"
    assert steps["2.12 read_d64"]["values"]["bytes"] == 683 * 256
    assert steps["2.12 read_d64"]["values"]["clean_sectors"] == 683


def test_stage2_retries_a_reset_that_leaves_a_drive_held(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board.iec.stick = [Lines.CLK | Lines.DATA, Lines(0), Lines.CLK | Lines.DATA]
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert stage.run(), [line["values"] for line in lines if line["result"] == "fail"]
    retried = [line for line in lines if line["result"] == "retried"]
    assert [(line["step"], line["values"]["held"]) for line in retried] == [
        ("2.1 bus reset: reset attempt 1", "CLK|DATA"),
        ("2.1 bus reset (sniff): reset attempt 1", "CLK|DATA"),
    ]
    assert retried[0]["values"]["error"] == "boot did not start"
    reset = next(line for line in lines if line["step"] == "2.1 bus reset")["values"]
    assert (reset["attempts"], reset["clk_s"], reset["settle_s"]) == (2, 0.083, 1.2)
    path = stage.write("T")
    assert passed_record(tmp_path / "art", 2, BUILD_A, "2.12 read_d64") == path


def test_stage2_fails_after_ten_hung_boots(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board.iec.stick = [Lines.CLK | Lines.DATA] * RESET_ATTEMPTS
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    attempts = [line["step"] for line in lines if line["result"] == "retried"]
    assert attempts == [f"2.1 bus reset: reset attempt {n}" for n in range(1, 11)]
    failed = next(line for line in lines if line["result"] == "fail")
    assert failed["step"] == "2.1 bus reset"
    assert failed["values"] == {
        "error": "bus reset: boot did not start in 10 attempts, CLK|DATA held",
        "type": "ResetFailed",
    }
    assert lines[-1]["step"] == "recovery after 2.1 bus reset"
    assert lines[-1]["result"] == "recovered"


def weak_board(clock, **drive):
    board = drive_board(clock, {8: "1571"})
    board.iec.edges = [(1.5, Lines(0))]
    target = board.iec.devices[8]
    for name, value in drive.items():
        setattr(target, name, value)
    return board, target


def test_stage2_records_a_sector_unstable_on_disk(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board, drive = weak_board(clock)
    good = drive.disk.sector(5, 14)
    variants = [good, good[:99] + b"\x1b\x01" + good[101:], good[:104] + b"\xff" + good[105:]]
    drive.weak = {(5, 14): variants}
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert stage.run(), lines[-1]
    d64 = lines[-1]["values"]
    assert d64["unstable_sectors"] == [
        {"track": 5, "sector": 14, "status": "00, OK,00,00", "positions": [99, 100]}
    ]
    assert drive.block_reads[(5, 14)] == 3 and drive.transfers[(5, 14)] == 4
    assert b"B-P:2 0" in drive.commands


def test_stage2_fails_a_buffer_that_changes_on_the_bus(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board, drive = weak_board(clock, flips={((5, 14), 2), ((5, 14), 4)})
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert not stage.run()
    failed = next(line for line in lines if line["result"] == "fail")
    assert failed["step"] == "2.12 read_d64"
    assert failed["values"]["error"] == (
        "device 8: one buffer transferred twice differs:"
        " [{'track': 5, 'sector': 14, 'status': '00, OK,00,00'}]"
    )
    assert drive.block_reads[(5, 14)] == 3


def test_stage2_records_both_reads_dos_codes(clock, full_hex, tmp_path, monkeypatch):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock, {8: "1571"})
    board.iec.edges = [(1.5, Lines(0))]
    drive = board.iec.devices[8]
    drive.errors = {(5, 14): 23, (26, 4): 27}
    real = Dos.read_d64

    def then_clean(self, *args, **kwargs):
        result = real(self, *args, **kwargs)
        drive.errors = {(26, 4): 27}
        return result

    monkeypatch.setattr(Dos, "read_d64", then_clean)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path, drives=[8])
    assert stage.run(), lines[-1]
    assert lines[-1]["values"]["error_sectors"] == [
        {"track": 5, "sector": 14, "codes": [23, 0]},
        {"track": 26, "sector": 4, "codes": [27, 27]},
    ]


@pytest.mark.parametrize("before", [0, 1, 2, 3])
def test_planned_resets_stop_on_first_failed_pulse(clock, board, full_hex, tmp_path, before):
    stage1_record(tmp_path / "art", BUILD_A)
    board.iec.stick = [Lines(0)] * before + [Lines.CLK, Lines.DATA]
    stage, records = make(
        clock, FakeBackend(clock, [board]), full_hex, tmp_path, planned_resets_only=True
    )
    assert not stage.run()
    assert board.iec.stick == [Lines.DATA]
    assert [r["step"].split()[0] for r in records if r["result"] == "fail"] == [
        ("2.1", "2.1", "2.3", "2.11")[before]
    ]


def test_planned_resets_refuse_a_held_bus(clock, board, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board.iec.hung = Lines.DATA
    board.iec.stick = [Lines.CLK]
    stage, records = make(
        clock, FakeBackend(clock, [board]), full_hex, tmp_path, planned_resets_only=True
    )
    assert not stage.run()
    assert board.iec.stick == [Lines.CLK]
    assert any("initial bus held" in str(r["values"]) for r in records)


@pytest.mark.parametrize("partial", [b"", bytes.fromhex("00000040 10006300 ff")])
def test_active_timeout_replay(clock, board, tmp_path, monkeypatch, partial):
    read = board.device.bulk_in

    def interrupted(endpoint, length, timeout):
        if length == 65536:
            raise XumerTimeout(partial=partial)
        return read(endpoint, length, timeout)

    monkeypatch.setattr(board.device, "bulk_in", interrupted)
    session = tmp_path / "capture.jsonl"
    saved = tmp_path / "trace.npz"
    argv = ["--json", "trace", "--active", "--out", str(saved), "--", "status", "8"]
    backend = FakeBackend(clock, [board])
    for capture in (True, False):
        out = io.StringIO()
        if capture:
            args = [*argv[:2], "--record", str(session), *argv[2:]]
        else:
            backend = ReplayBackend(session)
            args = argv
        assert cli.main(args, backend=backend, clock=clock, stdout=out) == cli.FAILED
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        assert lines[0]["op"] == "iec_talk" and lines[0]["incomplete"]
        assert not lines[-2]["timing"]["ok"]
        assert "no status" in lines[-1]["error"]
        with np.load(saved) as trace:
            assert trace["incomplete_0"]
            assert np.asarray(trace["records_0"]).tobytes() == partial[:8]
            assert np.asarray(trace["events_0"])["outputs"].tolist() == ([3] if partial else [])
        saved.unlink()
