"""The xumer command line tool against the fake device layer."""

import io
import json

import pytest

from tests.helpers import BUILD_A, BUILD_B, full_board
from xumer import cli, udev
from xumer.constants import Lines
from xumer.fake import FakeBackend


def run(argv, backend, clock):
    out = io.StringIO()
    code = cli.main(argv, backend=backend, clock=clock, stdout=out)
    return code, out.getvalue()


def test_identify_and_caps(backend, clock):
    code, text = run(["identify"], backend, clock)
    assert code == 0
    assert f"build_id: {BUILD_A}" in text
    code, text = run(["--json", "identify"], backend, clock)
    assert json.loads(text)["image_kind"] == "minimal"
    code, text = run(["caps"], backend, clock)
    assert text.strip() == "dfu_entry"
    code, text = run(["caps", "--json"], backend, clock)
    assert json.loads(text) == {"caps": ["dfu_entry"]}


def test_identify_reports_bootloader(backend, board, clock):
    board.switch("bootloader", 0)
    code, text = run(["identify"], backend, clock)
    assert code == 0
    assert "03eb:2ff0" in text


def test_flash_modes(backend, board, clock, hex_b):
    code, text = run(["flash", "--no-progress", str(hex_b)], backend, clock)
    assert code == 0, text
    assert f"build {BUILD_B}" in text.splitlines()[-1]
    code, text = run(["flash", "--enter-only"], backend, clock)
    assert code == 0
    assert backend.devices()[0].ident == "03eb:2ff0"
    code, text = run(["--json", "flash", "--start-only"], backend, clock)
    assert code == 0
    assert json.loads(text.splitlines()[-1])["name"] == "start"
    code, text = run(["flash", "--start-only"], backend, clock)
    assert code == 2
    assert "no bootloader" in text
    board.faults.add("corrupt_write")
    code, text = run(["flash", "--no-progress", str(hex_b)], backend, clock)
    assert code == 1
    assert "differs" in text


def test_flash_dry_run_and_bad_hex(backend, clock, hex_b, tmp_path):
    code, _ = run(["flash", "--dry-run", "--no-progress", str(hex_b)], backend, clock)
    assert code == 0
    bad = tmp_path / "bad.hex"
    bad.write_text("nonsense\n")
    code, text = run(["flash", str(bad)], backend, clock)
    assert code == 1
    assert "Intel HEX" in text


def test_reset_adapter(backend, board, clock):
    code, text = run(["reset", "--adapter"], backend, clock)
    assert (code, text.strip()) == (0, "abort: idle")
    code, text = run(["--json", "reset", "--adapter", "--reboot"], backend, clock)
    assert json.loads(text) == {"reboot": True}
    assert backend.devices() == []
    clock.sleep(board.reboot_delay)
    assert backend.devices()[0].ident == "1209:0001"


def test_no_adapter_is_usage_error(clock):
    code, text = run(["identify"], FakeBackend(clock), clock)
    assert code == 2
    assert "no xumer adapter" in text


def test_record_option(backend, clock, tmp_path):
    path = tmp_path / "s.jsonl"
    code, _ = run(["identify", "--record", str(path)], backend, clock)
    assert code == 0
    assert json.loads(path.read_text().splitlines()[0])["format"] == "xumer-session"


def test_udev_print_and_install(monkeypatch, tmp_path, capsys):
    assert cli.main(["udev"]) == 0
    assert 'ATTR{product}=="xumer ZoomFloppy"' in capsys.readouterr().out
    target = tmp_path / "60-xumer.rules"
    real = udev.install
    monkeypatch.setattr(udev, "install", lambda: real(target, run=lambda *a, **k: None))
    out = io.StringIO()
    assert cli.main(["udev", "--install"], stdout=out) == 0
    assert target.read_text().count("uaccess") == 2


def test_usage_errors():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["flash"])
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["verify", "--stage", "4", "--hex", "x"])


@pytest.fixture(name="full")
def fixture_full(clock):
    return full_board(clock, powered=True)


def test_selftest(full, clock):
    backend = FakeBackend(clock, [full])
    code, text = run(["--json", "selftest", "--no-progress", "--no-reset"], backend, clock)
    assert code == 0, text
    checks = [json.loads(line) for line in text.splitlines()]
    assert [c["name"] for c in checks] == [
        "echo",
        "power",
        "stuck lines",
        "loopback",
        "timer",
        "report",
    ]
    full.iec.powered = False
    code, text = run(["selftest", "--no-progress", "--require-powered"], backend, clock)
    assert code == 1 and "power: fail" in text


def test_lines_read_set_and_watch(full, clock):
    backend = FakeBackend(clock, [full])
    code, text = run(["lines"], backend, clock)
    assert (code, text.split()[0]) == (0, "ATN=released")
    code, text = run(["--json", "lines", "--set", "CLK", "--set", "DATA"], backend, clock)
    assert json.loads(text)["outputs"] == 6
    full.iec.edges = []
    code, text = run(["--json", "lines", "--watch", "--for", "0.5"], backend, clock)
    assert code == 0 and len(text.splitlines()) == 1
    full.iec.held = Lines.SRQ
    code, text = run(["lines", "--watch", "--for", "0.2"], backend, clock)
    assert "SRQ=asserted" in text.splitlines()[0]


def test_trace_and_sniff(full, clock, tmp_path):
    backend = FakeBackend(clock, [full])
    out = tmp_path / "t.npz"
    code, text = run(
        ["--json", "trace", "--sniff", "0.5", "--out", str(out), "--no-progress"], backend, clock
    )
    summary = json.loads(text)
    assert code == 0 and summary["end"] == "duration" and out.exists()
    code, text = run(["sniff", "0.1", "--no-progress"], backend, clock)
    assert code == 0 and "end=duration" in text
    code, text = run(["sniff", "1", "--no-progress", "--timeout", "0.5"], backend, clock)
    assert code == 0


def test_bus_reset(full, clock):
    backend = FakeBackend(clock, [full])
    code, text = run(["--json", "reset"], backend, clock)
    assert (code, json.loads(text)) == (
        0,
        {"settle_s": 0.0, "clk_s": 0.0, "attempts": 1, "lines": "none"},
    )
    code, text = run(["reset", "--no-settle"], backend, clock)
    assert text.strip() == "bus reset: boot started None s, done None s, 1 attempt(s), lines none"
    full.iec.held = Lines.CLK
    code, text = run(["reset", "--settle", "0.5"], backend, clock)
    assert code == 1 and "boot did not start in 10 attempts, CLK held" in text
    full.iec.held = Lines(0)
    code, text = run(["reset", "--reboot"], backend, clock)
    assert code == 2 and "--reboot needs --adapter" in text
