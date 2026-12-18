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
TIMEOUT_MAX_MS = 3_600_000


Status = enum.IntEnum("Status", SPEC["status"])
Op = enum.IntEnum("Op", SPEC["ops"])
ImageKind = enum.IntEnum("ImageKind", SPEC["image_kind"])
Caps = enum.IntFlag(
    "Caps", {name: 1 << bit for name, bit in SPEC["caps"].items() if isinstance(bit, int)}
)
MINIMAL_CAPS = Caps(0)
for _name in SPEC["caps"]["minimal_image"]:
    MINIMAL_CAPS |= Caps[_name]
del _name
