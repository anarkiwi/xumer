"""Check which code of a firmware ELF addresses the IEC pins' ports, and its UEINTX stores.

Ports C and D hold every IEC pin (docs/spec/hardware.md#pins). The minimal
image must not name PINC, DDRC, PORTC, PIND, DDRD or PORTD at all. In the full
image only the hardware layer (xu_hw_*) and timed sections (xt_*) may, and the
sniff section may only read them.

Every store to UEINTX must write KILLBK (bit 2) as 0 unless it writes back a
value read from UEINTX (docs/spec/usb.md#in-banks): 1 kills a loaded IN bank.
"""

import argparse
import bisect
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
WRITES = frozenset(["out", "sbi", "cbi", "sts"])
UEINTX = 0xE8
KILLBK = 1 << 2
INSTRUCTION = re.compile(r"^\s*([0-9a-f]+):\t(?:[0-9a-f]{2} )+\s*\t(\w+)\s*([^;]*)")
NOT_WRITING = frozenset(["cp", "cpc", "cpi", "sbrc", "sbrs", "push", "out", "st", "std", "sts"])
ALLOWED = ("xu_hw_", "xt_")
READ_ONLY = ("xt_sniff_", "sniff_")
CODE_TYPES = frozenset("tTwW")


def port_accesses(disassembly):
    """(address, mnemonic, text) of each access to a port C or D register."""
    found = []
    for line in disassembly.splitlines():
        match = IO_OPS.match(line)
        register = None
        if match:
            register = int(match[3], 16)
        else:
            match = DATA_OPS.match(line)
            if match:
                register = int(match[3], 16) - DATA_OFFSET
        if register in IO_ADDRESSES:
            found.append((int(match[1], 16), match[2], line.split("\t", 2)[-1].strip()))
    return found


def instructions(disassembly):
    """(address, mnemonic, operands) of each instruction line."""
    out = []
    for line in disassembly.splitlines():
        match = INSTRUCTION.match(line)
        if match:
            operands = [part.strip() for part in match[3].split(",")] if match[3].strip() else []
            out.append((int(match[1], 16), match[2], operands))
    return out


def stored_value(listing, index, register):
    """The value listing[:index] last put in register: an int, "UEINTX" (read back) or None."""
    for _, mnemonic, operands in reversed(listing[:index]):
        if not operands or operands[0] != register or mnemonic in NOT_WRITING:
            continue
        if mnemonic == "ldi":
            return int(operands[1], 0)
        if mnemonic == "lds":
            return "UEINTX" if int(operands[1], 16) == UEINTX else None
        if mnemonic == "andi":
            continue
        if mnemonic == "mov":
            register = operands[1]
            continue
        return None
    return None


def ueintx_kills(disassembly):
    """(address, reason) of each UEINTX store that may write KILLBK as 1."""
    listing = instructions(disassembly)
    out = []
    for index, (address, mnemonic, operands) in enumerate(listing):
        if mnemonic != "sts" or int(operands[0], 16) != UEINTX:
            continue
        value = stored_value(listing, index, operands[1])
        if value is None:
            out.append((address, f"UEINTX store of {operands[1]}, value unknown"))
        elif value != "UEINTX" and value & KILLBK:
            out.append((address, f"UEINTX store of 0x{value:02X} sets KILLBK"))
    return out


def code_symbols(nm_output):
    """Sorted (address, name) of the code symbols in nm output."""
    out = []
    for line in nm_output.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] in CODE_TYPES and not parts[2].startswith("."):
            out.append((int(parts[0], 16), parts[2]))
    return sorted(out)


def owner(symbols, address):
    """Name of the code symbol at or before address."""
    index = bisect.bisect_right([a for a, _ in symbols], address) - 1
    return symbols[index][1] if index >= 0 else "?"


def violations(found, symbols, full):
    """(address, text, reason) of each access the image may not make."""
    out = []
    for address, mnemonic, text in found:
        name = owner(symbols, address)
        if not full:
            out.append((address, text, "the minimal image touches no IEC pin"))
        elif not name.startswith(ALLOWED + READ_ONLY):
            out.append((address, text, f"{name} is outside the hardware layer"))
        elif name.startswith(READ_ONLY) and mnemonic in WRITES:
            out.append((address, text, f"{name} writes a port in the sniff loop"))
    return out


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("elf", type=pathlib.Path)
    parser.add_argument("--full", action="store_true", help="check as the full image")
    parser.add_argument("--objdump", default="avr-objdump")
    parser.add_argument("--nm", default="avr-nm")
    args = parser.parse_args(argv)
    disassembly = subprocess.run(
        [args.objdump, "-d", str(args.elf)], capture_output=True, text=True, check=True
    ).stdout
    listing = subprocess.run(
        [args.nm, str(args.elf)], capture_output=True, text=True, check=True
    ).stdout
    found = port_accesses(disassembly)
    bad = violations(found, code_symbols(listing), args.full)
    for address, text, reason in bad:
        print(f"0x{address:04x}: {text}: {reason}", file=sys.stderr)
    kills = ueintx_kills(disassembly)
    for address, reason in kills:
        print(f"0x{address:04x}: {reason}", file=sys.stderr)
    print(f"{len(found)} access(es) to IEC ports, {len(bad)} not allowed")
    print(f"{len(kills)} UEINTX store(s) that may kill an IN bank")
    return 1 if bad or kills else 0


if __name__ == "__main__":
    sys.exit(main())
