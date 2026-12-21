"""The `xumer` command line tool (docs/spec/tool.md)."""

import argparse
import dataclasses
import datetime
import json
import pathlib
import shlex
import sys

import numpy as np
import tqdm

from xumer import __version__, iectiming, udev
from xumer.adapter import Adapter, SystemClock, is_bootloader, make_backend
from xumer.constants import ALL_LINES, CONTROL_TIMEOUT_S, IEC, Lines, Op, line_names
from xumer.errors import (
    AccessDenied,
    AdapterNotFound,
    InBootloader,
    XumerError,
    XumerTimeout,
)
from xumer.flash import Flasher
from xumer.identity import caps_names
from xumer.selftest import Selftest
from xumer.stage2 import Stage2, Stage2Config
from xumer.stage3 import Stage3, Stage3Config
from xumer.verify import Stage0, Stage0Config, Stage1, Stage1Config

OK, FAILED, USAGE = 0, 1, 2
WATCH_SLICE_S = 0.02
LINE_NAMES = [line.name for line in Lines]
ENVIRONMENT_ERRORS = (AdapterNotFound, AccessDenied, InBootloader)


class Output:
    """Prints results as text, or as one JSON object per result."""

    def __init__(self, as_json, stream=None):
        self.as_json = as_json
        self.stream = stream or sys.stdout

    def emit(self, obj, text):
        """Print one result."""
        print(
            json.dumps(obj, sort_keys=True) if self.as_json else text, file=self.stream, flush=True
        )


def _common(suppress):
    """Options every command takes; subcommands do not override the top level's."""
    default = {"default": argparse.SUPPRESS} if suppress else {}
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--serial", help="USB serial of the adapter to use", **default)
    common.add_argument("--json", action="store_true", help="one JSON object per result", **default)
    common.add_argument(
        "--record", type=pathlib.Path, help="record the USB session to FILE", **default
    )
    common.add_argument(
        "--timeout",
        type=float,
        help="seconds",
        **(default or {"default": CONTROL_TIMEOUT_S}),
    )
    return common


def parser():
    """The argument parser."""
    common = _common(True)
    top = argparse.ArgumentParser(prog="xumer", description=__doc__, parents=[_common(False)])
    top.add_argument("--version", action="version", version=f"xumer {__version__}")
    sub = top.add_subparsers(dest="command", required=True)
    sub.add_parser("identify", parents=[common], help="identify the adapter")
    sub.add_parser("caps", parents=[common], help="capability bits by name")
    flash = sub.add_parser("flash", parents=[common], help="flash a hex through the bootloader")
    mode = flash.add_mutually_exclusive_group(required=True)
    mode.add_argument("hex", nargs="?", type=pathlib.Path)
    mode.add_argument("--enter-only", action="store_true", help="enter DFU only")
    mode.add_argument("--start-only", action="store_true", help="start the application only")
    flash.add_argument("--dry-run", action="store_true", help="check the hex and identify only")
    flash.add_argument("--no-progress", action="store_true")
    reset = sub.add_parser("reset", parents=[common], help="bus reset, or adapter reset")
    reset.add_argument("--adapter", action="store_true", help="abort: adapter reset, no USB reset")
    reset.add_argument("--reboot", action="store_true", help="with --adapter: watchdog reboot")
    reset.add_argument("--hold-ms", type=int, default=IEC["reset_hold_ms"])
    reset.add_argument("--settle", type=float, default=float(IEC["reset_settle_default_s"]))
    reset.add_argument("--no-settle", action="store_true", help="do not wait for the drives")
    selftest = sub.add_parser("selftest", parents=[common], help="adapter self-test, no drive")
    selftest.add_argument("--no-reset", action="store_true", help="do not loop back RESET")
    selftest.add_argument("--require-powered", action="store_true")
    selftest.add_argument("--no-progress", action="store_true")
    lines = sub.add_parser("lines", parents=[common], help="read, watch or set the lines")
    lines.add_argument("--watch", action="store_true", help="print each change")
    lines.add_argument("--for", dest="watch_s", type=float, help="with --watch: stop after S")
    lines.add_argument("--set", choices=LINE_NAMES, action="append", default=[])
    lines.add_argument("--release", choices=LINE_NAMES, action="append", default=[])
    for name, helptext in (("trace", "trace the bus"), ("sniff", "sniff the bus for S seconds")):
        trace = sub.add_parser(name, parents=[common], help=helptext)
        if name == "trace":
            how = trace.add_mutually_exclusive_group(required=True)
            how.add_argument("--sniff", type=float, metavar="S")
            how.add_argument("--active", action="store_true", help="trace one op: status DEV, ...")
            trace.add_argument(
                "op", nargs="*", help="with --active: status DEV | dir DEV | mr DEV ADDR N | reset"
            )
        else:
            trace.add_argument("sniff", type=float, metavar="S")
        trace.add_argument("--out", type=pathlib.Path, help="write records and events (.npz)")
        trace.add_argument("--no-progress", action="store_true")
    _verify_parser(sub, common)
    rules = sub.add_parser("udev", parents=[common], help="print or install the udev rule")
    rules.add_argument("--install", action="store_true", help="write the rule and reload (root)")
    return top


