"""The generator, build-info and cycle checker tools."""

import shutil
import subprocess

import pytest

from tools import buildinfo, cyclecheck, gen_spec, portcheck
from xumer import spec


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
    macros = dict(gen_spec.c_macros({"a": {"neg": -3, "flag": True, "f": 1.5, "l": [1]}}))
    assert macros == {"XU_A_NEG": "(-3)"}


def test_buildinfo(tmp_path, capsys):
    out = tmp_path / "b.h"
    commit = "0123456789abcdef0123456789abcdef01234567"
    argv = ["--out", str(out), "--version", "1.2.3", "--commit", commit.upper(), "--dirty", "1"]
    assert buildinfo.main(argv) == 0
    text = out.read_text()
    assert "#define XU_FW_MAJOR 1\n" in text and "#define XU_FW_PATCH 3\n" in text
    assert "#define XU_BUILD_ID_BYTES 0x01, 0x23," in text
    assert "#define XU_BUILD_DIRTY 1\n" in text
    assert buildinfo.main(["--out", str(out), "--version", "1.2", "--commit", commit]) == 2
    assert buildinfo.main(["--out", str(out), "--version", "1.2.3", "--commit", "xyz"]) == 2
    assert buildinfo.main(["--out", str(out), "--version", "100.0.0", "--commit", commit]) == 2
    assert "out of range" in capsys.readouterr().err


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
    assert buildinfo.main(["--out", str(out), "--version", "0.1.0", "--root", str(tmp_path)]) == 0
    assert "#define XU_BUILD_DIRTY 1" in out.read_text()


NM = """00800100 B serial_descriptor
00000110 T xt_xb_read_f16_enter
00000120 T xt_xb_read_f16_sample0
00000140 T xt_xb_read_f16_exit
00000200 T xt_sniff_enter
         U undefined_symbol
"""


def test_cyclecheck_finds_sections():
    names = [name for _, name in cyclecheck.symbols(NM)]
    sections = cyclecheck.timed_sections(names)
    assert sections == {"xb_read_f16": {"enter", "sample0", "exit"}, "sniff": {"enter"}}
    lines, failures = cyclecheck.check(sections)
    assert "sniff: missing exit label" in failures
    assert len(lines) == 3
    assert cyclecheck.check({}) == (["section | constraint | required | measured | result"], [])


def test_cyclecheck_main(tmp_path):
    nm = tmp_path / "nm"
    nm.write_text("#!/bin/sh\necho '00000100 T main'\n")
    nm.chmod(0o755)
    report = tmp_path / "r.txt"
    assert cyclecheck.main(["x.elf", "--report", str(report), "--nm", str(nm)]) == 0
    assert "0 timed section(s), 0 failure(s)" in report.read_text()
    nm.write_text("#!/bin/sh\necho '00000100 T xt_a_enter'\necho '00000102 T xt_a_exit'\n")
    assert cyclecheck.main(["x.elf", "--report", str(report), "--nm", str(nm)]) == 1


DISASSEMBLY = """
     9b8:\t0c 94 00 38 \tjmp\t0x7000\t; 0x7000
     9bc:\t8b b9       \tout\t0x0b, r24\t; 11
     9be:\t5f 9a       \tsbi\t0x0b, 7\t; 11
     9c0:\t80 91 2a 00 \tlds\tr24, 0x002A\t; 0x80002a
     9c4:\t80 93 e1 00 \tsts\t0x00E1, r24\t; 0x8000e1
     9c8:\t85 b7       \tin\tr24, 0x35\t; 53
     9ca:\t3e 9b       \tsbis\t0x07, 6\t; 7
"""


def test_portcheck_finds_port_c_and_d():
    found = portcheck.port_accesses(DISASSEMBLY)
    assert [address for address, _ in found] == [0x9BC, 0x9BE, 0x9C0, 0x9CA]


def test_portcheck_main(tmp_path):
    tool = tmp_path / "objdump"
    tool.write_text("#!/bin/sh\nprintf '     9c8:\\t85 b7 \\tin\\tr24, 0x35\\n'\n")
    tool.chmod(0o755)
    assert portcheck.main(["x.elf", "--objdump", str(tool)]) == 0
    tool.write_text("#!/bin/sh\nprintf '     9c8:\\t85 b7 \\tin\\tr24, 0x09\\n'\n")
    assert portcheck.main(["x.elf", "--objdump", str(tool)]) == 1
