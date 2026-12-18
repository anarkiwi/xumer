"""The `xumer` command line tool (docs/spec/tool.md)."""

import argparse
import dataclasses
import datetime
import json
import pathlib
import shlex
import sys

from xumer import __version__, udev
from xumer.adapter import Adapter, SystemClock, is_bootloader, make_backend
from xumer.constants import CONTROL_TIMEOUT_S
from xumer.errors import (
    AccessDenied,
    AdapterNotFound,
    InBootloader,
    XumerError,
)
from xumer.flash import Flasher
from xumer.identity import caps_names
from xumer.verify import Stage0, Stage0Config

OK, FAILED, USAGE = 0, 1, 2
ENVIRONMENT_ERRORS = (AdapterNotFound, AccessDenied, InBootloader)


class Output:
    """Prints results as text, or as one JSON object per result."""

    def __init__(self, as_json, stream=None):
        self.as_json = as_json
        self.stream = stream or sys.stdout

    def emit(self, obj, text):
        """Print one result."""
        print(json.dumps(obj, sort_keys=True) if self.as_json else text, file=self.stream)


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
    reset = sub.add_parser("reset", parents=[common], help="adapter reset")
    reset.add_argument("--adapter", action="store_true", required=True, help="abort, no USB reset")
    reset.add_argument("--reboot", action="store_true", help="watchdog reboot")
    verify = sub.add_parser("verify", parents=[common], help="run a hardware checklist stage")
    verify.add_argument("--stage", type=int, required=True, choices=[0])
    verify.add_argument("--hex", type=pathlib.Path, required=True, help="the minimal image")
    verify.add_argument("--v14-hex", type=pathlib.Path, required=True)
    verify.add_argument("--v14-tool", type=pathlib.Path, action="append", default=[])
    verify.add_argument("--v14-enter", required=True, help="command that enters DFU from v14")
    verify.add_argument("--v14-check", required=True, help="command that exits 0 when v14 is seen")
    verify.add_argument("--dfu-programmer", default="dfu-programmer")
    verify.add_argument("--artifacts", type=pathlib.Path, default=pathlib.Path("artifacts"))
    verify.add_argument("--no-progress", action="store_true")
    rules = sub.add_parser("udev", parents=[common], help="print or install the udev rule")
    rules.add_argument("--install", action="store_true", help="write the rule and reload (root)")
    return top


def cmd_identify(args, backend, out, _clock):
    """xumer identify / xumer caps."""
    try:
        with Adapter.open(args.serial, backend=backend, timeout=args.timeout) as adapter:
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


def cmd_reset(args, backend, out, _clock):
    """xumer reset --adapter [--reboot]."""
    with Adapter.open(args.serial, backend=backend, timeout=args.timeout) as adapter:
        if args.reboot:
            adapter.reboot()
            out.emit({"reboot": True}, "rebooting")
            return OK
        result = adapter.abort()
    out.emit(
        dataclasses.asdict(result), f"abort: {'was running' if result.was_running else 'idle'}"
    )
    return OK


def cmd_verify(args, backend, out, clock):
    """xumer verify --stage 0."""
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

    def report(line):
        out.emit(line, f"{line['step']}: {line['result']} {json.dumps(line['values'])}")

    stage = Stage0(
        config, backend, clock, report=report, progress=not getattr(args, "no_progress", False)
    )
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
    "verify": cmd_verify,
    "udev": cmd_udev,
}


def default_record(args):
    """A session recording for verify, next to its record, unless one was asked for."""
    if args.record is None and args.command == "verify":
        args.artifacts.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        return args.artifacts / f"stage0-{stamp}.session.jsonl"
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


def main_exit():
    """Console script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    main_exit()
