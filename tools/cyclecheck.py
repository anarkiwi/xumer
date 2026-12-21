"""Cycle checker (docs/spec/timing.md#cycle-checker).

Reads linked firmware ELFs and spec/xumer.toml, follows every path through
each timed section (xt_<section>_<point> labels) and checks the section's
constraints. Writes the constraint table and exits 1 on any failure.
"""

import argparse
import dataclasses
import graphlib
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
        if len(parts) in (3, 4):
            out.append((int(parts[0], 16), parts[-1]))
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


def counted_wait(instr, code):
    """Clocks of the counted wait `ldi rN, K; dec rN; brne .-4` whose dec is instr, or None.

    K = 0 counts 256 turns.
    """
    load, branch = code.get(instr.address - 2), code.get(instr.address + instr.size)
    if instr.mnemonic != "dec" or load is None or branch is None:
        return None
    if load.mnemonic != "ldi" or branch.mnemonic != "brne" or branch.target != instr.address:
        return None
    if load.operands.split(",")[0].strip() != instr.operands:
        return None
    turns = load.immediate() or 256
    return 3 * turns - 1


def successors(instr, code):
    """(next address, clocks) for each way execution can leave instr."""
    after = instr.address + instr.size
    waited = counted_wait(instr, code)
    if waited is not None:
        return [(after + code[after].size, waited)]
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


def check_wait(section, code, points, consts, spec, report):
    """A wait loop's sample period, its stamp and act offsets; (wait paths, act paths) clocks."""
    trace = spec["trace"]
    sample, stamp, act, loop = points["sample"], points["stamp"], points["act"], points["loop"]
    back = paths(code, sample, {loop, act})
    idle = [c for end, c, trail in back if end == loop and stamp not in trail]
    change = [c for end, c, trail in back if end == loop and stamp in trail]
    most = trace["active_sample_max_clocks"]
    report.row(section, "sample period", f"<= {most}", sorted(set(idle)), max(idle) <= most)
    after = trace["sniff_after_event_max_clocks"]
    report.row(
        section, "change -> next sample", f"<= {after}", sorted(set(change)), max(change) <= after
    )
    report.exact(
        section,
        "sample -> timestamp read",
        consts[f"xc_{section}_stamp_offset"],
        ending(paths(code, sample, {stamp, loop}), stamp),
    )
    acting = ending(paths(code, sample, {act, loop}), act)
    report.exact(section, "sample -> act write", consts[f"xc_{section}_act_clocks"], acting)
    return idle + change, acting


def response_rows(section, acting, responses, spec, report):
    """Each IEC response bound against the sample to act clocks."""
    for name, key in responses:
        limit = spec["iec"][key] * CLOCKS_PER_MS // 1000
        report.row(section, name, f"<= {limit}", max(acting), max(acting) <= limit)


def check_iecwait(section, code, points, consts, spec, report):
    """The IEC wait loop: sample period, stamp and act offsets, the response bounds."""
    waits, acting = check_wait(section, code, points, consts, spec, report)
    response_rows(section, acting, IEC_RESPONSES, spec, report)
    limit_max = consts["xc_iecwait_limit_max"]
    report.row(
        section,
        "limit under half a wrap",
        f"< {HALF_WRAP_CLOCKS}",
        limit_max,
        limit_max < HALF_WRAP_CLOCKS,
    )
    longest = limit_max + max(waits)
    bound = spec["usb"]["timing"]["control_service_max_ms"] * CLOCKS_PER_MS
    report.row(section, "longest path", f"<= {bound}", longest, longest <= bound)


IECSEND_BITS = 8


