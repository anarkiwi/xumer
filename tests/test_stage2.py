"""Stage 2 against fake drives: the full checklist, its refusals, and record and replay."""

import dataclasses
import hashlib
import io
import json

import pytest

from tests.helpers import BUILD_A, BUILD_B, drive_board, full_data, write_hex
from xumer import cli
from xumer.constants import Lines
from xumer.fake import FakeBackend
from xumer.fakedrive import FakeDrive, rom_entries, synthetic_rom
from xumer.session import RecordingBackend, ReplayBackend
from xumer.stage2 import Stage2, Stage2Config
from xumer.verify import passed_stage1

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
    assert replay_lines[12]["values"]["error"].startswith('selftest failed: {"timer"')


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


def test_stage2_fails_without_boot_edges(clock, full_hex, tmp_path):
    stage1_record(tmp_path / "art", BUILD_A)
    board = drive_board(clock)
    stage, lines = make(clock, FakeBackend(clock, [board]), full_hex, tmp_path)
    assert not stage.run()
    assert lines[-1]["step"] == "2.1 bus reset"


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
    [([b"", b""], "0 then 0 bytes, identical"), ([b"ab", b"ac"], "2 then 2 bytes, different")],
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