def _verify_parser(sub, common):
    """The verify subcommand's options."""
    verify = sub.add_parser("verify", parents=[common], help="run a hardware checklist stage")
    verify.add_argument("--stage", type=int, required=True, choices=[0, 1, 2, 3])
    verify.add_argument(
        "--hex", type=pathlib.Path, required=True, help="stage 0: the minimal image; 1-3: full"
    )
    verify.add_argument(
        "--drive-code",
        type=pathlib.Path,
        help="stage 3: the directory `nybulah drivecode --out DIR` wrote",
    )
    verify.add_argument(
        "--drives", help="stages 2, 3: device numbers, comma separated (default: search 8-30)"
    )
    verify.add_argument("--v14-hex", type=pathlib.Path)
    verify.add_argument("--v14-tool", type=pathlib.Path, action="append", default=[])
    verify.add_argument("--v14-enter", help="command that enters DFU from v14")
    verify.add_argument("--v14-check", help="command that exits 0 when v14 is seen")
    verify.add_argument("--dfu-programmer", default="dfu-programmer")
    verify.add_argument(
        "--drives-off", action="store_true", help="stage 1: IEC connected, all drives powered off"
    )
    verify.add_argument("--no-reset", action="store_true", help="stages 1, 2: no RESET loopback")
    verify.add_argument(
        "--planned-resets-only",
        action="store_true",
        help="stages 2, 3: stop on a held bus, no reset retries or recovery pulses",
    )
    verify.add_argument("--artifacts", type=pathlib.Path, default=pathlib.Path("artifacts"))
    verify.add_argument("--no-progress", action="store_true")


def cmd_identify(args, backend, out, clock):
    """xumer identify / xumer caps."""
    try:
        with Adapter.open(
            args.serial, backend=backend, timeout=args.timeout, clock=clock
        ) as adapter:
            identity = adapter.identity
    except InBootloader:
        out.emit({"bootloader": "03eb:2ff0"}, "only the DFU bootloader (03eb:2ff0) is present")
        return OK
    if args.command == "caps":
        names = caps_names(identity.caps)
        out.emit({"caps": names}, " ".join(names))
        return OK
    fields = identity.as_dict()
    out.emit(fields, "\n".join(f"{key}: {value}" for key, value in fields.items()))
    return OK


def _step_printer(out):
    def report(step):
        mark = "ok" if step.ok else "FAIL"
        out.emit(dataclasses.asdict(step), f"{step.name}: {mark} {step.detail} ({step.seconds} s)")

    return report


def cmd_flash(args, backend, out, clock):
    """xumer flash."""
    flasher = Flasher(
        backend,
        clock=clock,
        serial=args.serial,
        timeout=args.timeout,
        report=_step_printer(out),
        progress=not args.no_progress,
    )
    if args.enter_only:
        flasher.enter()
        return OK
    if args.start_only:
        if not any(is_bootloader(info) for info in backend.devices()):
            raise AdapterNotFound("no bootloader (03eb:2ff0) present")
        flasher.start_app()
        return OK
    flasher.flash(args.hex, dry_run=args.dry_run)
    return OK


def cmd_reset(args, backend, out, clock):
    """xumer reset [--adapter [--reboot]]."""
    if args.reboot and not args.adapter:
        raise ValueError("--reboot needs --adapter")
    with Adapter.open(args.serial, backend=backend, timeout=args.timeout, clock=clock) as adapter:
        if not args.adapter:
            settle = None if args.no_settle else args.settle
            result = adapter.reset_bus(hold_ms=args.hold_ms, settle=settle)
            values = {
                "settle_s": None if result.settle_s is None else round(result.settle_s, 3),
                "clk_s": None if result.clk_s is None else round(result.clk_s, 3),
                "attempts": result.attempts,
                "lines": line_names(result.lines),
            }
            out.emit(
                values,
                f"bus reset: boot started {values['clk_s']} s, done {values['settle_s']} s,"
                f" {result.attempts} attempt(s), lines {values['lines']}",
            )
            return OK
        if args.reboot:
            adapter.reboot()
            out.emit({"reboot": True}, "rebooting")
            return OK
        result = adapter.abort()
    out.emit(
        dataclasses.asdict(result), f"abort: {'was running' if result.was_running else 'idle'}"
    )
    return OK


