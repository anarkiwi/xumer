"""Check spec/xumer.toml against itself and against docs/spec.

Constants named in docs/spec must be TOML keys with the values given there,
[derived.*] must equal its formulas (docs/spec/timing.md), and layout rules
must hold. Exit 1 on any failure; --derive prints the recomputed tables.
"""

import argparse
import math
import pathlib
import re
import sys
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
CLOCK_MHZ = 16
SLACK_DIGITS = 3

# Inline code in docs/spec that names host API, wire or record fields.
NOT_CONSTANTS = frozenset(
    {
        "allow_io",
        "target_mhz",
        "xumer.drivecode.program_from_bytes",
        "authorized_default",
        "bulk_in",
        "bulk_out",
        "ctrl_in",
        "ctrl_out",
        "hash_rom",
        "hold_ms",
        "monitor_s3",
        "in_len",
        "out_len",
        "read_d64",
        "read_file",
        "read_memory",
        "read_sector",
        "reset_bus",
        "settle_ms",
        "srq2_stream",
        "timeout_ms",
        "upload_and_run",
        "write_memory",
        "write_protected",
        "write_verified",
    }
)
FILE_SUFFIXES = (".py", ".s", ".inc", ".c", ".h", ".md", ".toml")
CONSTANT = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_*]+)*")
SECTION = re.compile(r"\[([a-z0-9_.*]+)\]")
VALUE = re.compile(
    r"`([a-z][a-z0-9_.]*)` \((0x[0-9A-Fa-f]+|\d[\d ]*(?:\.\d+)?)\s*(µs|ms|s|ppm)?[,)]"
)
UNIT_OF_KEY = (("_us", "µs"), ("_ms", "ms"), ("_s", "s"), ("_clocks", "clocks"))
SCALE = {
    ("µs", "ms"): 1000.0,
    ("ms", "s"): 1000.0,
    ("µs", "s"): 1e6,
    ("clocks", "µs"): float(CLOCK_MHZ),
}


def load(path):
    """Parse a TOML file."""
    with open(path, "rb") as handle:
        return tomllib.load(handle)


def flatten(table, prefix=()):
    """Every (dotted path, value) pair of a nested table, tables included."""
    out = {}
    for key, value in table.items():
        path = prefix + (key,)
        out[".".join(path)] = value
        if isinstance(value, dict):
            out.update(flatten(value, path))
    return out


def leaf_values(paths):
    """Map each key name to the values it has anywhere in the table."""
    out = {}
    for path, value in paths.items():
        out.setdefault(path.rsplit(".", 1)[-1], []).append(value)
    return out


def inline_code(text):
    """Inline code spans of a markdown text, fenced blocks left out."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.findall(r"`([^`\n]+)`", text)


def unknown_names(text, paths, leaves):
    """Constant-like names in a markdown text that the TOML does not have."""
    out = []
    for token in inline_code(text):
        section = SECTION.fullmatch(token)
        if section:
            if section.group(1).removesuffix(".*") not in paths:
                out.append(token)
            continue
        if not CONSTANT.fullmatch(token) or token.endswith(FILE_SUFFIXES):
            continue
        if "_" not in token and "." not in token:
            continue
        if token.removesuffix(".*") in paths:
            continue
        if token in NOT_CONSTANTS or token in leaves:
            continue
        out.append(token)
    return out


def key_unit(name):
    """The unit a key's name gives it, or None."""
    for suffix, unit in UNIT_OF_KEY:
        if name.endswith(suffix):
            return unit
    return None


def as_number(text):
    """A number as written in the docs: decimal with spaces, or hex."""
    if text.lower().startswith("0x"):
        return int(text, 16)
    return float(text.replace(" ", ""))


def to_key_units(number, text_unit, name):
    """Convert a number written in text_unit to the unit of the key."""
    unit = key_unit(name)
    if text_unit in (None, "ppm") or unit in (None, text_unit):
        return number
    return number * SCALE.get((unit, text_unit), 1.0)


