"""Stage 1 against the fake board running the full image."""

import io
import json

import pytest

from tests.helpers import BUILD_A, BUILD_B, full_data, image_data, write_hex
from xumer import cli
from xumer.fake import FakeBackend, FakeBoard
from xumer.errors import Disconnected
from xumer.flash import APP_WAIT_S, Flasher
from xumer.selftest import Check, Selftest
from xumer.verify import Stage1, Stage1Config, StepFailed, passed_stage0


def stage0_record(artifacts, build_id, guard="pass"):
    artifacts.mkdir(parents=True, exist_ok=True)
    path = artifacts / f"stage0-{build_id[:12]}-T.jsonl"
    steps = ["0.1 inventory", "0.3 flash minimal", "0.6 guarded boot"]
    lines = [
        {"step": step, "result": guard if step.startswith("0.6") else "pass", "build_id": build_id}
        for step in steps
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return path


@pytest.fixture(name="minimal_board")
def fixture_minimal_board(clock):
    """A board on build A's minimal image, about to be flashed with the full one."""
    from xumer import hexfile  # pylint: disable=import-outside-toplevel

    return FakeBoard(clock, image=hexfile.parse(hexfile.dump(image_data(BUILD_A))))


@pytest.fixture(name="full_hex")
def fixture_full_hex(tmp_path):
    return write_hex(tmp_path / "full.hex", full_data(BUILD_A))


def make(clock, board, full_hex, tmp_path, **kwargs):
    config = Stage1Config(
        hex=full_hex, artifacts=tmp_path / "art", round_trips=1, sniff_s=1.0, **kwargs
    )
    lines = []
    st = Stage1(config, FakeBackend(clock, [board]), clock, report=lines.append, progress=False)
    return st, lines


def by_step(lines):
    return {line["step"]: line for line in lines}


def test_stage1_unpowered(clock, minimal_board, full_hex, tmp_path):
    stage0_record(tmp_path / "art", BUILD_A)
    st, lines = make(clock, minimal_board, full_hex, tmp_path, drives_off=True)
    assert st.run()
    steps = by_step(lines)
    assert list(steps) == [
        "1.0 stage 0 record",
        "1.1 flash full image",
        "1.1a outputs released",
        "1.2 round trip 1",
        "1.3 selftest",
        "1.4 lines",
        "1.5 loopback",
        "1.6 sniff idle",
        "1.7 abort",
        "1.8 reboot and boot-loop",
    ]
    assert steps["1.1 flash full image"]["values"]["identity"]["image_kind"] == "full"
    values = steps["1.1a outputs released"]["values"]
    assert values["drives_off"]
    assert set(values["outputs"].values()) == {0}
    assert len(values["outputs"]) == 6
    assert steps["1.4 lines"]["values"]["ATN"] and not steps["1.4 lines"]["values"]["SRQ"]
    assert steps["1.5 loopback"] | {"time": 0} == steps["1.5 loopback"] | {
        "result": "skipped",
        "values": {"reason": "bus unpowered: no pull-ups"},
        "time": 0,
    }
    assert steps["1.6 sniff idle"]["values"]["end"] == "duration"
    assert steps["1.7 abort"]["values"]["abort_ms"] <= 25
    assert steps["1.8 reboot and boot-loop"]["values"]["reset_causes"] == ["0x08", "0x08"]
    path = st.write("T")
    assert path.name == f"stage1-{BUILD_A[:12]}-T.jsonl"


def test_stage1_powered(clock, minimal_board, full_hex, tmp_path):
    stage0_record(tmp_path / "art", BUILD_A)
    minimal_board.iec.powered = True
    st, lines = make(clock, minimal_board, full_hex, tmp_path)
    assert st.run()
    steps = by_step(lines)
    assert steps["1.5 loopback"]["result"] == "pass"
    assert not any(v for k, v in steps["1.4 lines"]["values"].items() if k != "outputs")


def test_needs_a_passing_stage0(clock, minimal_board, full_hex, tmp_path):
    stage0_record(tmp_path / "art", BUILD_B)
    stage0_record(tmp_path / "art2", BUILD_A, guard="skipped")
    assert passed_stage0(tmp_path / "art2", BUILD_A) is None
    st, lines = make(clock, minimal_board, full_hex, tmp_path)
    assert not st.run()
    assert len(lines) == 1 and "no passing stage 0 record" in lines[0]["values"]["error"]


@pytest.mark.parametrize(
    "powered, error",
    [(True, "expected an unpowered IEC bus"), (False, "outputs 0x1f after bad_request")],
)
def test_output_checks_stop_the_stage(clock, minimal_board, full_hex, tmp_path, powered, error):
    stage0_record(tmp_path / "art", BUILD_A)
    minimal_board.iec.powered = powered
    if not powered:
        minimal_board.faults.add("keep_outputs")
    st, lines = make(clock, minimal_board, full_hex, tmp_path, drives_off=True)
    assert not st.run()
    assert lines[-1]["step"] == "1.1a outputs released"
    assert error in lines[-1]["values"]["error"]


def test_failing_steps(clock, minimal_board, full_hex, tmp_path):
    stage0_record(tmp_path / "art", BUILD_A)
    st, _ = make(clock, minimal_board, full_hex, tmp_path)
    st.flash_full()
    minimal_board.iec.edges = [(0.5, minimal_board.iec.unpowered_lines)]
    minimal_board.iec.edges.append((0.6, minimal_board.iec.unpowered_lines))
    with pytest.raises(Exception, match="edges after the first"):
        st.sniff_idle()
    minimal_board.iec.unpowered_lines = minimal_board.iec.unpowered_lines.__class__(3)
    with pytest.raises(Exception, match="DATA released"):
        st.read_lines()
    minimal_board.reboot_delay = 30.0
    with pytest.raises(Exception, match="adapter"):
        st.reboots()


def test_reboot_reopens_by_serial_not_the_old_address(
    clock, minimal_board, full_hex, tmp_path, monkeypatch
):
    stage0_record(tmp_path / "art", BUILD_A)
    st, _ = make(clock, minimal_board, full_hex, tmp_path)
    st.flash_full()
    minimal_board.stale_s = 0.5
    before = minimal_board.address
    assert st.reboots() == {"reset_causes": ["0x08", "0x08"]}
    assert minimal_board.address == before + 2

    def gone(_):
        raise Disconnected("1209:0001 at 1:9 is gone")

    monkeypatch.setattr(Flasher, "identify_app", gone)
    start = clock.now
    with pytest.raises(StepFailed, match="no application within 10 s: 1209:0001 at 1:9 is gone"):
        st.reboots()
    assert clock.now - start >= APP_WAIT_S


def test_cli_stage1(clock, minimal_board, full_hex, tmp_path):
    stage0_record(tmp_path / "art", BUILD_A)
    backend = FakeBackend(clock, [minimal_board])
    argv = ["--json", "verify", "--stage", "1", "--hex", str(full_hex)]
    argv += ["--artifacts", str(tmp_path / "art"), "--no-progress", "--no-reset"]
    out = io.StringIO()
    assert cli.main(argv, backend=backend, clock=clock, stdout=out) == 0
    final = json.loads(out.getvalue().splitlines()[-1])
    assert final["passed"] and "stage1-" in final["record"]
    assert list((tmp_path / "art").glob("stage1-*.session.jsonl"))
    missing = ["verify", "--stage", "0", "--hex", str(full_hex), "--artifacts", str(tmp_path)]
    assert cli.main(missing, backend=backend, clock=clock, stdout=io.StringIO()) == 2


def test_a_failed_selftest_keeps_every_result(
    clock, minimal_board, full_hex, tmp_path, monkeypatch
):
    stage0_record(tmp_path / "art", BUILD_A)
    loopback = {name: {"asserted": True, "crosstalk": "none"} for name in ("CLK", "DATA")}
    loopback["SRQ"] = {"asserted": False, "crosstalk": "DATA"}

    def failing(self):
        self.checks = [Check("echo", "pass", {"sizes": 3}), Check("loopback", "fail", loopback)]
        return False

    monkeypatch.setattr(Selftest, "run", failing)
    st, lines = make(clock, minimal_board, full_hex, tmp_path)
    assert not st.run()
    failed = lines[-1]["values"]
    assert lines[-1]["step"] == "1.3 selftest"
    assert failed["error"] == "selftest failed: loopback"
    assert failed["selftest"]["loopback"] == {"result": "fail", **loopback}
    assert failed["selftest"]["echo"] == {"result": "pass", "sizes": 3}
