"""Cycle checker (docs/spec/timing.md#cycle-checker).

Reads linked firmware ELFs and spec/xumer.toml, follows every path through
each timed section (xt_<section>_<point> labels) and checks the section's
constraints. Writes the constraint table and exits 1 on any failure.
"""

import argparse
import dataclasses
import pathlib
import re
import subprocess
import sys
import tomllib

LABEL = re.compile(r"^xt_(?P<section>[a-z0-9_]+?)_(?P<point>enter|exit|[a-z]+\d*)$")
CONSTANT = re.compile(r"^xc_[a-z0-9_]+$")
LINE = re.compile(
    r"^\s*(?P<addr>[0-9a-f]+):\t(?P<bytes>(?:[0-9a-f]{2} )+)\s*\t(?P<mnem>[a-z]+)"
    r"(?:\t(?P<ops>[^;]*?))?\s*(?:;\s*(?P<comment>.*))?$"
)
TARGET = re.compile(r"0x([0-9a-f]+)")
BRANCHES = frozenset(
    "breq brne brcs brcc brsh brlo brmi brpl brge brlt brhs brhc brts brtc brvs brvc "
    "brie brid brbs brbc".split()
)
JUMPS = frozenset(["rjmp", "jmp"])
SKIPS = frozenset("cpse sbrc sbrs sbic sbis".split())
CALLS = frozenset("call rcall icall".split())
LEAVES = frozenset("ret reti ijmp".split())
SETS_I = frozenset("sei reti bset".split())
# Clocks of the instruction set summary for a 16-bit program counter.
CLOCKS = {
    **dict.fromkeys(
        "adiw sbiw lds sts ld ldd st std push pop sbi cbi rjmp ijmp "
        "mul muls mulsu fmul fmuls fmulsu".split(),
        2,
    ),
    **dict.fromkeys("lpm elpm jmp rcall icall".split(), 3),
    **dict.fromkeys("call ret reti".split(), 4),
}
# Clock of the instruction at which it reads or writes its I/O operand.
ACCESS = dict.fromkeys("sbi cbi lds sts ld ldd st std".split(), 1)
MAX_PATH_CLOCKS = 4096
PHASE = 4
SAMPLE_PHASE = 1
RELEASE_SPAN_CLOCKS = 65536
CLOCKS_PER_MS = 16000
HEADER = "section | constraint | required | measured | result"


class CheckError(Exception):
    """A section cannot be checked as written."""


@dataclasses.dataclass(frozen=True)
class Instr:
    """One disassembled instruction."""

    address: int
    size: int
    mnemonic: str
    operands: str = ""
    target: int | None = None

    @property
    def cost(self):
        """Clocks when it neither branches nor skips."""
        return CLOCKS.get(self.mnemonic, 1)

    @property
    def access(self):
        """Clock within the instruction of its operand access."""
        return ACCESS.get(self.mnemonic, 0)

    def immediate(self):
        """The last operand as an integer."""
        return int(self.operands.rsplit(",", maxsplit=1)[-1].strip(), 0)


def symbols(nm_output):
    """(address, name) of every symbol line in nm output."""
    out = []
    for line in nm_output.splitlines():
        parts = line.split()
        if len(parts) == 3:
            out.append((int(parts[0], 16), parts[2]))
    return out


def timed_sections(names):
    """{section: set of points} from xt_ labels."""
    sections = {}
    for name in names:
        match = LABEL.match(name)
        if match:
            sections.setdefault(match["section"], set()).add(match["point"])
    return sections


def parse_disassembly(text):
    """{address: Instr} from `objdump -d -z` output."""
    out = {}
    for line in text.splitlines():
        match = LINE.match(line)
        if not match:
            continue
        mnemonic = match["mnem"]
        target = None
        if mnemonic in BRANCHES | JUMPS | CALLS and match["comment"]:
            found = TARGET.search(match["comment"])
            target = int(found[1], 16) if found else None
        address = int(match["addr"], 16)
        out[address] = Instr(
            address, len(match["bytes"].split()), mnemonic, (match["ops"] or "").strip(), target
        )
    return out


