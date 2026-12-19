"""Decode a recorded USB session: commands, statuses and active-trace records."""

import argparse
import json
import sys

from xumer.adapter import COMMAND
from xumer.constants import COMMAND_MAGIC, STATUS_BYTES, STATUS_MAGIC, Op, Status, line_names
from xumer.identity import parse_status
from xumer.trace import (
    DATA_ATN,
    DATA_EOI,
    DATA_FROM_BUS,
    FIELD_MASK,
    KIND_DATA,
    KIND_EDGE,
    KIND_SHIFT,
    KIND_TIME,
    LINE_MASK,
    LINES_SHIFT,
    OUTPUTS_SHIFT,
    TICK_S,
    WRAP_TICKS,
    as_records,
    wraps_before,
)

FLAG_TRACE = 0x80


def name(enum, value):
    """An enum member's name, or the number."""
    try:
        return enum(value).name
    except ValueError:
        return f"0x{value:02x}"


def record_lines(records):
    """One text line per trace record, with time in microseconds since the first."""
    wraps = wraps_before(records)
    out = []
    for i, record in enumerate(records.tolist()):
        kind = record >> KIND_SHIFT
        if kind == KIND_TIME:
            out.append(f"    TIME {record & FIELD_MASK}")
        elif kind == KIND_EDGE:
            ticks = int(wraps[i]) * WRAP_TICKS + (record & 0xFFFF)
            lines = line_names((record >> LINES_SHIFT) & LINE_MASK)
            outputs = line_names((record >> OUTPUTS_SHIFT) & LINE_MASK)
            out.append(f"    {ticks * TICK_S * 1e6:10.2f} us  bus {lines:<14} out {outputs}")
        elif kind == KIND_DATA:
            side = "in " if record & DATA_FROM_BUS else "out"
            marks = ("EOI " if record & DATA_EOI else "") + ("ATN" if record & DATA_ATN else "")
            out.append(f"    DATA {side} 0x{record & 0xFF:02x} {marks}".rstrip())
        else:
            out.append(f"    END {record & 0xFF}")
    return out


def command_text(raw):
    """A command header as text."""
    _, op, flags, tag, plen, _, out_len, in_len, timeout = COMMAND.unpack_from(raw)
    params = raw[COMMAND.size : COMMAND.size + plen].hex()
    return (
        f"{name(Op, op)} flags=0x{flags:02x} tag={tag} params={params or '-'} "
        f"out={out_len} in={in_len} timeout={timeout}ms",
        flags,
    )


def is_status(raw):
    """Whether IN bytes are a status block."""
    return len(raw) == STATUS_BYTES and int.from_bytes(raw[:2], "little") == STATUS_MAGIC


def dump(entries, write):
    """Write the decoded session one line at a time."""
    traced, pending = False, bytearray()
    for entry in entries:
        kind = entry.get("kind")
        if kind == "bulk_out":
            raw = bytes.fromhex(entry["payload"])
            if int.from_bytes(raw[:2], "little") == COMMAND_MAGIC and len(raw) >= COMMAND.size:
                text, flags = command_text(raw)
                traced, pending = bool(flags & FLAG_TRACE), bytearray()
                write(f"{entry['t']:10.6f} > {text}")
            else:
                write(f"{entry['t']:10.6f} > data {raw.hex()}")
        elif kind == "bulk_in":
            result = entry.get("result")
            if not isinstance(result, str):
                write(f"{entry['t']:10.6f} < {result}")
                continue
            raw = bytes.fromhex(result)
            if is_status(raw):
                if traced and pending:
                    for line in record_lines(as_records(pending[: len(pending) // 4 * 4])):
                        write(line)
                elif pending:
                    write(f"           < data {bytes(pending)!r}")
                status = parse_status(raw)
                write(
                    f"{entry['t']:10.6f} < {name(Op, status.op)} {name(Status, status.code)} "
                    f"count={status.count} flags=0x{status.flags:02x} "
                    f"lines={line_names(status.lines)} detail=0x{status.detail:x}"
                )
                pending = bytearray()
            else:
                pending += raw
        elif kind in ("ctrl_in", "ctrl_out"):
            request = entry.get("request", {})
            write(f"{entry['t']:10.6f} {kind} {request.get('bRequest')} -> {entry.get('result')}")


def main(argv=None):
    """Decode each session file given."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="+")
    parser.add_argument("--from-t", type=float, default=0.0, help="skip entries before t")
    args = parser.parse_args(argv)
    for path in args.session:
        with open(path, encoding="utf-8") as handle:
            entries = [json.loads(line) for line in handle]
        entries = [e for e in entries[1:] if e.get("t", 0.0) >= args.from_t]
        dump(entries, lambda text: sys.stdout.write(text + "\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
