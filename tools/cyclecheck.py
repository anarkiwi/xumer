"""Cycle checker hook (docs/spec/timing.md#cycle-checker).

Lists the timed sections of a linked ELF from its xt_<section>_<point> labels
and writes the constraint report. No timed sections: an empty report passes.
A timed section fails until the checker's rules are implemented for it.
"""

import argparse
import pathlib
import re
import subprocess
import sys

LABEL = re.compile(r"^xt_(?P<section>[a-z0-9_]+?)_(?P<point>enter|exit|[a-z]+\d*)$")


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


def check(sections):
    """(report lines, failures) for the timed sections found."""
    lines = ["section | constraint | required | measured | result"]
    failures = []
    for section, points in sorted(sections.items()):
        missing = {"enter", "exit"} - points
        if missing:
            failures.append(f"{section}: missing {', '.join(sorted(missing))} label")
        failures.append(f"{section}: no checker rules implemented for timed sections yet")
        lines.append(f"{section} | all | - | - | FAIL")
    return lines, failures


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf", type=pathlib.Path)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--nm", default="avr-nm")
    args = parser.parse_args(argv)
    result = subprocess.run([args.nm, str(args.elf)], capture_output=True, text=True, check=True)
    sections = timed_sections(name for _, name in symbols(result.stdout))
    lines, failures = check(sections)
    lines.append(f"{len(sections)} timed section(s), {len(failures)} failure(s)")
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for failure in failures:
        print(failure, file=sys.stderr)
    print(lines[-1])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