def cmd_selftest(args, backend, out, clock):
    """xumer selftest."""

    def report(check):
        out.emit(dataclasses.asdict(check), f"{check.name}: {check.result} {check.values}")

    with Adapter.open(
        args.serial, backend=backend, timeout=args.timeout, raw=True, clock=clock
    ) as adapter:
        test = Selftest(
            adapter,
            clock,
            no_reset=args.no_reset,
            require_powered=args.require_powered,
            progress=not args.no_progress,
            report=report,
        )
        return OK if test.run() else FAILED


def _lines_text(state):
    return (
        " ".join(f"{line.name}={'asserted' if state.bus & line else 'released'}" for line in Lines)
        + f" outputs={int(state.outputs):#04x}"
    )


def _lines_obj(state):
    return {
        "lines": {line.name: bool(state.bus & line) for line in Lines},
        "outputs": int(state.outputs),
    }


def cmd_lines(args, backend, out, clock):
    """xumer lines [--watch] [--set LINE] [--release LINE]."""
    with Adapter.open(
        args.serial, backend=backend, timeout=args.timeout, raw=True, clock=clock
    ) as adapter:
        if args.set or args.release:
            asserted = Lines(sum(Lines[name] for name in args.set))
            released = Lines(sum(Lines[name] for name in args.release))
            adapter.set_lines(assert_=asserted, release=released)
        state = adapter.line_state()
        out.emit(_lines_obj(state), _lines_text(state))
        if args.watch:
            watch(adapter, state.bus, out, clock, args.watch_s)
    return OK


def watch(adapter, bus, out, clock, seconds):
    """Print each change of the lines: lines_wait for each line's other level in turn."""
    start = clock.monotonic()
    try:
        while seconds is None or clock.monotonic() - start < seconds:
            for line in Lines:
                try:
                    now = adapter.wait_lines(line, ~bus & line, timeout=WATCH_SLICE_S)
                except XumerTimeout:
                    continue
                bus = now & ALL_LINES
                stamp = round(clock.monotonic() - start, 3)
                state = adapter.line_state()
                out.emit(
                    {"time_s": stamp, **_lines_obj(state)}, f"{stamp:9.3f} {_lines_text(state)}"
                )
    except KeyboardInterrupt:
        pass


ACTIVE_OPS = {"status": 1, "dir": 1, "mr": 3, "reset": 0}


def active_op(adapter, op):
    """Run one traced op of `trace --active`; returns the device it addressed or None."""
    if not op or op[0] not in ACTIVE_OPS or len(op) != ACTIVE_OPS[op[0]] + 1:
        raise ValueError("trace --active takes: status DEV | dir DEV | mr DEV ADDR N | reset")
    if op[0] == "reset":
        adapter.reset_bus()
        return None
    dev = int(op[1])
    if op[0] == "status":
        adapter.dos.status(dev)
    elif op[0] == "dir":
        adapter.dos.directory(dev)
    else:
        adapter.dos.read_memory(dev, int(op[2], 0), int(op[3], 0))
    return dev


def cmd_trace_active(args, backend, out, clock):
    """xumer trace --active -- OP ARGS."""
    with Adapter.open(args.serial, backend=backend, timeout=args.timeout, clock=clock) as adapter:
        failed = None
        with adapter.traced() as log:
            try:
                dev = active_op(adapter, args.op)
            except XumerError as err:
                failed, dev = err, int(args.op[1])
    analysis = iectiming.analyse(log.ops, [Op(trace.status.op).name for trace in log.ops])
    arrays = {}
    captures = [(Op(trace.status.op), trace) for trace in log.ops]
    if log.incomplete:
        captures.append(log.incomplete)
        analysis.problems.append(f"{log.incomplete[0].name}: incomplete trace (USB timeout)")
    for index, (op, trace) in enumerate(captures):
        name = op.name
        events = trace.events(device=dev)
        arrays[f"records_{index}"], arrays[f"events_{index}"] = trace.records, events
        summary = trace.summary()
        if trace.status is None:
            summary["incomplete"] = True
            arrays[f"incomplete_{index}"] = True
        out.emit({"op": name, **summary}, f"{name}: {summary}")
        if args.out is None:
            for event in events:
                fields = {key: event[key].item() for key in events.dtype.names}
                text = (
                    f"  {event['time_s'] * 1e6:12.3f} us {line_names(Lines(int(event['lines'])))}"
                    f" out={line_names(Lines(int(event['outputs'])))} driver={event['driver']}"
                )
                out.emit(fields, text)
    if args.out is not None:
        np.savez(args.out, **arrays)
        out.emit({"out": str(args.out)}, f"wrote {args.out}")
    report = analysis.report()
    out.emit({"timing": report}, f"timing: {'ok' if report['ok'] else 'FAIL'} {report['problems']}")
    if failed is not None:
        out.emit({"error": str(failed)}, f"error: {failed}")
    return OK if analysis.ok and failed is None else FAILED