def check_iecsend(section, code, points, consts, spec, report):
    """The byte send: its wait loop, then per bit the hold, the DATA-released window and set-up.

    Each bit's hold runs from a CLK assertion (the act for the first bit)
    through the DATA write to the CLK release.
    """
    waits, acting = check_wait(section, code, points, consts, spec, report)
    response_rows(section, acting, IEC_RESPONSES[::2], spec, report)
    iec, per_us = spec["iec"], CLOCKS_PER_MS // 1000
    data, assert_ = points["data"], points["assert"]
    after = paths(code, assert_, {data, points["exit"]})
    free = ending(paths(code, points["act"], {data}), data) + ending(after, data)
    hold, setup = consts["xc_iecsend_hold_clocks"], iec["talker_data_setup_us"] * per_us
    report.exact(section, "CLK asserted -> DATA write, DATA released", hold - setup, free)
    sets = ending(paths(code, data, {points["release"]}), points["release"])
    report.exact(section, "DATA write -> CLK released", setup, sets)
    valid = ending(paths(code, points["release"], {assert_}), assert_)
    report.exact(
        section, "CLK released -> CLK asserted", iec["talker_data_valid_us"] * per_us, valid
    )
    held = [f + c for f in free for c in sets]
    report.exact(section, "CLK held, every bit as traced", hold, held)
    low, high = iec["talker_bit_setup_us"] * per_us, iec["talker_bit_hold_max_us"] * per_us
    report.row(
        section,
        "CLK held per bit",
        f"{low} to {high}",
        sorted(set(held)),
        low <= min(held) and max(held) <= high,
    )
    report.row(
        section,
        "DATA released from CLK asserted",
        f">= hold - {setup}",
        sorted(set(free)),
        min(free) >= max(held) - setup,
    )
    bits = loads_before(code, assert_, "r25")
    report.row(section, "bits loaded", IECSEND_BITS, bits, bits == [IECSEND_BITS])
    byte = IECSEND_BITS * (max(held) + max(valid))
    span = consts["xc_iecsend_limit_max"] + max(waits) + max(acting) + byte
    span += max(ending(after, points["exit"]))
    report.row(
        section,
        "wait and byte under half a wrap",
        f"< {HALF_WRAP_CLOCKS}",
        span,
        span < HALF_WRAP_CLOCKS,
    )
    longest = max(c for _, c, _ in paths(code, points["enter"], {points["start"]})) + span
    report.row(
        section, "longest path", f"<= {limit_clocks(spec)}", longest, longest <= limit_clocks(spec)
    )


IECRECV_EDGES = 17
WRAP_CLOCKS = 65536


def check_iecrecv(section, code, points, consts, spec, report):
    """The byte receive: every CLK edge's sample, the frame ack and the byte's bounds.

    An edge is seen by the next sample, which reads DATA too: the longest
    sample-to-sample path bounds both against the shortest talker data valid
    time. Trace writes come after the section, so the bound holds traced or not.
    """
    iec, per_us = spec["iec"], CLOCKS_PER_MS // 1000
    sample, stamp, ack = points["sample"], points["stamp"], points["ack"]
    report.exact(
        section,
        "release write -> start stamp read",
        consts["xc_iecrecv_release_offset"],
        ending(paths(code, points["release"], {points["start"]}), points["start"]),
    )
    around = paths(code, sample, {sample})
    idle = [c for end, c, trail in around if end == sample and stamp not in trail]
    most = spec["trace"]["active_sample_max_clocks"]
    report.row(section, "sample period", f"<= {most}", sorted(set(idle)), max(idle) <= most)
    gaps = ending(around, sample) + ending(paths(code, points["start"], {sample}), sample)
    valid = spec["iec"]["public"]["t_v_min"] * per_us
    for name in ("CLK edge -> its sample, traced or not", "CLK released -> DATA sample"):
        report.row(section, name, f"< {valid}", max(gaps), max(gaps) < valid)
    report.exact(
        section,
        "sample -> timestamp read",
        consts["xc_iecrecv_stamp_offset"],
        ending(paths(code, sample, {stamp, sample}), stamp),
    )
    acting = ending(paths(code, sample, {ack, sample}), ack)
    report.exact(section, "sample -> frame ack write", consts["xc_iecrecv_act_clocks"], acting)
    frame = iec["listener_frame_ack_max_us"] * per_us
    report.row(section, "8th bit -> frame ack", f"<= {frame}", max(acting), max(acting) <= frame)
    edges = loads_before(code, points["release"], "r21")
    report.row(section, "edges loaded", [IECRECV_EDGES], edges, edges == [IECRECV_EDGES])
    span = consts["xc_iecrecv_limit_max"] + max(gaps)
    report.row(section, "edge to edge under a wrap", f"< {WRAP_CLOCKS}", span, span < WRAP_CLOCKS)
    longest = max(c for _, c, _ in paths(code, points["enter"], {points["release"]}))
    longest += span + iec["listener_byte_max_us"] * per_us + IECRECV_EDGES * max(gaps)
    longest += max(c for end, c, _ in paths(code, stamp, {sample}) if end is None)
    report.row(
        section, "longest path", f"<= {limit_clocks(spec)}", longest, longest <= limit_clocks(spec)
    )


