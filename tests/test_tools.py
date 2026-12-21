"""The generator, build-info and cycle checker tools."""

import json
import pathlib
import shutil
import subprocess

import pytest

from tools import buildinfo, cyclecheck, gen_spec, portcheck, sessiondump
from tests.helpers import drive_board
from xumer import capture, spec, stream
from xumer.adapter import COMMAND, Adapter
from xumer.constants import COMMAND_MAGIC, STATUS_MAGIC, Op
from xumer.identity import STATUS
from xumer.errors import DeviceNotPresent
from xumer.fake import FakeBackend
from xumer.session import RecordingBackend


@pytest.fixture(name="tree")
def fixture_tree(tmp_path):
    shutil.copytree(gen_spec.ROOT / "spec", tmp_path / "spec")
    return tmp_path


def test_repository_outputs_are_current():
    assert not gen_spec.stale(gen_spec.ROOT)


def test_generate_and_check(tree, capsys):
    assert gen_spec.main(["--root", str(tree), "--check"]) == 1
    assert "stale" in capsys.readouterr().out
    assert gen_spec.main(["--root", str(tree)]) == 0
    assert gen_spec.main(["--root", str(tree), "--check"]) == 0
    header = (tree / gen_spec.HEADER).read_text()
    assert "#define XU_USB_VID 4617\n" in header
    assert "#define XU_USB_IDENTIFY_MAGIC_CHARS 'X', 'U', 'M', 'R'\n" in header
    assert "#define XU_CAPS_MINIMAL_IMAGE_MASK 1ULL\n" in header
    assert "  X(XU_OPS_SNIFF)\n" in header
    toml = tree / "spec" / "xumer.toml"
    toml.write_text(toml.read_text().replace("pid = 0x0001", "pid = 0x0002"))
    assert gen_spec.main(["--root", str(tree), "--check"]) == 1


def test_module_matches_spec():
    namespace = {}
    exec(gen_spec.outputs(gen_spec.ROOT)[gen_spec.MODULE], namespace)  # pylint: disable=exec-used
    assert namespace["SPEC"] == spec.SPEC
    assert namespace["SPEC_DIGEST"] == spec.SPEC_DIGEST
    assert spec.SPEC["usb"]["requests"]["dfu_magic"] == 0x4446


def test_header_rejects_odd_strings():
    with pytest.raises(ValueError):
        gen_spec.c_string('quote"d')
    table = {"a": {"neg": -3, "flag": True, "f": 1.5, "l": [1, [2, 3]], "s": ["x"]}}
    macros = dict(gen_spec.c_macros(table))
    assert macros == {"XU_A_NEG": "(-3)", "XU_A_L_0": "1", "XU_A_L_1_0": "2", "XU_A_L_1_1": "3"}


def test_buildinfo(tmp_path, capsys):
    out = tmp_path / "b.h"
    commit = "0123456789abcdef0123456789abcdef01234567"
    assert buildinfo.main(["--out", str(out), "--commit", commit.upper(), "--dirty", "1"]) == 0
    text = out.read_text()
    assert "#define XU_BUILD_ID_BYTES 0x01, 0x23," in text
    assert "#define XU_BUILD_DIRTY 1\n" in text
    assert "XU_FW" not in text
    assert buildinfo.main(["--out", str(out), "--commit", "xyz"]) == 2
    assert "40 lower-case hex" in capsys.readouterr().err


def test_buildinfo_from_git(tmp_path):
    assert buildinfo.from_git(tmp_path) == ("0" * 40, True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "f").write_text("x")
    env = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(tmp_path), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), *env, "commit", "-qm", "m"], check=True)
    commit, dirty = buildinfo.from_git(tmp_path)
    assert len(commit) == 40 and not dirty
    (tmp_path / "f").write_text("y")
    assert buildinfo.from_git(tmp_path)[1]
    out = tmp_path / "h.h"
    assert buildinfo.main(["--out", str(out), "--root", str(tmp_path)]) == 0
    assert "#define XU_BUILD_DIRTY 1" in out.read_text()


DATA = pathlib.Path(__file__).parent / "data"
TIMED = (DATA / "timed_full.dis").read_text()
TIMED_NM = (DATA / "timed_full.nm").read_text()


