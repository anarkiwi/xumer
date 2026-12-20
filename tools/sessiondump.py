"""Decode a recorded USB session: commands, statuses and active-trace records.

With --memory, list each memory-read instead: device, address, count, the reply's
length, and "lost" where the reply is not count bytes and a CR. With --streams,
list each capture stream: its terminal and drive ends, and the 1571 decode.
"""

import argparse
import json
import sys

from xumer import capture, stream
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


def memory_reads(entries):
    """(t, device, address, count, reply) of each M-R sent through the command channel."""
    dev, cmd, last_op, rows = None, b"", None, []
    for entry in entries:
        kind, raw = entry.get("kind"), entry.get("payload") or entry.get("result")
        raw = bytes.fromhex(raw) if isinstance(raw, str) else b""
        if kind == "bulk_out" and int.from_bytes(raw[:2], "little") == COMMAND_MAGIC:
            _, last_op, _, _, plen, *_ = COMMAND.unpack_from(raw)
            if last_op == Op.iec_listen and plen:
                dev = raw[COMMAND.size]
        elif kind == "bulk_out" and last_op == Op.iec_write:
            cmd = raw if raw[:3] == b"M-R" and len(raw) >= 6 else b""
        elif kind == "bulk_in" and last_op == Op.iec_read and cmd and not is_status(raw):
            addr, count = cmd[3] | cmd[4] << 8, cmd[5]
            rows.append((entry["t"], dev, addr, count, raw))
            cmd = b""
    return rows


def memory_lines(rows):
    """One text line per memory_reads row."""
    out = []
    for t, dev, addr, count, reply in rows:
        lost = "" if len(reply) == count + 1 and reply[-1:] == b"\r" else f" lost {reply!r}"
        out.append(f"{t:10.6f} dev {dev} M-R 0x{addr:04x}+{count} reply {len(reply)}{lost}")
    return out


def transfers(entries):
    """Yield time, op, parameters, tag, IN data and status (None if incomplete)."""
    command = None
    remaining = 0
    data = bytearray()
    for entry in entries:
        kind = entry.get("kind")
        if kind == "bulk_out":
            raw = bytes.fromhex(entry["payload"])
            if remaining:
                remaining -= len(raw)
                continue
            if len(raw) < COMMAND.size or int.from_bytes(raw[:2], "little") != COMMAND_MAGIC:
                continue
            if command:
                yield *command, bytes(data), None
            _, op, _, tag, plen, _, remaining, *_ = COMMAND.unpack_from(raw)
            command = entry["t"], op, raw[COMMAND.size : COMMAND.size + plen], tag
            data.clear()
        elif command and kind == "bulk_in" and isinstance(entry.get("result"), str):
            raw = bytes.fromhex(entry["result"])
            if is_status(raw):
                yield *command, bytes(data), parse_status(raw)
                command = None
            else:
                data += raw
    if command:
        yield *command, bytes(data), None


def streams(entries):
    """(t, IN bytes) of each srq_stream: its units, without the status."""
    return [(t, data) for t, op, _, _, data, _ in transfers(entries) if op == Op.srq_stream]


def stream_lines(rows):
    """One text line per stream: ends, counts and its 1571 decode."""
    out = []
    for t, raw in rows:
        result = stream.parse(raw)
        track = capture.decode_1571(result)
        out.append(
            f"{t:10.6f} stream {len(raw)} B {result.status}/{result.drive_end} "
            f"data {result.data.size} meta {result.meta_values.size} "
            f"index {track.indexes} headers {track.headers} sectors {len(track.sectors)} "
            f"unparsed {track.unparsed[:8]}"
        )
    return out


def main(argv=None):
    """Decode each session file given."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="+")
    parser.add_argument("--from-t", type=float, default=0.0, help="skip entries before t")
    parser.add_argument("--memory", action="store_true", help="list the memory-reads only")
    parser.add_argument("--streams", action="store_true", help="list the capture streams only")
    args = parser.parse_args(argv)
    for path in args.session:
        with open(path, encoding="utf-8") as handle:
            entries = [json.loads(line) for line in handle]
        entries = [e for e in entries[1:] if e.get("t", 0.0) >= args.from_t]
        if args.memory:
            sys.stdout.writelines(line + "\n" for line in memory_lines(memory_reads(entries)))
        elif args.streams:
            sys.stdout.writelines(line + "\n" for line in stream_lines(streams(entries)))
        else:
            dump(entries, lambda text: sys.stdout.write(text + "\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