DETECTS = (("detect", "found"), ("detect1", "found1"), ("detect2", "found2"))
SYNC_POINTS = {"enter", "exit", "go", "wait", "retract", *(p for pair in DETECTS for p in pair)}
SLICE_ROUND = 257


def loads_before(code, point, register):
    """Immediates of `ldi register` before point, in address order."""
    return [
        i.immediate()
        for a, i in sorted(code.items())
        if a < point and i.mnemonic == "ldi" and i.operands.split(",")[0] == register
    ]


def check_sync(section, code, points, consts, spec, report):
    """The go and SYNC wait: poll period, detection to found, slice and grace counts.

    Returns the most clocks the wait can take.
    """
    budgets = spec["budgets"]
    poll = budgets["poll_clocks"]
    polls = {points[d] for d, _ in DETECTS}
    stops = polls | {points["wait"], points.get("loop", points["exit"])}
    period = [c for d in polls for end, c, _ in paths(code, d, stops) if end in polls]
    report.exact(section, "SYNC poll period, slice count included", poll, period)
    waiting = paths(code, points["wait"], stops)
    first = [c for end, c, _ in waiting if end in polls]
    report.exact(section, "released seen -> first SYNC poll", poll, first)
    released = sorted(set(ending(waiting, points["wait"])))
    report.row(
        section, "released poll period", f"<= {2 * poll}", released, max(released) <= 2 * poll
    )
    found = [
        c
        for d, f in DETECTS
        for c in ending(paths(code, points[d], stops | {points[f]}), points[f])
    ]
    report.exact(section, "detect -> found", budgets["found_clocks"], found)
    inner, outer = (
        loads_before(code, points["go"], "r24")[-1],
        loads_before(code, points["go"], "r25")[-1],
    )
    polls_loaded = (inner or 256) + 1 + (outer - 1) * SLICE_ROUND
    report.exact(section, "slice polls loaded", consts["xc_fast_slice_polls"], [polls_loaded])
    slice_clocks = spec["budgets"]["slice_ms"] * CLOCKS_PER_MS
    report.row(
        section,
        "slice polls x period",
        f"{slice_clocks} to +1 %",
        polls_loaded * poll,
        slice_clocks <= polls_loaded * poll <= slice_clocks * 1.01,
    )
    f = FAST[section][0]
    grace = -(-budgets["grace_cycles"] * f // poll)
    loaded = loads_before(code, points["retract"], "r24")[-1]
    report.exact(section, "grace polls loaded", grace, [loaded])
    head = max(c for _, c, _ in paths(code, points["enter"], {points["go"]}))
    return head + (polls_loaded + grace) * poll + outer * 2


def check_loop(section, code, points, period, report):
    """The byte loop's period on every path and its bank hand-off; returns its longest exit."""
    loop = points["loop"]
    around = paths(code, loop, {loop})
    report.exact(section, "byte loop period", period, ending(around, loop))
    if "bank" in points:
        banked = sorted({points["bank"] in trail for end, _, trail in around if end == loop})
        report.row(
            section, "bank hand-off on one loop path", [False, True], banked, banked == [0, 1]
        )
    return max(c for end, c, _ in around if end is None)


def check_transfer(section, code, points, consts, spec, report):
    """A burst section: the go and SYNC wait, offsets from detection, the byte loop period."""
    waited = check_sync(section, code, points, consts, spec, report)
    f, table, period_key, offsets = FAST[section][:4]
    derived = spec["derived"][table][f"f{f}"]
    polls = {points[d] for d, _ in DETECTS}
    loop = points["loop"]
    into = [c for d in polls for c in ending(paths(code, d, polls | {loop}), loop)]
    for point, value in offsets(derived).items():
        stop = points[point]
        inside = ending(paths(code, loop, {loop, stop}), stop)
        report.exact(section, f"detect -> {point}", value, [i + c for i in into for c in inside])
    period = derived[period_key]
    out = check_loop(section, code, points, period, report)
    burst = spec["budgets"]["burst_bytes"]
    longest = waited + max(into) + (burst - 1) * period + out
    limit = spec["usb"]["timing"]["control_service_max_ms"] * CLOCKS_PER_MS
    report.row(section, "longest path", f"<= {limit}", longest, longest <= limit)


def xb_read_offsets(derived):
    """xb_read points and their clocks after detection."""
    return {f"sample{k}": v for k, v in enumerate(derived["sample_clocks"])}


def xb_write_offsets(derived):
    """xb_write points and their clocks after detection."""
    change = derived["change_clocks"]
    out = {f"change{k}": change[k] for k in range(1, 5)}
    out["release"] = change[5]
    return out


def limit_clocks(spec):
    """The longest a timed section may take, in clocks."""
    return spec["usb"]["timing"]["control_service_max_ms"] * CLOCKS_PER_MS


def from_any(code, starts, stops, stop):
    """Clocks of every path from any start to stop."""
    return [c for start in starts for c in ending(paths(code, start, stops), stop)]


def check_next_polls(section, code, points, polls, spec, report):
    """The next-fall wait: poll period through both phases and the counted bound."""
    nxt, fall = points["next"], points["fall"]
    stops = {nxt, fall, points["loop"]}
    period = [
        c for start in (nxt, fall) for end, c, _ in paths(code, start, stops) if end in (nxt, fall)
    ]
    report.exact(section, "next-fall poll period", spec["budgets"]["srq_poll_clocks"], period)
    loaded = loads_before(code, nxt, "r24")[-1]
    report.exact(section, "next-fall counter loads polls + 1", polls + 1, [loaded])


def check_srq_read(section, code, points, consts, spec, report):
    """An SRQ read burst: samples and next-fall polls from each byte's detection."""
    waited = check_sync(section, code, points, consts, spec, report)
    derived = spec["derived"]["srq"][f"f{FAST[section][0]}"]
    polls = {points[d] for d, _ in DETECTS}
    loop, nxt, fall = points["loop"], points["next"], points["fall"]
    into = from_any(code, polls | {fall}, polls | {fall, nxt, loop}, loop)
    for j, value in enumerate(derived["sample_clocks"]):
        stop = points[f"sample{j}"]
        inside = ending(paths(code, loop, {loop, stop}), stop)
        report.exact(
            section, f"detection -> sample{j}", value, [i + c for i in into for c in inside]
        )
    to_next = paths(code, loop, {loop, nxt, fall})
    first = [i + c for i in into for c in ending(to_next, nxt)]
    report.exact(section, "detection -> first next-fall poll", derived["next_start_clocks"], first)
    check_next_polls(section, code, points, derived["next_polls"], spec, report)
    banked = sorted({points["bank"] in trail for end, _, trail in to_next if end == nxt})
    report.row(section, "bank hand-off on one byte path", [False, True], banked, banked == [0, 1])
    byte = max(ending(to_next, nxt)) + derived["next_polls"] * spec["budgets"]["srq_poll_clocks"]
    out = max(c for end, c, _ in paths(code, loop, {loop, nxt}) if end is None)
    burst = spec["budgets"]["burst_bytes"]
    longest = waited + max(into) + (burst - 1) * (byte + max(into)) + out
    report.row(
        section, "longest path", f"<= {limit_clocks(spec)}", longest, longest <= limit_clocks(spec)
    )


def check_srq_write(section, code, points, consts, spec, report):
    """An SRQ write burst: SRQ low time, bit and byte periods, DATA release."""
    waited = check_sync(section, code, points, consts, spec, report)
    derived = spec["derived"]["srq"][f"f{FAST[section][0]}"]
    report.exact(
        section,
        "first SRQ assertion is found",
        derived["first_clocks"],
        [spec["budgets"]["found_clocks"]],
    )
    loop = points["loop"]
    asserts = {points[f] for _, f in DETECTS} | {points["assert"]}
    into = from_any(code, asserts, {loop}, loop)
    rows = (
        ("SRQ assertion -> release", "release", derived["low_clocks"]),
        ("bit period", "assert", derived["bit_clocks"]),
        ("last SRQ assertion -> DATA release", "end", derived["bit_clocks"]),
    )
    for name, point, value in rows:
        inside = ending(paths(code, loop, {loop, points[point]}), points[point])
        report.exact(section, name, value, [i + c for i in into for c in inside])
    bits = [
        i + c
        for i in into
        for c in ending(paths(code, loop, {loop, points["assert"]}), points["assert"])
    ]
    report.exact(section, "byte period", derived["byte_period_clocks"], [8 * b for b in bits])
    burst = spec["budgets"]["burst_bytes"]
    longest = waited + max(into) + 8 * burst * max(bits)
    report.row(
        section, "longest path", f"<= {limit_clocks(spec)}", longest, longest <= limit_clocks(spec)
    )


def detection_to(code, points, into, point, stops=()):
    """Clocks from each byte's detection to point, on every path."""
    loop = points["loop"]
    inside = ending(paths(code, loop, {loop, points[point], *stops}), points[point])
    return [i + c for i in into for c in inside]


def check_stream(section, code, points, consts, spec, report):
    """The capture stream: samples, framing check and next-fall polls from each detection."""
    check_sync(section, code, points, consts, spec, report)
    derived, budgets = spec["derived"]["srq"]["f8"], spec["budgets"]
    loop, fall = points["loop"], points["fall"]
    into = from_any(code, {points[d] for d, _ in DETECTS} | {fall}, set(points.values()), loop)
    for j, value in enumerate(derived["sample_clocks"]):
        report.exact(
            section,
            f"detection -> sample{j}",
            value,
            detection_to(code, points, into, f"sample{j}"),
        )
    frame = detection_to(code, points, into, "frame")
    report.exact(
        section, "detection -> framing check", derived["stream_frame_check_clocks"][0], frame
    )
    first = detection_to(code, points, into, "fall")
    report.exact(
        section, "detection -> first fall poll", derived["stream_first_fall_poll_max_clocks"], first
    )
    to_fall = paths(code, loop, {loop, fall})
    kinds = sorted(
        {(points["bank"] in t, points["unit"] in t) for end, _, t in to_fall if end == fall}
    )
    want = [(False, False), (False, True), (True, False)]
    report.row(section, "plain, bank and unit paths to the fall poll", want, kinds, kinds == want)
    period = [c for end, c, _ in paths(code, fall, {fall, loop}) if end == fall]
    report.exact(section, "fall poll period", budgets["stream_fall_poll_clocks"], period)
    loaded = loads_before(code, fall, "r24")[-1] | loads_before(code, fall, "r25")[-1] << 8
    gap = budgets["stream_gap_us"] * CLOCKS_PER_MS // 1000
    spent = loaded * budgets["stream_fall_poll_clocks"]
    report.row(section, "fall polls x period", f"{gap} to +1 %", spent, gap <= spent <= gap * 1.01)


# section: (adapter clocks per drive cycle, derived table, loop period, offsets)
FAST = {
    "xb_read": (16, "xb", "send_period_clocks", xb_read_offsets),
    "xb_write": (16, "xb", "recv_period_clocks", xb_write_offsets),
    "srq_read_f16": (16,),
    "srq_read_f8": (8,),
    "srq_write_f16": (16,),
    "srq_write_f8": (8,),
    "srq_stream": (8,),
}
SRQ_READ_POINTS = SYNC_POINTS | {"loop", "bank", "next", "fall", *(f"sample{j}" for j in range(8))}
SRQ_WRITE_POINTS = SYNC_POINTS | {"loop", "release", "assert", "end"}

RULES = {
    "xb_read": (
        check_transfer,
        SYNC_POINTS | {"loop", "bank", "sample0", "sample1", "sample2", "sample3"},
    ),
    "srq_read_f16": (check_srq_read, SRQ_READ_POINTS),
    "srq_read_f8": (check_srq_read, SRQ_READ_POINTS),
    "srq_write_f16": (check_srq_write, SRQ_WRITE_POINTS),
    "srq_write_f8": (check_srq_write, SRQ_WRITE_POINTS),
    "srq_stream": (
        check_stream,
        SYNC_POINTS | {"loop", "frame", "bank", "unit", "fall", *(f"sample{j}" for j in range(8))},
    ),
    "xb_write": (
        check_transfer,
        SYNC_POINTS | {"loop", "change1", "change2", "change3", "change4", "release"},
    ),
    "sniff": (check_sniff, {"enter", "exit", "sync", "loop", "sample", "stamp", "bank"}),
    "release": (check_release, {"enter", "exit", "release", "loop", "sample"}),
    "iecwait": (check_iecwait, {"enter", "exit", "start", "loop", "sample", "stamp", "act"}),
    "iecrecv": (
        check_iecrecv,
        {"enter", "exit", "release", "start", "next", "loop", "sample", "stamp", "ack"},
    ),
    "iecsend": (
        check_iecsend,
        {"enter", "exit", "start", "loop", "sample", "stamp", "act", "data", "release", "assert"},
    ),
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


def leaf_stack(name, addresses, code):
    """Count pushes in a linked assembly leaf, including the AVR return address."""
    if name not in addresses:
        raise CheckError(f"missing stack information for {name}")
    todo = [(addresses[name], 2)]
    seen = {}
    while todo:
        pc, depth = todo.pop()
        if pc in seen:
            if seen[pc] != depth:
                raise CheckError(f"unbalanced stack in {name}")
            continue
        seen[pc] = depth
        ins = code[pc]
        if (
            ins.mnemonic in CALLS
            or ins.mnemonic in ("ijmp", "reti")
            or (ins.mnemonic == "out" and ins.operands.startswith(("0x3d,", "0x3e,")))
        ):
            raise CheckError(f"unknown stack use in {name}")
        depth += (ins.mnemonic == "push") - (ins.mnemonic == "pop")
        if depth < 2 or (ins.mnemonic == "ret" and depth != 2):
            raise CheckError(f"unbalanced stack in {name} at 0x{pc:x}")
        todo.extend((dest, depth) for dest, _ in successors(ins, code))
    return max(seen.values())


def reachable(calls):
    """Call graph reachable from main, excluding unlinked library functions."""
    graph = {}
    pending = ["main"]
    while pending:
        name = pending.pop()
        if name not in graph:
            graph[name] = calls.get(name, ())
            pending.extend(graph[name])
    return graph


def stack_path(directory, addresses, code):
    """Longest chain of GCC static frames from main, including assembly leaves."""
    frames, calls = {}, {}
    for path in directory.rglob("*.ci"):
        text = path.read_text(encoding="utf-8")
        for name, size in re.findall(
            r'node: \{ title: "([^"]+)" .*?\\n(\d+) bytes \(static\)', text
        ):
            frames[name] = int(size)
        for caller, callee in re.findall(r'sourcename: "([^"]+)" targetname: "([^"]+)"', text):
            calls.setdefault(caller, set()).add(callee)
    if "main" not in frames:
        raise CheckError(f"missing GCC stack reports under {directory}")
    deepest = {}
    graph = reachable(calls)
    for name in graphlib.TopologicalSorter(graph).static_order():
        if name in frames:
            children = (deepest[child] for child in calls.get(name, ()))
            size, path = max(children, default=(0, ()))
            deepest[name] = size + frames[name], (name.rsplit(":", 1)[-1], *path)
        else:
            frames[name] = leaf_stack(name, addresses, code)
            deepest[name] = frames[name], (name,)
    return *deepest["main"], max((frames[name], name) for name in graph)


def check_stack(directory, addresses, code, budgets):
    """Check reachable frames, call path and remaining SRAM after .noinit."""
    budget = budgets[directory.name]
    free = addresses["__stack"] + 1 - (addresses["_end"] & 0xFFFF)
    size, path, (frame, owner) = stack_path(directory, addresses, code)
    reserve = free - size
    report = Report()
    report.rows.append(f"stack {size}/{free} bytes: {' -> '.join(path)}")
    cap = budget["max_stack"]
    report.row("stack", "total bytes", f"<= {cap}", size, size <= cap)
    limit = budgets["max_frame"]
    report.row("stack", "largest frame", f"<= {limit}", f"{frame} ({owner})", frame <= limit)
    minimum = budget["min_reserve"]
    report.row("stack", "reserve", f">= {minimum}", reserve, reserve >= minimum)
    expected = budget["path"]
    if list(path) != expected:
        report.row("stack", "deepest path", " -> ".join(expected), " -> ".join(path), False)
    return report


def check_sram(listing, addresses):
    """Account for named SRAM objects and all initialized bytes, including padding."""
    report = Report()
    origin = addresses["__DATA_REGION_ORIGIN__"]
    end = addresses["_end"]
    report.rows.append(f"static SRAM: {end - origin} bytes")
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) == 4 and origin <= int(parts[0], 16) < end:
            address, size, kind, name = parts
            report.rows.append(f"  {address} {kind} {int(size, 16):4} bytes {name}")
    initialized = addresses["__data_load_end"] - addresses["__data_load_start"]
    report.row("SRAM", ".data bytes", 0, initialized, initialized == 0)
    return report


def load_elf(elf, nm, objdump):
    """Timed sections, addresses, constants, code and sized symbols of one ELF."""
    listing = subprocess.run(
        [nm, "-nS", str(elf)], capture_output=True, text=True, check=True
    ).stdout
    found = symbols(listing)
    addresses = {name: address for address, name in found}
    consts = {name: address for address, name in found if CONSTANT.match(name)}
    if "xu_sniff_table" in addresses:
        consts["xu_sniff_table"] = addresses["xu_sniff_table"] & 0xFFFF
    disassembly = subprocess.run(
        [objdump, "-d", "-z", str(elf)], capture_output=True, text=True, check=True
    ).stdout
    return timed_sections(addresses), addresses, consts, parse_disassembly(disassembly), listing


def check_memory(directory, addresses, code, listing, budgets):
    """Collect memory diagnostics for the build log and cycle report."""
    report = Report()
    try:
        report = check_sram(listing, addresses)
        stack = check_stack(directory, addresses, code, budgets)
        report.rows.extend(stack.rows)
        report.failures.extend(stack.failures)
    except (CheckError, graphlib.CycleError, KeyError) as error:
        report.row("memory", "analysis", "checkable", repr(error), False)
    return report


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf", type=pathlib.Path, nargs="+")
    parser.add_argument("--spec", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument(
        "--stack",
        type=pathlib.Path,
        nargs="?",
        const=pathlib.Path(__file__).resolve().parents[1] / "firmware/memory.toml",
    )
    parser.add_argument("--nm", default="avr-nm")
    parser.add_argument("--objdump", default="avr-objdump")
    args = parser.parse_args(argv)
    spec = tomllib.loads(args.spec.read_text(encoding="utf-8"))
    budgets = tomllib.loads(args.stack.read_text(encoding="utf-8")) if args.stack else {}
    lines, failures, count = [], [], 0
    for elf in args.elf:
        sections, addresses, consts, code, listing = load_elf(elf, args.nm, args.objdump)
        rows, bad = check(sections, addresses, consts, code, spec)
        if args.stack:
            memory = check_memory(elf.with_suffix(""), addresses, code, listing, budgets)
            rows.extend(memory.rows)
            bad.extend(memory.failures)
            print(f"{elf.name}: " + "\n".join(memory.rows))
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