def check_timed(disassembly=TIMED, nm=TIMED_NM, **consts):
    found = cyclecheck.symbols(nm)
    addresses = {name: address for address, name in found}
    values = {name: address for address, name in found if cyclecheck.CONSTANT.match(name)}
    if "xu_sniff_table" in addresses:
        values["xu_sniff_table"] = addresses["xu_sniff_table"] & 0xFFFF
    values.update(consts)
    sections = cyclecheck.timed_sections(addresses)
    code = cyclecheck.parse_disassembly(disassembly)
    return cyclecheck.check(sections, addresses, values, code, spec.SPEC)


def mutate(old, new):
    assert TIMED.count(old) == 1
    return TIMED.replace(old, new)


def failing(result):
    return {line.split(" | ")[1] for line in result[0] if line.endswith("FAIL")}


def test_cyclecheck_built_sections_pass():
    lines, failures = check_timed()
    assert not failures
    assert "sniff | loop period, no change | = 12 | [12] | ok" in lines
    assert "sniff | change -> next sample | = 40 | [40] | ok" in lines
    assert "release_clk | release -> first poll | = 6 | [6] | ok" in lines
    assert len([line for line in lines if line.startswith("release_")]) == 5 * 7


def test_cyclecheck_catches_timing_changes():
    slow_idle = mutate("20ce:\t00 00       \tnop", "20ce:\t00 00       \tlpm")
    assert failing(check_timed(slow_idle)) == {
        "loop period, no change",
        "every loop path keeps the phase",
    }
    wrong_offset = mutate("sbiw\tr24, 0x07", "sbiw\tr24, 0x06")
    assert failing(check_timed(wrong_offset)) == {"timestamp offset subtracted"}
    short_bank = mutate("2140:\t00 00       \tnop", "2140:\t00 00       \tsei")
    assert failing(check_timed(short_bank)) == {"no sei, reti or calls"}
    assert failing(check_timed(xc_sniff_stamp_offset=6)) == {
        "sample -> timestamp read",
        "timestamp offset subtracted",
    }
    assert failing(check_timed(xc_sniff_sync_target=2)) == {"sync target"}
    assert failing(check_timed(xu_sniff_table=0x180)) == {"line table 256-byte aligned"}
    short_count = mutate("ldi\tr26, 0xAC\t; 172\n    21aa", "ldi\tr26, 0xAB\t; 171\n    21aa")
    assert failing(check_timed(short_count)) == {"counter loads polls + 1"}
    assert failing(check_timed(xc_release_polls=10000)) == {
        "counter loads polls + 1",
        "polls x period",
    }


def test_cyclecheck_rejects_unchecked_loops_and_sections():
    loose = mutate("rjmp\t.-22     \t; 0x20c0", "rjmp\t.-18     \t; 0x20c4")
    assert failing(check_timed(loose)) == {"paths"}
    extra = TIMED_NM + "00002300 T xt_foo_enter\n00002302 T xt_foo_exit\n"
    assert failing(check_timed(nm=extra)) == {"checker rules"}
    missing = TIMED_NM.replace("T xt_sniff_stamp\n", "T unrelated\n")
    assert failing(check_timed(nm=missing)) == {"labels"}
    assert cyclecheck.check({}) == ([cyclecheck.HEADER], [])
    skip_last = "    100:\tb0 99       \tsbic\t0x16, 0\t; 22\n"
    with pytest.raises(cyclecheck.CheckError):
        cyclecheck.paths(cyclecheck.parse_disassembly(skip_last), 0x100, set())


def tool_script(path, text):
    path.write_text(f"#!/bin/sh\ncat <<'END'\n{text}END\n")
    path.chmod(0o755)
    return str(path)


def test_cyclecheck_main(tmp_path, capsys):
    nm = tool_script(tmp_path / "nm", TIMED_NM)
    objdump = tool_script(tmp_path / "objdump", TIMED)
    report = tmp_path / "r.txt"
    argv = ["a.elf", "--spec", str(gen_spec.ROOT / "spec" / "xumer.toml"), "--report", str(report)]
    assert cyclecheck.main([*argv, "--nm", nm, "--objdump", objdump]) == 0
    assert report.read_text().endswith("6 timed section(s), 0 failure(s)\n")
    tool_script(tmp_path / "objdump", mutate("sbiw\tr24, 0x07", "sbiw\tr24, 0x06"))
    assert cyclecheck.main([*argv, "--nm", nm, "--objdump", objdump]) == 1
    assert "timestamp offset subtracted" in capsys.readouterr().err


