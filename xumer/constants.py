"""Named constants taken from the generated spec module."""

import enum

from xumer.spec import SPEC

USB = SPEC["usb"]
REQUESTS = SPEC["usb"]["requests"]
TIMING = SPEC["usb"]["timing"]
BOOTLOADER = SPEC["bootloader"]
HOST = SPEC["host"]["defaults"]

VID = USB["vid"]
PID = USB["pid"]
PRODUCT = USB["product"]
DFU_VID = BOOTLOADER["dfu_vid"]
DFU_PID = BOOTLOADER["dfu_pid"]
UPSTREAM_VID = USB["upstream_vid"]
UPSTREAM_PID = USB["upstream_pid"]
EP_IN = USB["ep_in"]
EP_OUT = USB["ep_out"]
IDENTIFY_BYTES = USB["identify_bytes"]
STATUS_BYTES = USB["status_bytes"]
ABORT_REPLY_BYTES = USB["abort_reply_bytes"]
COMMAND_MAGIC = USB["command_magic"]
STATUS_MAGIC = USB["status_magic"]
IDENTIFY_MAGIC = USB["identify_magic"].encode("ascii")
PARAMS_MAX = USB["params_max_bytes"]
PROTOCOL = (SPEC["protocol"]["major"], SPEC["protocol"]["minor"])
APP_MAX_BYTES = SPEC["board"]["app_max_bytes"]
BOARD_ID = SPEC["board"]["id"]
VENDOR_IN = 0xC0
VENDOR_OUT = 0x40
CONTROL_TIMEOUT_S = HOST["control_timeout_s"]
COMMAND_TIMEOUT_S = HOST["command_timeout_s"]
PROGRESS_INTERVAL_S = HOST["progress_interval_s"]
TIMEOUT_MIN_MS = USB["timeout_min_ms"]
TIMEOUT_MAX_MS = USB["timeout_max_ms"]
BANK_BYTES = USB["bank_bytes"]
CLOCK_HZ = SPEC["board"]["cpu_hz"]
CLAIM_RETRY_S = TIMING["claim_retry_ms"] / 1000
CLAIM_POLL_S = TIMING["claim_retry_poll_ms"] / 1000
TRACE = SPEC["trace"]
IEC = SPEC["iec"]
BUDGETS = SPEC["budgets"]
RISE_CLOCKS = BUDGETS["rise_clocks"]


Status = enum.IntEnum("Status", SPEC["status"])
Op = enum.IntEnum("Op", SPEC["ops"])
StatusFlag = enum.IntFlag(
    "StatusFlag", {name: 1 << bit for name, bit in SPEC["status_flags"].items()}
)
Lines = enum.IntFlag("Lines", {name.upper(): 1 << bit for name, bit in SPEC["lines"].items()})
ALL_LINES = Lines((1 << len(SPEC["lines"])) - 1)
UNPOWERED = Lines.ATN | Lines.CLK | Lines.DATA
ImageKind = enum.IntEnum("ImageKind", SPEC["image_kind"])
Caps = enum.IntFlag(
    "Caps", {name: 1 << bit for name, bit in SPEC["caps"].items() if isinstance(bit, int)}
)
MINIMAL_CAPS = Caps(0)
for _name in SPEC["caps"]["minimal_image"]:
    MINIMAL_CAPS |= Caps[_name]
del _name


def line_names(lines):
    """Names of the lines set, joined by |, or "none"."""
    names = [line.name for line in Lines if line & Lines(int(lines))]
    return "|".join(names) if names else "none"
