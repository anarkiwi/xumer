"""Tests for tools/speccheck.py against the real spec and altered copies."""

import shutil

import pytest

from tools import speccheck

SPEC = speccheck.ROOT / "spec" / "xumer.toml"


@pytest.fixture(name="tree")
def fixture_tree(tmp_path):
    """A copy of the spec, its docs and the README that a test may change."""
    shutil.copytree(speccheck.ROOT / "spec", tmp_path / "spec")
    shutil.copytree(speccheck.ROOT / "docs", tmp_path / "docs")
    shutil.copy(speccheck.ROOT / "README.md", tmp_path)
    shutil.copy(speccheck.ROOT / "LICENSE", tmp_path)
    return tmp_path


def edit(path, old, new):
    """Replace the first occurrence of old in a file."""
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_repository_spec_passes():
    assert not speccheck.run(speccheck.ROOT)


def test_main_exit_status(tree, capsys):
    assert speccheck.main(["--root", str(tree)]) == 0
    edit(tree / "spec" / "xumer.toml", "\npoll_clocks = 6", "\npoll_clocks = 7")
    assert speccheck.main(["--root", str(tree)]) == 1
    assert "poll_clocks" in capsys.readouterr().out


def test_bad_toml_is_reported(tree):
    (tree / "spec" / "xumer.toml").write_text("[usb\n", encoding="utf-8")
    failures = speccheck.run(tree)
    assert len(failures) == 1 and "xumer.toml" in failures[0]


def test_unknown_constant_in_docs(tree):
    edit(
        tree / "docs" / "spec" / "timing.md",
        "| poll P | 6 clocks |",
        "| poll P | `poll_period_clocks` |",
    )
    assert any("`poll_period_clocks` is not in the toml" in f for f in speccheck.run(tree))


def test_unknown_section_in_docs(tree):
    edit(tree / "docs" / "spec" / "timing.md", "`[budgets]`", "`[budget]`")
    assert any("`[budget]`" in f for f in speccheck.run(tree))


def test_wrong_value_in_docs_with_unit_conversion(tree):
    edit(
        tree / "docs" / "spec" / "transports.md",
        "within `stream_gap_us` (20 ms) after",
        "within `stream_gap_us` (25 ms) after",
    )
    failures = speccheck.run(tree)
    assert failures == ["transports.md: `stream_gap_us` (25) but the toml has [20000]"]


def test_derived_mismatch_is_reported(tree):
    edit(tree / "spec" / "xumer.toml", "next_polls = 137", "next_polls = 136")
    assert "[derived.srq.f16] next_polls: stored 136, formula gives 137" in speccheck.run(tree)


def test_drive_schedule_change_moves_derived_offsets(tree):
    edit(tree / "spec" / "xumer.toml", "send_cycles = [14, 26,", "send_cycles = [15, 26,")
    failures = speccheck.run(tree)
    assert any("[derived.xb.f16] sample_clocks" in f for f in failures)
    assert any("[derived.xb.f8] sample_clocks" in f for f in failures)


def test_layout_rule_is_reported(tree):
    edit(tree / "spec" / "xumer.toml", "seq_offset = 62", "seq_offset = 61")
    assert "layout: stream seq follows the bitmap" in speccheck.run(tree)


def test_derive_prints_stored_tables(capsys):
    assert speccheck.main(["--derive"]) == 0
    printed = speccheck.tomllib.loads(capsys.readouterr().out)
    assert printed["derived"] == speccheck.load(SPEC)["derived"]


@pytest.mark.parametrize(
    "text, unknown",
    [
        ("`stream.tag_end` and `[stream.end]`", []),
        ("`drive.*` is not `[drive.*]`", []),
        ("`proto_x.inc` and `read_sector`", []),
        ("`echo` and `X`", []),
        ("`no_such_key` ```\n`also_not`\n```", ["no_such_key"]),
        ("`[nowhere]`", ["[nowhere]"]),
    ],
)
def test_unknown_names(text, unknown):
    paths = speccheck.flatten(speccheck.load(SPEC))
    leaves = speccheck.leaf_values(paths)
    assert speccheck.unknown_names(text, paths, leaves) == unknown


@pytest.mark.parametrize(
    "text, bad",
    [
        ("`poll_clocks` (6)", []),
        ("`budgets.rise_clocks` (1 µs)", []),
        ("`budgets.rise_clocks` (2 µs)", [("budgets.rise_clocks", "2", [16])]),
        ("`atn_hold_max_us` (29 624 µs)", []),
        ("`stream.tag_end` (0xFF)", []),
        ("`ppm_design` (200 ppm)", []),
        ("`usb.product` (`xumer ZoomFloppy`)", []),
        ("`enumeration_guard_ms` (20 s)", []),
    ],
)
def test_wrong_values(text, bad):
    paths = speccheck.flatten(speccheck.load(SPEC))
    leaves = speccheck.leaf_values(paths)
    assert speccheck.wrong_values(text, paths, leaves) == bad


def test_xb_offsets_follow_found_and_rise():
    spec = speccheck.load(SPEC)
    spec["budgets"]["found_clocks"] = 3
    spec["budgets"]["rise_clocks"] = 18
    table = speccheck.derive_xb(spec, 16)
    assert table["change_clocks"][0] == 3
    assert table["sample_clocks"][0] == ((14 + 26) * 16 + 18 - 6) // 2


def test_srq_stream_window_only_at_2_mhz():
    spec = speccheck.load(SPEC)
    assert "stream_frame_check_clocks" not in speccheck.derive_srq(spec, 16)
    assert speccheck.derive_srq(spec, 8)["stream_frame_check_clocks"] == [256, 306]


def test_broken_anchor_and_file_are_reported(tree):
    edit(tree / "docs" / "spec" / "notes.md", "(transports.md#design)", "(transports.md#designs)")
    edit(tree / "README.md", "(docs/cleanroom.md)", "(docs/clean.md)")
    failures = speccheck.run(tree)
    assert "notes.md: broken link transports.md#designs" in failures
    assert "README.md: broken link docs/clean.md" in failures


def test_anchor_matches_github():
    assert speccheck.anchor("Stage 1: identify, selftest, lines (full image)") == (
        "stage-1-identify-selftest-lines-full-image"
    )