PORTS = """
     9b8:\t0c 94 00 38 \tjmp\t0x7000\t; 0x7000
     9bc:\t8b b9       \tout\t0x0b, r24\t; 11
     9be:\t5f 9a       \tsbi\t0x0b, 7\t; 11
     9c0:\t80 91 2a 00 \tlds\tr24, 0x002A\t; 0x80002a
     9c4:\t80 93 e1 00 \tsts\t0x00E1, r24\t; 0x8000e1
     9c8:\t85 b7       \tin\tr24, 0x35\t; 53
     9ca:\t3e 9b       \tsbis\t0x07, 6\t; 7
     9cc:\t29 b1       \tin\tr18, 0x09\t; 9
     9ce:\t58 98       \tcbi\t0x0b, 0\t; 11
"""
PORT_NM = """000009b8 T main
000009be T xu_hw_outputs
000009c0 t .L8
000009ca T xt_release_clk_sample
000009cc T xt_sniff_sample
000009ce t sniff_overflow
00800100 B xu_sniff_table
"""


def test_portcheck_finds_port_c_and_d():
    found = portcheck.port_accesses(PORTS)
    assert [address for address, _, _ in found] == [0x9BC, 0x9BE, 0x9C0, 0x9CA, 0x9CC, 0x9CE]
    symbols = portcheck.code_symbols(PORT_NM)
    assert portcheck.owner(symbols, 0x9C0) == "xu_hw_outputs"
    assert portcheck.owner(symbols, 0x100) == "?"
    full = portcheck.violations(found, symbols, full=True)
    assert [(address, reason.split()[0]) for address, _, reason in full] == [
        (0x9BC, "main"),
        (0x9CE, "sniff_overflow"),
    ]
    assert len(portcheck.violations(found, symbols, full=False)) == len(found)


def test_portcheck_main(tmp_path, capsys):
    nm = tool_script(tmp_path / "nm", PORT_NM)
    objdump = tool_script(tmp_path / "objdump", "     9c8:\t85 b7 \tin\tr24, 0x35\n")
    assert portcheck.main(["x.elf", "--objdump", objdump, "--nm", nm]) == 0
    tool_script(tmp_path / "objdump", "     9cc:\t29 b1 \tin\tr18, 0x09\n")
    assert portcheck.main(["x.elf", "--objdump", objdump, "--nm", nm, "--full"]) == 0
    assert portcheck.main(["x.elf", "--objdump", objdump, "--nm", nm]) == 1
    assert "the minimal image touches no IEC pin" in capsys.readouterr().err
    tool_script(tmp_path / "objdump", ueintx_listing(0x7E))
    assert portcheck.main(["x.elf", "--objdump", objdump, "--nm", nm, "--full"]) == 1
    assert "sets KILLBK" in capsys.readouterr().err


def ueintx_listing(value):
    """A timed burst's bank hand-over as objdump prints it, its value loaded with ldi."""
    return f"""
    4cbc:\tae e7       \tldi\tr26, 0x{value:02X}\t; {value}
    4cbe:\t0c 2e       \tmov\tr0, r12
    4cc0:\t8a 95       \tdec\tr24
    4cc2:\t8a 2e       \tmov\tr8, r26
    4cc4:\tac 30       \tcpi\tr26, 0x0C\t; 12
    4d5c:\t80 92 e8 00 \tsts\t0x00E8, r8\t; 0x8000e8
    4d60:\t80 91 e8 00 \tlds\tr24, 0x00E8\t; 0x8000e8
    4d64:\t8e 77       \tandi\tr24, 0x7E\t; 126
    4d66:\t80 93 e8 00 \tsts\t0x00E8, r24\t; 0x8000e8
    4d6a:\t80 93 e9 00 \tsts\t0x00E9, r24\t; 0x8000e9
"""


UNKNOWN = [(0x14, "UEINTX store of r24, value unknown")]


