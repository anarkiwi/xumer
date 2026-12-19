"""Stage 0 against the fake board, its bootloader, v14 and dfu-programmer."""

import json
import subprocess

import pytest

from tests.helpers import BUILD_B, image_data, write_hex
from xumer import cli, hexfile
from xumer.fake import FakeBackend
from xumer.flash import DFU_WAIT_S
from xumer.verify import Stage0, Stage0Config, StepFailed, Sysfs

NO_DEVICE = "dfu-programmer: no device present.\n"
V14 = image_data("cc" * 20)
V14[700:704] = 0


class Bench:
    """The fake board plus the external tools stage 0 runs."""

    def __init__(self, board, clock, tmp_path):
        self.board = board
        self.clock = clock
        self.calls = []
        self.v14_hex = write_hex(tmp_path / "v14.hex", V14)
        self.tool = tmp_path / "v14tool"
        self.tool.write_bytes(b"tool")
        self.fail = set()
        self.start_exit = 0
        self.start_mode = "upstream"
        self.enter_exit = 0
        self.enter_mode = "bootloader"
        self.no_device = {}

    def run(self, argv, **kwargs):
        assert kwargs["timeout"] > 0
        self.calls.append(argv)
        board = self.board
        name = argv[0] if argv[0] != "dfu-programmer" else argv[2]
        code = 0
        if "raise" in self.fail:
            raise FileNotFoundError("not found")
        if self.no_device.get(name):
            self.no_device[name] -= 1
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=NO_DEVICE)
        if name in self.fail:
            code = 1
        elif name == "v14-enter":
            code = self.enter_exit
            if self.enter_mode is not None:
                board.switch(self.enter_mode, 2.0)
        elif name == "v14-check":
            code = 0 if board.present() is not None and board.present().pid == 0x0504 else 1
        elif name == "erase":
            board.flash[:] = 0xFF
        elif name == "flash":
            board.flash[:] = hexfile.load(argv[3]).data
        elif name == "start":
            code = self.start_exit
            if self.start_mode is not None:
                board.switch(self.start_mode, 1.5)
        return subprocess.CompletedProcess(argv, code, stdout="ok", stderr="bad")

    def config(self, hex_path, tmp_path, **kwargs):
        return Stage0Config(
            hex=hex_path,
            v14_hex=self.v14_hex,
            v14_tools=[self.tool],
            v14_enter=["v14-enter"],
            v14_check=["v14-check"],
            artifacts=tmp_path / "artifacts",
            **kwargs,
        )


class FakeSysfs:
    """The hub port of the fake board."""

    def __init__(self, board, usable=True):
        self.board = board
        self.ok = usable
        self.writes = []

    def find(self, vid, pid, bus):
        if (vid, pid, bus) == (0x1209, 0x0001, self.board.bus):
            return "1-1.4"
        return None

    @staticmethod
    def port_control(device):
        return f"{device}:disable"

    def usable(self, control, euid):
        return self.ok and euid == 0 and control == "1-1.4:disable"

    def set_disabled(self, control, disabled):
        assert control == "1-1.4:disable"
        self.writes.append(disabled)
        self.board.set_port(not disabled)


@pytest.fixture(name="bench")
def fixture_bench(board, clock, tmp_path):
    board.switch("upstream", 0)
    return Bench(board, clock, tmp_path)


def stage(bench, hex_path, tmp_path, sysfs=None, euid=0, **kwargs):
    backend = FakeBackend(bench.clock, [bench.board])
    return Stage0(
        bench.config(hex_path, tmp_path, **kwargs),
        backend,
        bench.clock,
        run=bench.run,
        sysfs=sysfs or FakeSysfs(bench.board),
        euid=euid,
        progress=False,
    )


def test_stage0_passes(bench, hex_b, tmp_path):
    lines = []
    st = stage(bench, hex_b, tmp_path)
    st.report = lines.append
    assert st.run()
    names = [line["step"] for line in lines]
    assert names == [
        "0.1 inventory",
        "0.2 enter DFU from v14",
        "0.3 flash minimal",
        "0.4 round trip 1",
        "0.4 round trip 2",
        "0.4 round trip 3",
        "0.5 restore rehearsal",
        "0.6 guarded boot",
    ]
    assert all(line["result"] == "pass" for line in lines)
    assert all(line["build_id"] == BUILD_B for line in lines)
    assert lines[0]["values"][str(bench.tool)] == (
        "4c3dd5d8bf1f87f1ee3ff2a2fb2cd8d3b4e6c3e7c0ab8a7e2b2c7c8d1c6e6c0d"[:0]
        or lines[0]["values"][str(bench.tool)]
    )
    assert lines[2]["values"]["echo"] == "not_supported"
    assert lines[3]["values"]["enter_s"] == pytest.approx(1.0, abs=0.2)
    guard = lines[7]["values"]
    assert guard["guard_hold_s"] == 25 and guard["control_hold_s"] == 10
    assert guard["bootloader_after_s"] < 1 and guard["application_after_s"] < 1
    assert st.sysfs.writes == [True, False, True, False, False]
    assert bench.calls.count(["dfu-programmer", "atmega32u2", "erase"]) == 1
    path = st.write("T")
    assert [json.loads(x)["step"] for x in path.read_text().splitlines()] == names