def cmd_trace(args, backend, out, clock):
    """xumer trace --sniff S / xumer sniff S."""
    if getattr(args, "active", False):
        return cmd_trace_active(args, backend, out, clock)
    with Adapter.open(args.serial, backend=backend, timeout=args.timeout, clock=clock) as adapter:
        with tqdm.tqdm(
            unit="B", unit_scale=True, desc="sniff", file=sys.stderr, disable=args.no_progress
        ) as meter:
            trace = adapter.sniff(args.sniff, progress=meter)
    summary = trace.summary()
    if args.out is not None:
        trace.save(args.out)
        summary["out"] = str(args.out)
    out.emit(summary, " ".join(f"{key}={value}" for key, value in summary.items()))
    return OK if trace.end_name == "duration" else FAILED


def cmd_verify(args, backend, out, clock):
    """xumer verify --stage N."""

    def report(line):
        out.emit(line, f"{line['step']}: {line['result']} {json.dumps(line['values'])}")

    progress = not args.no_progress
    if args.drives_off and args.stage != 1:
        raise ValueError("--drives-off requires stage 1")
    if args.stage == 0:
        missing = [
            flag
            for flag, value in (
                ("--v14-hex", args.v14_hex),
                ("--v14-enter", args.v14_enter),
                ("--v14-check", args.v14_check),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"stage 0 needs {', '.join(missing)}")
        config = Stage0Config(
            hex=args.hex,
            v14_hex=args.v14_hex,
            v14_tools=args.v14_tool,
            v14_enter=shlex.split(args.v14_enter),
            v14_check=shlex.split(args.v14_check),
            dfu_programmer=args.dfu_programmer,
            artifacts=args.artifacts,
            serial=args.serial,
        )
        stage = Stage0(config, backend, clock, report=report, progress=progress)
    elif args.stage == 1:
        config = Stage1Config(
            hex=args.hex,
            artifacts=args.artifacts,
            serial=args.serial,
            no_reset=args.no_reset,
            drives_off=args.drives_off,
        )
        stage = Stage1(config, backend, clock, report=report, progress=progress)
    else:
        drives = None if args.drives is None else [int(d) for d in args.drives.split(",")]
        kind, config_kind = (Stage2, Stage2Config) if args.stage == 2 else (Stage3, Stage3Config)
        extra = {} if args.stage == 2 else {"drive_code": args.drive_code}
        config = config_kind(
            hex=args.hex,
            artifacts=args.artifacts,
            serial=args.serial,
            drives=drives,
            planned_resets_only=args.planned_resets_only,
            no_reset=args.no_reset,
            **extra,
        )
        stage = kind(config, backend, clock, report=report, progress=progress)
    passed = stage.run()
    path = stage.write(datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ"))
    out.emit({"record": str(path), "passed": passed}, f"record: {path}")
    return OK if passed else FAILED


def cmd_udev(args, _backend, out, _clock):
    """xumer udev [--install]."""
    if args.install:
        path = udev.install()
        out.emit({"installed": str(path)}, f"installed {path}")
    else:
        out.stream.write(udev.rule_text())
    return OK


COMMANDS = {
    "identify": cmd_identify,
    "caps": cmd_identify,
    "flash": cmd_flash,
    "reset": cmd_reset,
    "selftest": cmd_selftest,
    "lines": cmd_lines,
    "trace": cmd_trace,
    "sniff": cmd_trace,
    "verify": cmd_verify,
    "udev": cmd_udev,
}


def default_record(args):
    """A session recording for verify, next to its record, unless one was asked for."""
    if args.record is None and args.command == "verify":
        args.artifacts.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        return args.artifacts / f"stage{args.stage}-{stamp}.session.jsonl"
    return args.record


def main(argv=None, *, backend=None, clock=None, stdout=None):
    """Entry point; returns the exit status."""
    args = parser().parse_args(argv)
    out = Output(args.json, stdout)
    try:
        if args.command == "udev":
            return cmd_udev(args, None, out, None)
        usb, close = make_backend(backend, default_record(args))
        try:
            return COMMANDS[args.command](args, usb, out, clock or SystemClock())
        finally:
            close()
    except ENVIRONMENT_ERRORS as err:
        out.emit({"error": str(err), "type": type(err).__name__}, f"xumer: {err}")
        return USAGE
    except (XumerError, OSError) as err:
        out.emit({"error": str(err), "type": type(err).__name__}, f"xumer: {err}")
        return FAILED
    except ValueError as err:
        out.emit({"error": str(err), "type": "usage"}, f"xumer: {err}")
        return USAGE


def main_exit():
    """Console script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    main_exit()