@pytest.mark.parametrize(
    "listing, kills",
    [
        (ueintx_listing(0x7A), []),
        (ueintx_listing(0x7E), [(0x4D5C, "UEINTX store of 0x7E sets KILLBK")]),
        (
            "    10:\t80 91 2a 00 \tlds\tr24, 0x002A\n    14:\t80 93 e8 00 \tsts\t0x00E8, r24\n",
            UNKNOWN,
        ),
        ("    10:\t83 95       \tinc\tr24\n    14:\t80 93 e8 00 \tsts\t0x00E8, r24\n", UNKNOWN),
        ("    14:\t80 93 e8 00 \tsts\t0x00E8, r24\n", UNKNOWN),
    ],
)
def test_portcheck_ueintx_stores(listing, kills):
    assert portcheck.ueintx_kills(listing) == kills


IECWAIT = (DATA / "timed_iecwait.dis").read_text()
IECWAIT_NM = (DATA / "timed_iecwait.nm").read_text()


def check_iecwait(disassembly=IECWAIT, **consts):
    return check_timed(disassembly, IECWAIT_NM, **consts)


def test_cyclecheck_iecwait_passes():
    lines, failures = check_iecwait()
    assert not failures
    assert "iecwait | sample period | <= 16 | [16] | ok" in lines
    assert "iecwait | sample -> act write | = 17 | [17] | ok" in lines
    assert "iecwait | 8th bit -> frame ack | <= 320 | 17 | ok" in lines


def test_cyclecheck_iecwait_catches_changes():
    def changed(old, new):
        assert IECWAIT.count(old) == 1
        return IECWAIT.replace(old, new)

    slow = changed("3774:\t26 7a       \tandi\tr18, 0xA6", "3774:\t26 7a       \tlpm")
    assert failing(check_iecwait(slow)) >= {"sample period", "sample -> act write"}
    assert failing(check_iecwait(xc_iecwait_act_clocks=16)) == {"sample -> act write"}
    assert failing(check_iecwait(xc_iecwait_stamp_offset=9)) == {"sample -> timestamp read"}
    assert "limit under half a wrap" in failing(check_iecwait(xc_iecwait_limit_max=0x9000))


IECSEND = (DATA / "timed_iecsend.dis").read_text()
IECSEND_NM = (DATA / "timed_iecsend.nm").read_text()


def check_iecsend(disassembly=IECSEND, **consts):
    return check_timed(disassembly, IECSEND_NM, **consts)


def test_cyclecheck_iecsend_bounds_every_bit_hold():
    lines, failures = check_iecsend()
    assert not failures
    assert "iecsend | sample -> act write | = 17 | [17] | ok" in lines
    assert "iecsend | CLK asserted -> DATA write, DATA released | = 1280 | [1280] | ok" in lines
    assert "iecsend | DATA write -> CLK released | = 32 | [32] | ok" in lines
    assert "iecsend | CLK held, every bit as traced | = 1312 | [1312] | ok" in lines
    assert "iecsend | CLK held per bit | 1280 to 1440 | [1312] | ok" in lines
    assert "iecsend | DATA released from CLK asserted | >= hold - 32 | [1280] | ok" in lines


def test_cyclecheck_iecsend_catches_changes(monkeypatch):
    def changed(old, new):
        assert IECSEND.count(old) == 1
        return IECSEND.replace(old, new)

    long_setup = changed(
        "48b8:\t2a e0       \tldi\tr18, 0x0A", "48b8:\t2a e0       \tldi\tr18, 0x8A"
    )
    assert failing(check_iecsend(long_setup)) == {
        "DATA write -> CLK released",
        "CLK held, every bit as traced",
        "CLK held per bit",
        "DATA released from CLK asserted",
    }
    bits = changed("ldi\tr25, 0x08", "ldi\tr25, 0x09")
    assert failing(check_iecsend(bits)) == {"bits loaded"}
    assert failing(check_iecsend(xc_iecsend_hold_clocks=1311)) == {
        "CLK asserted -> DATA write, DATA released",
        "CLK held, every bit as traced",
    }
    assert "wait and byte under half a wrap" in failing(check_iecsend(xc_iecsend_limit_max=0x7000))
    monkeypatch.setitem(spec.SPEC["iec"], "talker_data_setup_us", 4)
    assert failing(check_iecsend()) == {
        "CLK asserted -> DATA write, DATA released",
        "DATA write -> CLK released",
    }
    monkeypatch.setitem(spec.SPEC["iec"], "talker_data_setup_us", 2)
    monkeypatch.setitem(spec.SPEC["iec"], "talker_bit_hold_max_us", 70)
    assert failing(check_iecsend()) == {"CLK held per bit"}