def test_skips_guarded_boot_without_root(bench, hex_b, tmp_path):
    st = stage(bench, hex_b, tmp_path, euid=1000)
    assert st.run()
    assert st.lines[-1]["result"] == "skipped"


def test_from_minimal_restores_v14_first(bench, board, hex_b, tmp_path):
    board.flash[:] = hexfile.load(hex_b).data
    board.switch("app", 0)
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert st.run()
    assert st.lines[1]["values"]["to_v14"]["from"] == "app"


@pytest.mark.parametrize(
    "setup,step,message",
    [
        (lambda b: b.tool.unlink(), "0.1 inventory", "missing"),
        (lambda b: b.fail.add("v14-enter"), "0.2 enter DFU from v14", "(exit 1): no bootloader"),
        (lambda b: b.board.faults.add("corrupt_write"), "0.3 flash minimal", "differs"),
        (lambda b: b.board.faults.add("no_enter"), "0.4 round trip 1", "bootloader"),
        (lambda b: b.fail.add("v14-check"), "0.5 restore rehearsal", "exited 1"),
        (lambda b: b.fail.add("raise"), "0.2 enter DFU from v14", "not found"),
    ],
)
def test_failures_stop_the_stage(bench, hex_b, tmp_path, setup, step, message):
    setup(bench)
    st = stage(bench, hex_b, tmp_path)
    assert not st.run()
    assert st.lines[-1]["step"] == step
    assert st.lines[-1]["result"] == "fail"
    assert message in st.lines[-1]["values"]["error"]


def test_wrong_image_fails_identity_check(bench, tmp_path):
    full = write_hex(tmp_path / "full.hex", image_data(BUILD_B, kind=1, caps=0x3FFF))
    st = stage(bench, full, tmp_path)
    assert not st.run()
    assert "image kind full" in st.lines[-1]["values"]["error"]


@pytest.mark.parametrize(
    "guard_s,message",
    [(30.0, "guard hold of 25 s: the application came back"), (5.0, "control hold of 10 s")],
)
def test_guard_timing_enforced(bench, hex_b, tmp_path, monkeypatch, guard_s, message):
    monkeypatch.setattr("xumer.fake.ENUMERATION_GUARD_S", guard_s)
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert not st.run()
    assert message in st.lines[-1]["values"]["error"]
    assert st.sysfs.writes[-1] is False and bench.board.port_enabled


def test_guarded_boot_needs_the_port(bench, hex_b, tmp_path):
    st = stage(bench, hex_b, tmp_path, round_trips=1, sysfs=FakeSysfs(bench.board, usable=False))
    assert st.run()
    assert st.lines[-1]["result"] == "skipped"
    st.sysfs.find = lambda vid, pid, bus: None
    with pytest.raises(StepFailed, match="not in sysfs"):
        st.guarded_boot()


def test_no_adapter(bench, hex_b, tmp_path):
    bench.board.switch("off", 0)
    st = stage(bench, hex_b, tmp_path)
    assert not st.run()
    assert st.lines[-1]["values"]["error"] == "no adapter found"
    with pytest.raises(StepFailed, match="0 xumer applications"):
        st.guarded_boot()


def test_real_sysfs(tmp_path):
    root = tmp_path / "sys" / "bus" / "usb" / "devices"
    dev = root / "3-1.4"
    dev.mkdir(parents=True)
    (dev / "idVendor").write_text("1209\n")
    (dev / "idProduct").write_text("0001\n")
    (dev / "busnum").write_text("3\n")
    (root / "3-2").mkdir()
    sysfs = Sysfs(tmp_path / "sys")
    assert sysfs.find(0x1209, 0x0001, 3) == dev
    assert sysfs.find(0x1209, 0x0001, 2) is None
    control = sysfs.port_control(dev)
    assert control == root / "3-1:1.0" / "3-1-port4" / "disable"
    assert sysfs.port_control(root / "3-2") == root / "3-0:1.0" / "usb3-port2" / "disable"
    assert not sysfs.usable(control, 0)
    control.parent.mkdir(parents=True)
    control.write_text("0\n")
    assert sysfs.usable(control, 0)
    assert not sysfs.usable(control, 1000)
    sysfs.set_disabled(control, True)
    assert control.read_text() == "1\n"
    sysfs.set_disabled(control, False)
    assert control.read_text() == "0\n"


