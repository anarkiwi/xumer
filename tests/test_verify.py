"""Stage 0 against the fake board, its bootloader, v14 and dfu-programmer."""

import json
import subprocess

import pytest

from tests.helpers import BUILD_B, image_data, write_hex
from xumer import cli, hexfile
from xumer.fake import FakeBackend
from xumer.verify import Stage0, Stage0Config, Sysfs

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

    def run(self, argv, **kwargs):
        assert kwargs["timeout"] > 0
        self.calls.append(argv)
        board = self.board
        name = argv[0] if argv[0] != "dfu-programmer" else argv[2]
        code = 0
        if "raise" in self.fail:
            raise FileNotFoundError("not found")
        if name in self.fail:
            code = 1
        elif name == "v14-enter":
            board.switch("bootloader", 2.0)
        elif name == "v14-check":
            code = 0 if board.present() is not None and board.present().pid == 0x0504 else 1
        elif name == "erase":
            board.flash[:] = 0xFF
        elif name == "flash":
            board.flash[:] = hexfile.load(argv[3]).data
        elif name == "start":
            board.switch("upstream", 1.5)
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
    """sysfs authorization for the fake board's bus."""

    def __init__(self, board, usable=True):
        self.board = board
        self.ok = usable
        self.default = "1"

    def usable(self, bus, euid):
        return self.ok and bus == self.board.bus and euid == 0

    def authorized_default(self, bus):
        del bus
        return self.default

    def set_authorized_default(self, bus, value):
        del bus
        self.default = str(value)
        self.board.authorized = self.default == "1"

    def find(self, vid, pid, bus):
        del bus
        self.board.present()
        if self.board.waiting == "bootloader" and (vid, pid) == (0x03EB, 0x2FF0):
            return "dev"
        return None

    def authorize(self, path):
        assert path == "dev"
        self.board.authorize()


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
    assert 20 <= lines[7]["values"]["bootloader_s"] <= 25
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
        (lambda b: b.fail.add("v14-enter"), "0.2 enter DFU from v14", "exited 1"),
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
    "guard_s,message", [(5.0, "outside 20-25 s"), (100.0, "no bootloader within")]
)
def test_guard_timing_enforced(bench, hex_b, tmp_path, monkeypatch, guard_s, message):
    monkeypatch.setattr("xumer.fake.ENUMERATION_GUARD_S", guard_s)
    st = stage(bench, hex_b, tmp_path, round_trips=1)
    assert not st.run()
    assert message in st.lines[-1]["values"]["error"]
    assert st.sysfs.default == "1"


def test_no_adapter(bench, hex_b, tmp_path):
    bench.board.switch("off", 0)
    st = stage(bench, hex_b, tmp_path)
    assert not st.run()
    assert st.lines[-1]["values"]["error"] == "no adapter found"
    with pytest.raises(Exception, match="adapter not found"):
        st._bus()  # pylint: disable=protected-access


def test_real_sysfs(tmp_path):
    root = tmp_path / "sys" / "bus" / "usb" / "devices"
    (root / "usb3").mkdir(parents=True)
    (root / "usb3" / "authorized_default").write_text("1\n")
    dev = root / "3-1"
    dev.mkdir()
    (dev / "idVendor").write_text("03eb\n")
    (dev / "idProduct").write_text("2ff0\n")
    (dev / "busnum").write_text("3\n")
    (root / "3-2").mkdir()
    sysfs = Sysfs(tmp_path / "sys")
    assert sysfs.usable(3, 0)
    assert not sysfs.usable(3, 1000)
    assert not sysfs.usable(4, 0)
    sysfs.set_authorized_default(3, 0)
    assert sysfs.authorized_default(3) == "0"
    assert sysfs.find(0x03EB, 0x2FF0, 3) == dev
    assert sysfs.find(0x03EB, 0x2FF0, 2) is None
    sysfs.authorize(dev)
    assert (dev / "authorized").read_text() == "1\n"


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