IECRECV = (DATA / "timed_iecrecv.dis").read_text()
IECRECV_NM = (DATA / "timed_iecrecv.nm").read_text()


def check_iecrecv(disassembly=IECRECV, **consts):
    return check_timed(disassembly, IECRECV_NM, **consts)


def test_cyclecheck_iecrecv_bounds_every_edge():
    lines, failures = check_iecrecv()
    assert not failures
    assert "iecrecv | sample period | <= 16 | [15] | ok" in lines
    assert "iecrecv | CLK edge -> its sample, traced or not | < 320 | 55 | ok" in lines
    assert "iecrecv | CLK released -> DATA sample | < 320 | 55 | ok" in lines
    assert "iecrecv | sample -> frame ack write | = 12 | [12] | ok" in lines
    assert "iecrecv | 8th bit -> frame ack | <= 320 | 12 | ok" in lines
    assert "iecrecv | edges loaded | [17] | [17] | ok" in lines


def test_cyclecheck_iecrecv_catches_changes(monkeypatch):
    def changed(old, new):
        assert IECRECV.count(old) == 1
        return IECRECV.replace(old, new)

    slow = changed("4bac:\t22 70       \tandi\tr18, 0x02", "4bac:\t22 70       \tlpm")
    assert failing(check_iecrecv(slow)) == {
        "sample period",
        "sample -> timestamp read",
        "sample -> frame ack write",
    }
    edges = changed("ldi\tr21, 0x11", "ldi\tr21, 0x10")
    assert failing(check_iecrecv(edges)) == {"edges loaded"}
    assert failing(check_iecrecv(xc_iecrecv_act_clocks=11)) == {"sample -> frame ack write"}
    assert failing(check_iecrecv(xc_iecrecv_stamp_offset=6)) == {"sample -> timestamp read"}
    assert failing(check_iecrecv(xc_iecrecv_release_offset=3)) == {
        "release write -> start stamp read"
    }
    assert failing(check_iecrecv(xc_iecrecv_limit_max=0xFFE0)) == {"edge to edge under a wrap"}
    monkeypatch.setitem(spec.SPEC["iec"]["public"], "t_v_min", 3)
    assert failing(check_iecrecv()) == {
        "CLK edge -> its sample, traced or not",
        "CLK released -> DATA sample",
    }
    monkeypatch.setitem(spec.SPEC["iec"]["public"], "t_v_min", 20)
    monkeypatch.setitem(spec.SPEC["iec"], "listener_byte_max_us", 30000)
    assert failing(check_iecrecv()) == {"longest path"}


def test_sessiondump_decodes_commands_statuses_and_traces(clock, tmp_path, capsys):
    path = tmp_path / "s.session.jsonl"
    recording = RecordingBackend(FakeBackend(clock, [drive_board(clock)]), path, clock.monotonic)
    with Adapter.open(backend=recording, clock=clock) as adapter:
        with adapter.traced():
            adapter.iec.talk(8, 15)
            adapter.iec.read()
            adapter.iec.untalk()
        adapter.iec.listen(8, 15)
        adapter.iec.write(b"I")
        adapter.iec.unlisten()
        with pytest.raises(DeviceNotPresent):
            adapter.iec.talk(12, 15)
    recording.recorder.close()
    assert sessiondump.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "> iec_talk flags=0x80 tag=1 params=080f" in out
    assert "DATA out 0x48 ATN" in out and "DATA in  0x0d EOI" in out
    assert "END 0" in out and " us  bus " in out
    assert "> data 49" in out
    assert "< iec_talk no_device" in out