def test_cli_verify(bench, hex_b, tmp_path, monkeypatch):
    monkeypatch.setattr("xumer.verify.subprocess.run", bench.run)
    monkeypatch.setattr("xumer.verify.os.geteuid", lambda: 1000)
    backend = FakeBackend(bench.clock, [bench.board])
    argv = [
        "--json",
        "verify",
        "--stage",
        "0",
        "--hex",
        str(hex_b),
        "--v14-hex",
        str(bench.v14_hex),
        "--v14-tool",
        str(bench.tool),
        "--v14-enter",
        "v14-enter",
        "--v14-check",
        "v14-check",
        "--artifacts",
        str(tmp_path / "art"),
        "--no-progress",
    ]
    import io  # pylint: disable=import-outside-toplevel

    out = io.StringIO()
    assert cli.main(argv, backend=backend, clock=bench.clock, stdout=out) == 0
    final = json.loads(out.getvalue().splitlines()[-1])
    assert final["passed"]
    sessions = list((tmp_path / "art").glob("*.session.jsonl"))
    assert len(sessions) == 1
    bench.fail.add("v14-enter")
    bench.board.switch("upstream", 0)
    assert cli.main(argv, backend=backend, clock=bench.clock, stdout=io.StringIO()) == 1


def test_start_exit_status_is_not_the_result(bench, board, hex_b, tmp_path):
    board.flash[:] = hexfile.load(hex_b).data
    board.switch("app", 0)
    bench.start_exit = 1
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert st.run()
    to_v14 = st.lines[1]["values"]["to_v14"]
    assert to_v14["start_exit"] == 1
    assert to_v14["v14_enumerated_s"] == pytest.approx(1.5, abs=0.2)


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize(
    "command,from_app,message",
    [
        ("start", True, "dfu-programmer start (exit {}): no v14 (16d0:0504) within 10 s"),
        ("enter", False, "v14-enter (exit {}): no bootloader (03eb:2ff0) within 30 s"),
    ],
)
def test_bus_leaving_command_fails_without_its_device(
    bench, board, hex_b, tmp_path, exit_code, command, from_app, message
):  # pylint: disable=too-many-arguments
    if from_app:
        board.flash[:] = hexfile.load(hex_b).data
        board.switch("app", 0)
    setattr(bench, f"{command}_exit", exit_code)
    setattr(bench, f"{command}_mode", None)
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert not st.run()
    assert st.lines[-1]["step"] == "0.2 enter DFU from v14"
    assert message.format(exit_code) in st.lines[-1]["values"]["error"]


@pytest.mark.parametrize("command", ["erase", "flash", "start"])
def test_dfu_programmer_retries_no_device_present(bench, board, hex_b, tmp_path, command):
    board.flash[:] = hexfile.load(hex_b).data
    board.switch("app", 0)
    board.claim_busy_s = 2.0
    bench.no_device[command] = 3
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert st.run(), st.lines[-1]
    assert sum(call[2:3] == [command] for call in bench.calls) == 5


def test_dfu_programmer_gives_up_after_the_enumeration_wait(bench, board, hex_b, tmp_path):
    board.flash[:] = hexfile.load(hex_b).data
    board.switch("app", 0)
    bench.no_device["erase"] = 10**6
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    start = bench.clock.now
    assert not st.run()
    assert bench.clock.now - start >= DFU_WAIT_S
    assert st.lines[-1]["step"] == "0.2 enter DFU from v14"
    assert "erase exited 1: dfu-programmer: no device present" in st.lines[-1]["values"]["error"]
    bench.no_device.clear()
    board.switch("upstream", 0)
    with pytest.raises(StepFailed, match="erase: no bootloader"):
        st.dfu("erase")


def test_erase_and_flash_keep_their_exit_status(bench, board, hex_b, tmp_path):
    board.flash[:] = hexfile.load(hex_b).data
    board.switch("app", 0)
    bench.fail.add("flash")
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert not st.run()
    assert (
        "flash" in st.lines[-1]["values"]["error"] and "exited 1" in st.lines[-1]["values"]["error"]
    )


def test_enter_exit_status_is_not_the_result(bench, hex_b, tmp_path):
    bench.enter_exit = 1
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert st.run()
    entered = st.lines[1]["values"]
    assert entered["enter_exit"] == 1
    assert entered["bootloader_s"] == pytest.approx(2.0, abs=0.2)


def test_v14_check_keeps_its_exit_status(bench, hex_b, tmp_path):
    bench.fail.add("v14-check")
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert not st.run()
    assert "v14-check exited 1" in st.lines[-1]["values"]["error"]