def wrong_values(text, paths, leaves):
    """(name, written, toml values) for each `name` (number) that disagrees."""
    out = []
    for name, written, unit in VALUE.findall(text):
        if name in paths:
            candidates = [paths[name]]
        else:
            candidates = leaves.get(name.rsplit(".", 1)[-1], [])
        numbers = [v for v in candidates if isinstance(v, (int, float))]
        if not numbers:
            continue
        value = to_key_units(as_number(written), unit or None, name)
        if not any(math.isclose(value, n, rel_tol=1e-9) for n in numbers):
            out.append((name, written.strip(), numbers))
    return out


def us(clocks):
    """Adapter clocks in µs."""
    return clocks / CLOCK_MHZ


def rounded(values):
    """Slack values as the TOML stores them."""
    return [round(v, SLACK_DIGITS) for v in values]


def bus_budgets(spec):
    """(rise, poll, sync) in clocks."""
    bud = spec["budgets"]
    return bud["rise_clocks"], bud["poll_clocks"], bud["sync_clocks"]


def xb_offsets(spec, f):
    """XB sample and change offsets in clocks from detection, byte 0."""
    rise, poll, sync = bus_budgets(spec)
    drv = spec["drive"]["xb"]
    w, q = drv["send_cycles"], drv["recv_cycles"][1:]
    nxt = q[0] + drv["recv_period_cycles"]
    sample = [((a + b) * f + rise - poll) // 2 for a, b in zip(w, w[1:])]
    change = [spec["budgets"]["found_clocks"]]
    change += [((a + b) * f - poll - rise) // 2 - sync for a, b in zip(q, q[1:])]
    change += [((q[-1] + nxt) * f - poll - rise) // 2 - sync, (q[-1] + 4) * f]
    return sample, change


def xb_slack(spec, f):
    """Smallest XB read and write slack in µs, without drift."""
    rise, poll, _ = bus_budgets(spec)
    drv = spec["drive"]["xb"]
    cyc = f / CLOCK_MHZ
    w, q = drv["send_cycles"], drv["recv_cycles"][1:]
    gaps = [b - a for a, b in zip(q, q[1:])] + [q[0] + drv["recv_period_cycles"] - q[-1]]
    read = min((b - a) * cyc - us(rise) - us(poll) for a, b in zip(w, w[1:])) / 2
    write = min(
        [(q[0] - drv["recv_cycles"][0]) * cyc - cyc / 2 - us(rise)]
        + [(d * cyc - cyc - us(poll) - us(rise)) / 2 for d in gaps]
    )
    return read, write


def derive_xb(spec, f):
    """XB burst offsets, periods and slacks at f adapter clocks per cycle."""
    drv, bud = spec["drive"]["xb"], spec["budgets"]
    sample, change = xb_offsets(spec, f)
    read, write = xb_slack(spec, f)
    periods = (drv["send_period_cycles"] * f, drv["recv_period_cycles"] * f)
    last = bud["burst_bytes"] - 1
    ppm = bud["ppm_design"] * 1e-6
    drift = (
        us(sample[-1] + last * periods[0]) * ppm,
        us(change[-1] + last * periods[1]) * ppm,
    )
    return {
        "sample_clocks": sample,
        "change_clocks": change,
        "send_period_clocks": periods[0],
        "recv_period_clocks": periods[1],
        "min_slack_us": rounded([read, write]),
        "min_slack_200ppm_us": rounded([read - drift[0], write - drift[1]]),
    }


def srq_write(spec, f, sigma):
    """SRQ write bit period, SRQ low time and slacks at f."""
    rise = spec["budgets"]["rise_clocks"]
    flag = spec["drive"]["srq"]["cia_flag_max_cycles"]
    bit = max(2 * (rise + sigma) + f, math.ceil(((flag + 1) * f + rise + sigma) / 8))
    low = (bit - f) // 2
    slack = [us(low - rise), us(bit - low - rise - f), us(8 * bit - (flag + 1) * f - rise)]
    return bit, low, rounded(slack)


def derive_srq(spec, f):
    """SRQ read and write offsets at f; the stream's framing window at f = 8."""
    rise, poll, _ = bus_budgets(spec)
    drv = spec["drive"]["srq"]
    bit_cycles = 2 * drv["cnt_phase_cycles"]
    last_rise = drv["first_fall_to_last_rise_cycles"]
    start = ((2 * last_rise + drv["gap_min_cycles"]) * f + rise - poll) // 2
    latest = (last_rise + drv["gap_max_cycles"] + 8 * bit_cycles) * f
    sigma = (8 * bit_cycles - rise - poll) // 2
    bit, low, write_slack = srq_write(spec, f, sigma)
    out = {
        "sample_clocks": [((2 * j + 1) * bit_cycles * f + rise - poll) // 2 for j in range(8)],
        "next_start_clocks": start,
        "next_polls": (latest - start) // spec["budgets"]["srq_poll_clocks"] + 2,
        "sigma_clocks": sigma,
        "bit_clocks": bit,
        "low_clocks": low,
        "byte_period_clocks": 8 * bit,
        "first_clocks": spec["budgets"]["found_clocks"],
        "min_read_slack_us": round(us(bit_cycles * f - rise - poll) / 2, SLACK_DIGITS),
        "write_slack_us": write_slack,
    }
    if f == 8:
        window = [last_rise * f + rise, (drv["sr_period_cycles"] - 1) * f - poll]
        out["stream_frame_check_clocks"] = window
        out["stream_first_fall_poll_max_clocks"] = window[1]
    return out


DERIVERS = {"xb": derive_xb, "srq": derive_srq}


def derived_tables(spec):
    """Recompute every [derived.*] table named in the spec."""
    return {
        name: {fkey: DERIVERS[name](spec, int(fkey.removeprefix("f"))) for fkey in by_f}
        for name, by_f in spec.get("derived", {}).items()
    }


def derived_mismatches(spec):
    """(table, key, stored, computed) for every derived value that differs."""
    out = []
    computed_all = derived_tables(spec)
    for name, by_f in spec.get("derived", {}).items():
        for fkey, stored in by_f.items():
            computed = computed_all[name][fkey]
            for key in sorted(set(stored) | set(computed)):
                if stored.get(key) != computed.get(key):
                    table = f"derived.{name}.{fkey}"
                    out.append((table, key, stored.get(key), computed.get(key)))
    return out


def stream_rules(spec):
    """(rule, holds) for the capture stream's unit layout."""
    usb, stream = spec["usb"], spec["stream"]
    unit = stream["unit_bytes"]
    payload, bitmap = stream["payload_bytes"], stream["bitmap_bytes"]
    return [
        ("stream unit is both banks", unit == usb["banks"] * usb["bank_bytes"]),
        ("stream unit is payload, bitmap, seq, tag", payload + bitmap + 2 == unit),
        ("stream bitmap is one bit per byte", 8 * bitmap >= payload > 8 * bitmap - 8),
        ("stream bitmap follows the payload", stream["bitmap_offset"] == payload),
        ("stream seq follows the bitmap", stream["seq_offset"] == payload + bitmap),
        ("stream tag is the last byte", stream["tag_offset"] == unit - 1),
        ("stream end tag is not a count", stream["tag_end"] > payload),
        ("stream in_len is whole units", stream["in_len_multiple"] == unit),
        ("stream in_len holds two units", stream["in_len_min"] == 2 * unit),
        (
            "stream transfers are whole units",
            spec["host"]["defaults"]["stream_transfer_bytes"] % unit == 0,
        ),
    ]


def budget_rules(spec):
    """(rule, holds) for budgets that follow from other values."""
    usb, bud, drive = spec["usb"], spec["budgets"], spec["drive"]
    timing = usb["timing"]
    header = usb["command_header_bytes"] + usb["params_max_bytes"]
    endpoints = usb["ep0_size"] + 2 * usb["banks"] * usb["bank_bytes"]
    hold = bud["atn_hold_min_us"] + bud["stream_gap_us"] + bud["atn_quiet_us"]
    grace = drive["go_to_sync_max_cycles"] + math.ceil(
        (bud["rise_clocks"] + bud["poll_clocks"]) / 8
    )
    stretch = timing["control_service_max_ms"] + timing["service_pass_max_ms"]
    return [
        ("command is header and params", header == usb["command_max_bytes"]),
        ("command fits one packet", usb["command_max_bytes"] < usb["bank_bytes"]),
        ("endpoint memory fits", endpoints <= usb["dpram_bytes"]),
        ("burst is both banks", bud["burst_bytes"] == usb["banks"] * usb["bank_bytes"]),
        (
            "ATN hold covers 256 bytes at the slowest rate",
            bud["atn_hold_min_us"] == math.ceil(256 * 8 * 4 * 300 / 285),
        ),
        ("ATN hold max is hold, drive gap and quiet", bud["atn_hold_max_us"] == hold),
        ("grace is go to SYNC plus rise and poll", bud["grace_cycles"] == grace),
        (
            "stream gap is the drive's keepalive bound",
            bud["stream_gap_us"] == drive["stream"]["keepalive_bound_us"],
        ),
        (
            "slice counter fits 16 bits",
            bud["slice_ms"] * 1000 * CLOCK_MHZ // bud["poll_clocks"] < 1 << 16,
        ),
        (
            "stream gap counter fits 16 bits",
            bud["stream_gap_us"] * CLOCK_MHZ // bud["stream_fall_poll_clocks"] < 1 << 16,
        ),
        (
            "slice, grace and a service pass fit the service bound",
            bud["slice_ms"] + timing["service_pass_max_ms"] <= timing["control_service_max_ms"],
        ),
        (
            "guard control hold ends before the guard",
            timing["enumeration_guard_control_ms"] < timing["enumeration_guard_ms"],
        ),
        (
            "command timeout range is positive",
            0 < usb["timeout_min_ms"] <= usb["timeout_max_ms"],
        ),
        ("watchdog covers twice the longest stretch", timing["watchdog_ms"] >= 2 * stretch),
    ]


def layout_errors(spec):
    """Names of the layout and budget rules that fail."""
    return [name for name, ok in stream_rules(spec) + budget_rules(spec) if not ok]


def anchor(heading):
    """The GitHub anchor of a markdown heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def broken_links(files):
    """(file, link) for each relative link whose file or heading is missing."""
    anchors = {
        path.resolve(): {anchor(h) for h in re.findall(r"^#+ (.*)$", path.read_text("utf-8"), re.M)}
        for path in files
    }
    out = []
    for path in files:
        for link in re.findall(r"\]\(([^)<>]+)\)", path.read_text("utf-8")):
            if "://" in link:
                continue
            target, _, frag = link.partition("#")
            dest = (path.parent / target).resolve() if target else path.resolve()
            if not dest.exists() or (frag and dest in anchors and frag not in anchors[dest]):
                out.append((path.name, link))
    return out


def run(root, log=sys.stderr):
    """Run every check under root; return a list of failure lines."""
    spec_path = root / "spec" / "xumer.toml"
    try:
        spec = load(spec_path)
    except tomllib.TOMLDecodeError as err:
        return [f"{spec_path}: {err}"]
    paths = flatten(spec)
    leaves = leaf_values(paths)
    failures = []
    docs = sorted((root / "docs" / "spec").glob("*.md"))
    for number, doc in enumerate(docs, 1):
        text = doc.read_text(encoding="utf-8")
        print(f"[{number}/{len(docs)}] {doc.name}", file=log)
        failures += [
            f"{doc.name}: `{name}` is not in the toml"
            for name in unknown_names(text, paths, leaves)
        ]
        failures += [
            f"{doc.name}: `{name}` ({written}) but the toml has {values}"
            for name, written, values in wrong_values(text, paths, leaves)
        ]
    print("derived tables and layout rules", file=log)
    failures += [
        f"[{table}] {key}: stored {stored}, formula gives {computed}"
        for table, key, stored, computed in derived_mismatches(spec)
    ]
    failures += [f"layout: {rule}" for rule in layout_errors(spec)]
    linked = docs + sorted((root / "docs").glob("*.md")) + sorted(root.glob("*.md"))
    failures += [f"{name}: broken link {link}" for name, link in broken_links(linked)]
    return failures


def toml_lines(tables):
    """Derived tables as TOML text."""
    lines = []
    for name, by_f in tables.items():
        for fkey, values in by_f.items():
            lines.append(f"[derived.{name}.{fkey}]")
            lines += [f"{key} = {value!r}" for key, value in values.items()]
            lines.append("")
    return "\n".join(lines)


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=pathlib.Path, default=ROOT)
    parser.add_argument("--derive", action="store_true")
    args = parser.parse_args(argv)
    if args.derive:
        print(toml_lines(derived_tables(load(args.root / "spec" / "xumer.toml"))))
        return 0
    failures = run(args.root)
    for line in failures:
        print(line)
    print(f"{len(failures)} failure(s)", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