def test_sessiondump_lists_memory_reads_and_marks_lost_commands(clock, tmp_path, capsys):
    path = tmp_path / "m.session.jsonl"
    board = drive_board(clock)
    drive = board.iec.devices[10]
    drive.lost = {2}
    drive.set_status(0)
    recording = RecordingBackend(FakeBackend(clock, [board]), path, clock.monotonic)
    with Adapter.open(backend=recording, clock=clock) as adapter:
        adapter.dos.models[10] = "1541"
        adapter.dos.read_memory(10, 0xC0FE, 3)
    recording.recorder.close()
    assert sessiondump.main(["--memory", str(path)]) == 0
    rows = [line.strip().split(" ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    assert rows == [
        "dev 10 M-R 0xc0fe+2 reply 3",
        "dev 10 M-R 0xc100+1 reply 13 lost b'00, OK,00,00\\r'",
        "dev 10 M-R 0xc100+1 reply 2",
    ]


def test_sessiondump_lists_streams(tmp_path, capsys):
    sectors = [bytes([k]) * 256 for k in range(19)]
    payload, meta = capture.stream_1571(capture.track_1571(sectors, b"X1", 18), 2, 100, 0x40)
    units = stream.encode(payload, meta, "done")
    header = COMMAND.pack(COMMAND_MAGIC, Op.srq_stream, 1, 7, 0, 0, 0, len(units), 2000)
    other = COMMAND.pack(COMMAND_MAGIC, Op.echo, 0, 8, 0, 0, 0, 0, 2000)
    status = STATUS.pack(STATUS_MAGIC, Op.srq_stream, 0, 7, 0, 0, len(units), 0)
    entries = [{"format": "xumer-session"}, {"t": 1.0, "kind": "bulk_out", "payload": header.hex()}]
    entries += [
        {"t": 1.1, "kind": "bulk_in", "result": units[at : at + 4096].hex()}
        for at in range(0, len(units), 4096)
    ]
    entries += [
        {"t": 1.2, "kind": "bulk_in", "result": status.hex()},
        {"t": 1.3, "kind": "bulk_out", "payload": other.hex()},
        {"t": 1.4, "kind": "bulk_in", "result": status.hex()},
    ]
    path = tmp_path / "s.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    assert sessiondump.main(["--streams", str(path)]) == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith("  1.000000 stream 15744 B done/done")
    assert line.endswith("index 2 headers 37 sectors 19 unparsed []")


XB = (DATA / "timed_xb.dis").read_text()
XB_NM = (DATA / "timed_xb.nm").read_text()


def check_xb(disassembly=XB, **consts):
    return check_timed(disassembly, XB_NM, **consts)


def xb_changed(old, new):
    assert XB.count(old) == 1
    return XB.replace(old, new)


def test_cyclecheck_xb_passes():
    lines, failures = check_xb()
    assert not failures
    assert "xb_read | detect -> sample3 | = 1093 | [1093] | ok" in lines
    assert "xb_write | detect -> change4 | = 804 | [804] | ok" in lines
    assert "xb_write | detect -> release | = 672 | [672] | ok" in lines
    assert "xb_read | SYNC poll period, slice count included | = 6 | [6] | ok" in lines
    assert "xb_read | slice polls loaded | = 53334 | [53334] | ok" in lines


def test_cyclecheck_xb_catches_changes():
    slow_turn = xb_changed("3bae:\t00 00       \tnop", "3bae:\t00 00       \tlpm")
    assert failing(check_xb(slow_turn)) == {"SYNC poll period, slice count included"}
    slow_path = xb_changed("3c26:\t00 00       \tnop", "3c26:\t00 00       \tlpm")
    assert failing(check_xb(slow_path)) == {"byte loop period"}
    longer = xb_changed(
        "3bcc:\tba e0       \tldi\tr27, 0x0A", "3bcc:\tba e0       \tldi\tr27, 0x0B"
    )
    assert {f"detect -> sample{k}" for k in range(4)} <= failing(check_xb(longer))
    short = xb_changed("3b80:\t86 e8       \tldi\tr24, 0x86", "3b80:\t86 e8       \tldi\tr24, 0x85")
    assert failing(check_xb(short)) == {"slice polls loaded", "slice polls x period"}
    grace = xb_changed("3b9c:\t88 e3       \tldi\tr24, 0x38", "3b9c:\t88 e3       \tldi\tr24, 0x37")
    assert failing(check_xb(grace)) == {"grace polls loaded"}
    assert failing(check_xb(xc_fast_slice_polls=60000)) == {"slice polls loaded"}


def test_cyclecheck_counted_wait():
    text = (
        "     100:\t80 e0       \tldi\tr24, 0x00\t; 0\n"
        "     102:\t8a 95       \tdec\tr24\n"
        "     104:\tf1 f7       \tbrne\t.-4      \t; 0x102 <x>\n"
        "     106:\t00 00       \tnop\n"
    )
    code = cyclecheck.parse_disassembly(text)
    assert cyclecheck.successors(code[0x102], code) == [(0x106, 767)]
    other = cyclecheck.parse_disassembly(text.replace("ldi\tr24", "ldi\tr25"))
    assert cyclecheck.counted_wait(other[0x102], other) is None


SRQ = (DATA / "timed_srq.dis").read_text()
SRQ_NM = (DATA / "timed_srq.nm").read_text()


def check_srq(disassembly=SRQ):
    return check_timed(disassembly, SRQ_NM)


def srq_changed(old, new):
    assert SRQ.count(old) == 1
    return SRQ.replace(old, new)


def test_cyclecheck_srq_passes():
    lines, failures = check_srq()
    assert not failures
    assert "srq_read_f16 | detection -> sample7 | = 485 | [485] | ok" in lines
    assert "srq_read_f8 | detection -> first next-fall poll | = 273 | [273] | ok" in lines
    assert "srq_write_f16 | bit period | = 83 | [83] | ok" in lines
    assert "srq_write_f8 | SRQ assertion -> release | = 21 | [21] | ok" in lines


def test_cyclecheck_srq_catches_changes():
    late = srq_changed("3e94:\tbc e0       \tldi\tr27, 0x0C", "3e94:\tbc e0       \tldi\tr27, 0x0D")
    assert failing(check_srq(late)) == {"detection -> first next-fall poll"}
    polls = srq_changed(
        "3e92:\t8a e8       \tldi\tr24, 0x8A", "3e92:\t8a e8       \tldi\tr24, 0x89"
    )
    assert failing(check_srq(polls)) == {"next-fall counter loads polls + 1"}
    slow = srq_changed("3ea4:\t00 00       \tnop", "3ea4:\t00 00       \tlpm")
    assert failing(check_srq(slow)) == {"next-fall poll period"}
    entry = srq_changed("3eae:\t00 00       \tnop", "3eae:\t00 00       \tlpm")
    assert {f"detection -> sample{j}" for j in range(8)} <= failing(check_srq(entry))
    boundary = srq_changed(
        "4028:\tb2 e0       \tldi\tr27, 0x02", "4028:\tb2 e0       \tldi\tr27, 0x03"
    )
    assert failing(check_srq(boundary)) == {"bit period", "byte period"}


STREAM = (DATA / "timed_stream.dis").read_text()
STREAM_NM = (DATA / "timed_stream.nm").read_text()


def stream_changed(old, new):
    assert STREAM.count(old) == 1
    return STREAM.replace(old, new)


def test_cyclecheck_stream_passes():
    lines, failures = check_timed(STREAM, STREAM_NM)
    assert not failures
    assert "srq_stream | detection -> framing check | = 256 | [256] | ok" in lines
    assert "srq_stream | detection -> first fall poll | = 306 | [306] | ok" in lines
    assert "srq_stream | fall polls x period | 320000 to +1 % | 320004 | ok" in lines


def test_cyclecheck_stream_catches_changes():
    frame = stream_changed(
        "47b4:\tb2 e0       \tldi\tr27, 0x02", "47b4:\tb2 e0       \tldi\tr27, 0x03"
    )
    assert failing(check_timed(frame, STREAM_NM)) == {
        "detection -> framing check",
        "detection -> first fall poll",
    }
    bank = stream_changed(
        "47e6:\tb8 e0       \tldi\tr27, 0x08", "47e6:\tb8 e0       \tldi\tr27, 0x09"
    )
    assert failing(check_timed(bank, STREAM_NM)) == {"detection -> first fall poll"}
    gap = stream_changed(
        "4826:\t90 ed       \tldi\tr25, 0xD0", "4826:\t90 ed       \tldi\tr25, 0xD3"
    )
    assert failing(check_timed(gap, STREAM_NM)) == {"fall polls x period"}


def test_stack_budget(tmp_path):
    graph = tmp_path / "engine.ci"
    report = r"""node: { title: "main" label: "main\nsrc/main.c:1:1\n12 bytes (static)" }
node: { title: "src/iec.c:wait" label: "wait\nsrc/iec.c:1:1\n74 bytes (static)" }
edge: { sourcename: "unused" targetname: "unlinked" }
edge: { sourcename: "main" targetname: "src/iec.c:wait" }
edge: { sourcename: "src/iec.c:wait" targetname: "sample" }
edge: { sourcename: "main" targetname: "sample" }
"""
    graph.write_text(report)
    addresses = {"__stack": 0x4FF, "_end": 0x8004A7, "sample": 0x100}
    code = cyclecheck.parse_disassembly(
        "  100:\t0f 93  \tpush\tr16\n  102:\t0f 91  \tpop\tr16\n  104:\t08 95  \tret\n"
    )
    budget = {"max_stack": 89, "min_reserve": 0, "path": ["main", "wait", "sample"]}
    budgets = {"max_frame": 74, tmp_path.name: budget}
    result = cyclecheck.check_stack(tmp_path, addresses, code, budgets)
    assert not result.failures and "89/89" in result.rows[0]
    budget["max_stack"] = 88
    assert "total bytes" in cyclecheck.check_stack(tmp_path, addresses, code, budgets).failures[0]
    budget["max_stack"] = 89
    budget["min_reserve"] = 1
    assert "reserve" in cyclecheck.check_stack(tmp_path, addresses, code, budgets).failures[0]
    budget["min_reserve"] = 0
    addresses["_end"] += 1
    assert cyclecheck.check_stack(tmp_path, addresses, code, budgets).failures
    addresses["_end"] -= 1
    budgets["max_frame"] = 73
    budget["path"] = ["main", "sample"]
    frame, path = cyclecheck.check_stack(tmp_path, addresses, code, budgets).failures
    assert "74 (src/iec.c:wait)" in frame
    assert "main -> wait -> sample" in path
    del addresses["sample"]
    with pytest.raises(cyclecheck.CheckError, match="sample"):
        cyclecheck.check_stack(tmp_path, addresses, code, budgets)


def test_memory_report(tmp_path, capsys):
    listing = """00000010 00000002 T main
00000020 A __data_load_start
00000020 A __data_load_end
000004ff W __stack
00800100 A __DATA_REGION_ORIGIN__
00800100 00000004 b state
00800104 B _end
"""
    nm = tool_script(tmp_path / "nm", listing)
    objdump = tool_script(tmp_path / "objdump", "")
    report = tmp_path / "report.txt"
    budgets = tmp_path / "memory.toml"
    budgets.write_text(
        'max_frame = 2\n[full]\nmax_stack = 2\nmin_reserve = 1018\npath = ["main"]\n'
    )
    argv = [
        str(tmp_path / "full.elf"),
        "--spec",
        str(gen_spec.ROOT / "spec/xumer.toml"),
        "--stack",
        str(budgets),
        "--report",
        str(report),
        "--nm",
        nm,
        "--objdump",
        objdump,
    ]
    assert cyclecheck.main(argv) == 1
    assert "missing GCC stack reports" in capsys.readouterr().err
    graph = tmp_path / "full"
    graph.mkdir()
    (graph / "main.ci").write_text(r'node: { title: "main" label: "main\n2 bytes (static)" }')
    assert cyclecheck.main(argv) == 0
    assert "4 bytes state" in report.read_text()
    assert "2 bytes main" not in report.read_text()
    initialized = listing.replace("00000020 A __data_load_end", "00000024 A __data_load_end")
    for kind in ("r", "d"):
        tool_script(tmp_path / "nm", initialized.replace("b state", f"{kind} table"))
        assert cyclecheck.main(argv) == 1
        assert ".data bytes" in capsys.readouterr().err
        assert "4 bytes table" in report.read_text()


@pytest.mark.parametrize("ops", [("push",), ("pop", "push")])
def test_leaf_preserves_return_address(ops):
    listing = "".join(f"  {2*i:x}:\t0f 93  \t{op}\tr16\n" for i, op in enumerate(ops))
    listing += f"  {2*len(ops):x}:\t08 95  \tret\n"
    with pytest.raises(cyclecheck.CheckError, match="unbalanced stack in sample"):
        cyclecheck.leaf_stack("sample", {"sample": 0}, cyclecheck.parse_disassembly(listing))
