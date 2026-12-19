"""The disk-write safety rules (docs/spec/host-api.md#safety), checked before any bus traffic."""

import re

from xumer.errors import SafetyRefused

COMMAND_CHANNEL = 15
WRITE_SA = 1
DISK_COMMANDS = (b"N", b"S", b"R", b"C", b"V", b"B-W", b"B-A", b"B-F", b"U2", b"UB", b"&")
MEMORY_WRITE = b"M-W"
JOB_QUEUE = (0x0000, 0x0100)
WRITE_MODES = re.compile(rb",\s*[WAM]\b", re.IGNORECASE)
CONFIRM_TEXT = "needs allow_disk_write=True and confirm=True"


def as_bytes(text):
    """PETSCII bytes of a command or name given as str or bytes."""
    return text.encode("ascii") if isinstance(text, str) else bytes(text)


def touches_job_queue(addr, length):
    """Whether [addr, addr + length) overlaps the DOS job queue."""
    return addr < JOB_QUEUE[1] and addr + length > JOB_QUEUE[0]


def disk_command(cmd):
    """The rule a command-channel string breaks, or None when it cannot change a disk."""
    cmd = as_bytes(cmd).lstrip()
    upper = cmd.upper()
    if upper.startswith(MEMORY_WRITE):
        if len(cmd) < 6:
            return None
        addr = cmd[3] | cmd[4] << 8
        return "M-W into the job queue" if touches_job_queue(addr, cmd[5]) else None
    for prefix in DISK_COMMANDS:
        if upper.startswith(prefix):
            return f"DOS command {prefix.decode()}"
    return None


def write_open(name, sa):
    """The rule an open breaks, or None when it opens nothing for writing."""
    name = as_bytes(name)
    if sa == COMMAND_CHANNEL:
        return disk_command(name)
    if sa == WRITE_SA:
        return "secondary address 1"
    if name.startswith(b"@"):
        return "a leading @"
    if WRITE_MODES.search(name):
        return "a write mode (,W ,A or ,M)"
    return None


def check(rule, allow_disk_write, confirm):
    """SafetyRefused when a rule is broken and the caller did not give both flags."""
    if rule is not None and not (allow_disk_write and confirm):
        raise SafetyRefused(f"{rule} {CONFIRM_TEXT}")
    return rule is not None
