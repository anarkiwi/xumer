"""Check that a firmware ELF never addresses the IEC pins' ports.

The minimal image must not touch an IEC pin, and ports C and D hold them all
(docs/spec/hardware.md#pins): any instruction naming PINC, DDRC, PORTC, PIND,
DDRD or PORTD by I/O or data address fails the check.
"""

import argparse
import pathlib
import re
import subprocess
import sys

IO_ADDRESSES = range(0x06, 0x0C)
DATA_OFFSET = 0x20
IO_OPS = re.compile(
    r"^\s*([0-9a-f]+):.*?\t(in|out|sbi|cbi|sbis|sbic)\s+(?:r\d+,\s*)?0x([0-9a-fA-F]+)"
)
DATA_OPS = re.compile(r"^\s*([0-9a-f]+):.*?\t(lds|sts)\s+(?:r\d+,\s*)?0x([0-9a-fA-F]+)")


def port_accesses(disassembly):
    """(address, instruction) of each access to a port C or D register."""
    found = []
    for line in disassembly.splitlines():
        match = IO_OPS.match(line)
        if match and int(match[3], 16) in IO_ADDRESSES:
            found.append((int(match[1], 16), line.split("\t", 2)[-1].strip()))
            continue
        match = DATA_OPS.match(line)
        if match and int(match[3], 16) - DATA_OFFSET in IO_ADDRESSES:
            found.append((int(match[1], 16), line.split("\t", 2)[-1].strip()))
    return found


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf", type=pathlib.Path)
    parser.add_argument("--objdump", default="avr-objdump")
    args = parser.parse_args(argv)
    result = subprocess.run(
        [args.objdump, "-d", str(args.elf)], capture_output=True, text=True, check=True
    )
    found = port_accesses(result.stdout)
    for address, text in found:
        print(f"0x{address:04x}: {text}", file=sys.stderr)
    print(f"{len(found)} access(es) to IEC ports")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