def successors(instr, code):
    """(next address, clocks) for each way execution can leave instr."""
    after = instr.address + instr.size
    if instr.mnemonic in BRANCHES:
        return [(after, 1), (instr.target, 2)]
    if instr.mnemonic in SKIPS:
        skipped = code.get(after)
        if skipped is None:
            raise CheckError(f"0x{instr.address:x}: skip past the section")
        return [(after, 1), (after + skipped.size, 1 + skipped.size // 2)]
    if instr.mnemonic in JUMPS:
        return [(instr.target, instr.cost)]
    if instr.mnemonic in LEAVES | CALLS:
        return []
    return [(after, instr.cost)]


def paths(code, start, stops):
    """(stop, clocks, trail) for every path from start to the first stop it reaches.

    Clocks run from start's access clock to the stop's access clock; a path
    that leaves the section (return) has stop None and its clocks to the return.
    """
    first = code[start]
    found = []
    todo = [(start, 0, (start,))]
    while todo:
        address, clocks, trail = todo.pop()
        instr = code.get(address)
        if instr is None:
            raise CheckError(f"0x{trail[-2]:x}: leaves the section")
        if len(trail) > 1 and address in stops:
            found.append((address, clocks - first.access + instr.access, trail))
            continue
        nexts = successors(instr, code)
        if not nexts:
            found.append((None, clocks, trail))
        for target, cost in nexts:
            if target in trail and target not in stops or clocks + cost > MAX_PATH_CLOCKS:
                raise CheckError(f"0x{address:x}: backward branch not at a checked loop")
            todo.append((target, clocks + cost, trail + (target,)))
    return found


def ending(found, stop):
    """Clocks of the paths that end at stop."""
    return [clocks for end, clocks, _ in found if end == stop]


@dataclasses.dataclass
class Report:
    """Constraint rows and failures."""

    rows: list = dataclasses.field(default_factory=list)
    failures: list = dataclasses.field(default_factory=list)

    def row(self, section, constraint, required, measured, ok):
        """Add one checked constraint."""
        result = "ok" if ok else "FAIL"
        self.rows.append(f"{section} | {constraint} | {required} | {measured} | {result}")
        if not ok:
            self.failures.append(f"{section}: {constraint}: required {required}, got {measured}")

    def exact(self, section, constraint, required, measured):
        """Every path's value equals required."""
        values = sorted(set(measured))
        self.row(section, constraint, f"= {required}", values, values == [required])


def generic_rules(section, code, points, report):
    """Rules 4 and 5: CLI on entry; nothing sets I; no calls."""
    first = code[points["enter"]]
    report.row(section, "enter executes cli", "cli", first.mnemonic, first.mnemonic == "cli")
    bad = sorted({i.mnemonic for i in code.values() if i.mnemonic in SETS_I | CALLS})
    report.row(section, "no sei, reti or calls", "none", bad or "none", not bad)


def check_sniff(section, code, points, consts, spec, report):
    """Sniff loop table rows, timestamp offset and sample phase."""
    trace = spec["trace"]
    loop, sample, stamp = points["loop"], points["sample"], points["stamp"]
    from_loop = paths(code, loop, {sample, loop})
    gaps = ending(from_loop, sample)
    report.exact(section, "loop -> sample", 2, gaps)
    back = paths(code, sample, {loop})
    idle = [c + gaps[0] for end, c, trail in back if end == loop and stamp not in trail]
    change = [c + gaps[0] for end, c, trail in back if end == loop and stamp in trail]
    overflow = ending(from_loop, loop)
    report.exact(section, "loop period, no change", trace["sniff_sample_max_clocks"], idle)
    after = trace["sniff_after_event_max_clocks"]
    report.exact(section, "change -> next sample", after, change)
    report.exact(section, "overflow -> next sample", after, overflow)
    every = idle + change + overflow
    report.row(
        section,
        "every loop path keeps the phase",
        f"multiple of {PHASE}",
        sorted(set(every)),
        bool(every) and all(c % PHASE == 0 for c in every),
    )
    offset = consts["xc_sniff_stamp_offset"]
    report.exact(
        section,
        "sample -> timestamp read",
        offset,
        ending(paths(code, sample, {stamp, loop}), stamp),
    )
    subtract = [
        i.immediate() for a, i in sorted(code.items()) if a > stamp and i.mnemonic == "sbiw"
    ]
    measured = subtract[0] if subtract else None
    report.row(section, "timestamp offset subtracted", offset, measured, measured == offset)
    check_sniff_phase(section, code, points, consts, report)


def check_sniff_phase(section, code, points, consts, report):
    """The sync prologue's 4 paths, its target phase and the line table's alignment."""
    base = consts["xc_sniff_sync_clocks"]
    want = [base + d for d in range(PHASE)]
    sync = sorted(set(ending(paths(code, points["sync"], {points["loop"]}), points["loop"])))
    report.row(section, "sync -> loop", want, sync, sync == want)
    target = (SAMPLE_PHASE - base) % PHASE
    report.row(
        section,
        "sync target",
        target,
        consts["xc_sniff_sync_target"],
        consts["xc_sniff_sync_target"] == target,
    )
    table = consts.get("xu_sniff_table")
    report.row(
        section,
        "line table 256-byte aligned",
        "address % 256 = 0",
        None if table is None else f"0x{table:x}",
        table is not None and table % 256 == 0,
    )


def check_release(section, code, points, consts, spec, report):
    """release_time: first poll and poll period of poll_clocks, a counted bound."""
    poll = spec["budgets"]["poll_clocks"]
    loop, sample = points["loop"], points["sample"]
    report.exact(
        section,
        "release -> first poll",
        poll,
        ending(paths(code, points["release"], {sample}), sample),
    )
    into = ending(paths(code, loop, {sample}), sample)
    period = [c + into[0] for c in ending(paths(code, sample, {loop}), loop)]
    report.exact(section, "poll period", poll, period)
    polls = consts["xc_release_polls"]
    loads = [
        i.immediate()
        for a, i in sorted(code.items())
        if a < points["release"] and i.mnemonic == "ldi"
    ]
    counted = loads[0] | loads[1] << 8 if len(loads) == 2 else None
    report.row(section, "counter loads polls + 1", polls + 1, counted, counted == polls + 1)
    report.row(
        section,
        "polls x period",
        f">= {RELEASE_SPAN_CLOCKS}",
        polls * poll,
        polls * poll >= RELEASE_SPAN_CLOCKS,
    )
    head = max(c for _, c, _ in paths(code, points["enter"], {points["release"]}))
    tail = max(c for _, c, _ in paths(code, sample, {loop}))
    longest = head + (polls + 1) * poll + tail
    limit = spec["usb"]["timing"]["control_service_max_ms"] * CLOCKS_PER_MS
    report.row(section, "longest path", f"<= {limit}", longest, longest <= limit)


IEC_RESPONSES = (
    ("ready seen -> CLK asserted", "ready_to_clk_max_us"),
    ("8th bit -> frame ack", "listener_frame_ack_max_us"),
    ("EOI ack -> CLK asserted", "eoi_talker_resume_max_us"),
)
HALF_WRAP_CLOCKS = 32768


def check_iecwait(section, code, points, consts, spec, report):
    """The IEC wait loop: sample period, stamp and act offsets, the response bounds."""
    trace, iec = spec["trace"], spec["iec"]
    sample, stamp, act = points["sample"], points["stamp"], points["act"]
    back = paths(code, sample, {points["loop"]})
    idle = [c for end, c, trail in back if end is not None and stamp not in trail]
    change = [c for end, c, trail in back if end is not None and stamp in trail]
    most = trace["active_sample_max_clocks"]
    report.row(section, "sample period", f"<= {most}", sorted(set(idle)), max(idle) <= most)
    after = trace["sniff_after_event_max_clocks"]
    report.row(
        section, "change -> next sample", f"<= {after}", sorted(set(change)), max(change) <= after
    )
    report.exact(
        section,
        "sample -> timestamp read",
        consts["xc_iecwait_stamp_offset"],
        ending(paths(code, sample, {stamp, points["loop"]}), stamp),
    )
    acting = ending(paths(code, sample, {act, points["loop"]}), act)
    report.exact(section, "sample -> act write", consts["xc_iecwait_act_clocks"], acting)
    for name, key in IEC_RESPONSES:
        limit = iec[key] * CLOCKS_PER_MS // 1000
        report.row(section, name, f"<= {limit}", max(acting), max(acting) <= limit)
    limit_max = consts["xc_iecwait_limit_max"]
    report.row(
        section,
        "limit under half a wrap",
        f"< {HALF_WRAP_CLOCKS}",
        limit_max,
        limit_max < HALF_WRAP_CLOCKS,
    )
    longest = limit_max + max(idle + change)
    bound = spec["usb"]["timing"]["control_service_max_ms"] * CLOCKS_PER_MS
    report.row(section, "longest path", f"<= {bound}", longest, longest <= bound)


RULES = {
    "sniff": (check_sniff, {"enter", "exit", "sync", "loop", "sample", "stamp", "bank"}),
    "release": (check_release, {"enter", "exit", "release", "loop", "sample"}),
    "iecwait": (check_iecwait, {"enter", "exit", "start", "loop", "sample", "stamp", "act"}),
}


def rule_for(section):
    """(check function, required points) of a section, or None."""
    return RULES.get(section.split("_")[0] if section.startswith("release_") else section)


def check(sections, addresses=None, consts=None, code=None, spec=None):
    """(report lines, failures) for the timed sections found."""
    report = Report()
    for section, names in sorted(sections.items()):
        rule = rule_for(section)
        if rule is None:
            report.row(section, "checker rules", "a known section", "none", False)
            continue
        func, needed = rule
        if needed - names:
            report.row(
                section, "labels", sorted(needed), f"missing {sorted(needed - names)}", False
            )
            continue
        points = {p: addresses[f"xt_{section}_{p}"] for p in needed}
        body = {a: i for a, i in code.items() if points["enter"] <= a <= points["exit"]}
        try:
            generic_rules(section, body, points, report)
            func(section, body, points, consts, spec, report)
        except (CheckError, KeyError, IndexError, ValueError) as err:
            report.row(section, "paths", "checkable", repr(err), False)
    return [HEADER, *report.rows], report.failures


def load_elf(elf, nm, objdump):
    """(sections, label addresses, constants, code) of one ELF."""
    listing = subprocess.run([nm, str(elf)], capture_output=True, text=True, check=True).stdout
    found = symbols(listing)
    addresses = {name: address for address, name in found}
    consts = {name: address for address, name in found if CONSTANT.match(name)}
    if "xu_sniff_table" in addresses:
        consts["xu_sniff_table"] = addresses["xu_sniff_table"] & 0xFFFF
    disassembly = subprocess.run(
        [objdump, "-d", "-z", str(elf)], capture_output=True, text=True, check=True
    ).stdout
    return timed_sections(addresses), addresses, consts, parse_disassembly(disassembly)


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf", type=pathlib.Path, nargs="+")
    parser.add_argument("--spec", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--nm", default="avr-nm")
    parser.add_argument("--objdump", default="avr-objdump")
    args = parser.parse_args(argv)
    spec = tomllib.loads(args.spec.read_text(encoding="utf-8"))
    lines, failures, count = [], [], 0
    for elf in args.elf:
        sections, addresses, consts, code = load_elf(elf, args.nm, args.objdump)
        rows, bad = check(sections, addresses, consts, code, spec)
        lines += [f"# {elf.name}", *rows]
        failures += [f"{elf.name}: {failure}" for failure in bad]
        count += len(sections)
    lines.append(f"{count} timed section(s), {len(failures)} failure(s)")
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for failure in failures:
        print(failure, file=sys.stderr)
    print(lines[-1])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
