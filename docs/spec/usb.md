# USB

All multi-byte fields are little endian. Codes and sizes are in
[`spec/xumer.toml`](../../spec/xumer.toml) (`[usb]`, `[usb.requests]`,
`[ops]`, `[flags]`, `[status]`, `[caps]`).

## Identity

| Field | Value |
|---|---|
| speed | full speed (12 Mbit/s), bcdUSB 2.00 |
| VID:PID | 1209:0001 (`usb.vid`, `usb.pid`): pid.codes' testing ID, see below |
| device class | 0 (per interface) |
| bcdDevice | firmware major.minor in BCD (`firmware.version` 0.1.0 gives 0x0001) |
| strings | manufacturer `xumer`, product `xumer ZoomFloppy`, serial = the 10-byte unique serial from the signature row as 20 upper-case hex digits ([serial](#serial-number)) |
| configurations | one; bus powered, 100 mA |
| interface | one, class 0xFF, subclass 0, protocol 0 |

### Serial number

The datasheet's text (§23.8.10) gives the unique serial number as 10 bytes,
twice; its signature row table (Table 23-6) gives the range "from 0x000E
to 0x0018", which would be 11 addresses if both ends were included. The
text's count decides: the serial is the 10 bytes at signature row
addresses 0x0E to 0x17, and 0x18 is not read. The string is those bytes in
ascending address order, each as two upper-case hex digits, high nibble
first: 20 characters.

### The ID is not allocated

xumer is a local implementation, not a product. 1209:0001 is the testing
ID that pid.codes reserves for in-house testing; it is not allocated to
xumer, and other test devices may use it too. It must be changed before
any distribution of a device running xumer. pid.codes' terms for it say
that it must not be used on a device that will be redistributed, sold or
manufactured.

It differs from the ID of the upstream xum1541 firmware, 16d0:0504
(`usb.upstream_vid`, `usb.upstream_pid`), so stock xum1541 tools never
claim a device running xumer, and from the DFU bootloader's 03eb:2ff0.

### Identifying the device

Because the ID is shared, the host and tool never rely on it alone. A
device is xumer only when all three hold:

1. VID:PID is `usb.vid`:`usb.pid`;
2. the product string is `usb.product` (`xumer ZoomFloppy`);
3. the identify request ([negotiation](#negotiation)) answers with magic
   `XUMR` and a 64-byte block. The protocol major decides what the host
   may do with it.

A device that fails 2 is skipped without any request. One that fails 3 is
reported as "not xumer" and left alone.

The host tool installs a udev rule for this ID and for the DFU bootloader
(03eb:2ff0) ([tool](tool.md#udev)). The rule only grants access.

### Discovery without udev

Discovery and every wait for a device to appear (the application, or the
bootloader) must work without udev and without hotplug events, for
example in a container with no udev. Each scan must see the bus as it is
at that moment. Found at stage 0: in such an environment a libusb context
never reports devices that arrived after the context was created, so a
scan that reused one context missed both 03eb:2ff0 and 1209:0001 although
each was back within milliseconds. A scan therefore enumerates through a
context created for that scan, and opening a device does the same.

### Claiming after enumeration

Desktop services probe new USB devices as they appear: fwupd claims a DFU
interface such as 03eb:2ff0's for a short time after it enumerates. Found
at stage 1, on a host running fwupd: a claim made right after 03eb:2ff0
appeared failed as busy, and the same claim succeeded moments later. So
the host retries a claim that fails as busy every `claim_retry_poll_ms`
until `claim_retry_ms` have passed since the device was found, and only
then reports `Busy`. This applies to the application and the bootloader
alike. The host never stops or reconfigures such services.

## Endpoints

| Endpoint | Type | Size | Banks | Use |
|---|---|---|---|---|
| 0 | control | 32 | 1 | management requests |
| 0x83 | bulk IN | 32 | 2 | data, trace records, status blocks |
| 0x04 | bulk OUT | 32 | 2 | command headers and data |

Derivation: the ATmega32U2 has 176 bytes of endpoint DPRAM (datasheet §21),
and only endpoints 3 and 4 offer two banks (ping-pong). Two double-banked
bulk endpoints of 32 bytes plus a 32-byte control endpoint use
32 + 2 × 2 × 32 = 160 bytes. 64-byte banks would need 288 and a 64-byte
control endpoint with 32-byte banks 192, both over 176. The 64-byte burst
of the timed transports is two banks.

The firmware runs the USB stack polled, with USB interrupts disabled. USB is
serviced only between timed sections. No timed section lasts longer than
`usb.timing.control_service_max_ms` (25 ms), with two exceptions that end
on their own: the SRQ capture stream and the sniff
([transports](transports.md#srq-capture-stream), [trace](trace.md)).

The bound comes from USB 2.0's request timing (§9.2.6): a standard request
with no data stage must complete, status stage included, within 50 ms of
its receipt (§9.2.6.4), and so must SetAddress (§9.2.6.3). A standard
request with an IN data stage has 500 ms to its first data packet and
50 ms from its last to the status stage. Vendor requests (xumer's
management requests) fall only under the general 5 s limit (§9.2.6.1). The
25 ms bound is half the tightest of these, so a request that arrives just
after a timed section starts is still served in time. During a stream or a
sniff the xumer host sends no control request, and other programs that
send requests to the device (for example reading its string descriptors)
should not run.

### IN banks

A timed section that fills IN banks hands each one to USB with a single
UEINTX write: FIFOCON and TXINI written 0, and every other flag written 1,
which leaves it as it is, except bit 2. On an IN endpoint bit 2 is KILLBK
(datasheet §21.18.15), and writing it 1 kills the last loaded bank, so the
write has it 0. Code that clears flags by reading UEINTX, clearing bits and
writing it back leaves bit 2 as read. tools/portcheck.py checks every
UEINTX store in the linked ELF.

## Bulk framing

One command at a time. The host sends a command, then the OUT data (if any),
reads the IN data (if any) and the status block, and only then sends the
next command.

### Command

The command is one OUT transfer of 20 + `plen` bytes (at most 28, so always
a short packet):

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | magic `usb.command_magic` (bytes `X`, `C`) |
| 2 | 1 | op (`[ops]`) |
| 3 | 1 | flags (`[flags]`): bit 0 `clk2` (2 MHz drive schedule), bit 1 `eoi_last`, bit 7 `trace` |
| 4 | 2 | tag, chosen by the host, echoed in the status |
| 6 | 1 | plen, 0-8 |
| 7 | 1 | reserved, 0 |
| 8 | 4 | out_len: bytes of OUT data that follow |
| 12 | 4 | in_len: most bytes of IN data the host will accept |
| 16 | 4 | timeout_ms, `usb.timeout_min_ms` to `usb.timeout_max_ms` (1 to 3 600 000). The command ends with `timeout` when it runs out |
| 20 | plen | params, per op below |

OUT data follows as separate packets, starting on a packet boundary; the
device knows its length, so no terminating short packet is required.

### Response

IN data: at most `in_len` bytes. If fewer are sent, the data ends with a
short packet, or a zero-length packet when the count is a multiple of 32.
Exactly `in_len` bytes end without a terminator. With `in_len` > 0 and no
IN data at all, a zero-length packet precedes the status block (0 is a
multiple of 32).

Then the status block, always its own 16-byte packet:

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | magic `usb.status_magic` (bytes `X`, `S`) |
| 2 | 1 | op |
| 3 | 1 | code (`[status]`) |
| 4 | 2 | tag |
| 6 | 1 | flags (`[status_flags]`): bit 0 EOI seen, bit 1 trace overrun, bit 2 go was retracted at least once |
| 7 | 1 | bus lines at completion (`[lines]` bits, 1 = asserted) |
| 8 | 4 | count: bytes moved (IN or OUT data, for the op's direction) |
| 12 | 4 | detail, per op |

On any code other than `ok`, `count` still reports the bytes moved and the
IN data so far is delivered before the status. A malformed header (bad
magic, plen > 8, unknown op, out_len and in_len both nonzero where the op
allows only one, timeout_ms outside its range) gets `bad_request`. The
device then discards `out_len` bytes of OUT data before it sends the
status; while discarding, an out-of-range timeout counts as the nearest
end of the range.

When more than one code applies, the first of these wins:
`not_identified`, `version`, `bad_request`, `not_supported`.

A command that ends early can leave OUT data in flight. After its
status, the adapter drops packets up to the outstanding byte count
without replying. The first well-formed command header ends the drop
and starts a command immediately. Abort and USB reset cancel the drop.
This rule is separate from discarding a rejected command's payload
before its status.

On receipt, only an accepted lines_set may preserve raw assertions.
USB reset and SET_CONFIGURATION release all outputs and require fresh
identification. Echo uses a 64-byte window. The host reads each piece
back before writing the next one.

### Ops

Wrong parameter lengths, unexpected OUT data, line mask bits 5–7 and
release_time line numbers above 4 give bad_request. A sniff requires
1 through `sniff_duration_max_ms` ms and room for at least 12 bytes.
A nonzero IN budget on an op without IN data gets a zero-length packet
before status. Active IEC tracing allows OUT data and IN trace records
together. A release_time reading counts polls in units of `poll_clocks`
starting at one. Its fixed timeout is one full 16-bit timer period.

| Op | Params | OUT | IN | detail | Cap |
|---|---|---|---|---|---|
| echo | none | n bytes | the same n bytes | 0 | echo |
| bus_reset | hold_ms u16, settle_ms u16 | | | ms from release until CLK and DATA are released, or `timeout` | bus_reset |
| lines_set | mask u8, value u8 | | | adapter outputs after | raw |
| lines_wait | mask u8, value u8 | | | µs waited until `(bus & mask) == value` | raw |
| release_time | line u8, hold_us u16 | | | clocks from release to reading released, `timeout` after 4096 µs | release_time |
| iec_listen | dev u8, sa u8 (0xFF none) | | | | iec |
| iec_talk | dev u8, sa u8 | | | | iec |
| iec_unlisten, iec_untalk | none | | | | iec |
| iec_open | dev u8, sa u8 | name | | | iec |
| iec_close | dev u8, sa u8 | | | | iec |
| iec_write | none; flag `eoi_last` | bytes | | | iec |
| iec_read | none | | up to in_len, ends at EOI | | iec |
| iec_atn | after u8: 0 stay talker, 1 turn around to listener, 2 release | bytes under ATN | | | iec |
| fast_open, fast_close | none | | | | xb or srq |
| xb_read / xb_write | none; `clk2` not allowed | / bytes | bytes / | bursts run | xb |
| srq_read / srq_write | none; flag `clk2` | / bytes | bytes / | bursts run | srq |
| srq_stream | none; `clk2` required | | 64-byte units, in_len a multiple of 64, at least 128 | terminal status | stream |
| sniff | duration_ms u32 | | trace records | records sent | trace_sniff |

An op whose capability bit is clear returns `not_supported`. The `trace`
flag is accepted on bus_reset, raw, iec and fast_open/fast_close ops only
(others: `not_supported`). With it set, IN carries trace records instead of
data ([trace](trace.md)). Semantics of each op: [iec](iec.md),
[transports](transports.md).

## Management requests

Vendor requests to the device (bmRequestType 0xC0 for IN, 0x40 for OUT):

| Request | Dir | wValue | wLength | Reply |
|---|---|---|---|---|
| identify | IN | host protocol, major << 8 \| minor | 64 | identify block |
| lines | IN | 0 | 2 | bus lines, adapter outputs (`[lines]` bits) |
| abort | IN | 0 | 8 | tag u16, op u8, state u8 (0 idle, 1 was running), count u32 |
| reboot | OUT | `reboot_magic` | 0 | none; the device resets through its watchdog and re-enumerates |
| enter_dfu | OUT | `dfu_magic` | 0 | none; the device enters the DFU bootloader |

A request must match its row exactly: identify has wLength 64; lines
wValue 0 and wLength 2; abort wValue 0 and wLength 8; reboot and
enter_dfu their magic and wLength 0. A wrong magic or length, a wrong
direction, or an unknown request is answered with a STALL. wIndex is
ignored.

An image without the `raw` capability (the minimal image) never reads an
IEC pin: it answers lines with a STALL, and its status blocks carry 0 as
the bus lines.

### Negotiation

The host's first request after opening the device is identify. Until
identify has been answered in the current configuration, every bulk command
gets `not_identified`. There is one protocol version, and negotiation
only refuses a mismatch: if the host's (major, minor) differs from the
device's in either part, identify is still answered (so the host can report
and flash), and every bulk command gets `version`. There are no
compatibility rules between versions. With matching versions the host
uses only what the capability bits offer; a bit is set only for what the
image contains.

Identify block (64 bytes):

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `XUMR` |
| 4 | 1 | protocol major |
| 5 | 1 | protocol minor |
| 6 | 2 | length of this block (64) |
| 8 | 8 | capability bitmap (`[caps]` bit numbers; unused bits 0) |
| 16 | 1 | firmware major |
| 17 | 1 | firmware minor |
| 18 | 2 | firmware patch |
| 20 | 1 | image kind (`[image_kind]`) |
| 21 | 1 | board id (`board.id`, 1 = ZoomFloppy) |
| 22 | 2 | board revision, 0 = unknown |
| 24 | 4 | CPU clock, Hz |
| 28 | 20 | build id: the git commit id (SHA-1) the image was built from |
| 48 | 8 | spec digest: first 8 bytes of SHA-256 over `spec/xumer.toml` as built |
| 56 | 1 | IN bank bytes |
| 57 | 1 | OUT bank bytes |
| 58 | 1 | banks per bulk endpoint |
| 59 | 1 | reset cause: MCUSR as read at start |
| 60 | 1 | build flags: bit 0 the tree was dirty; bits 1-7 reserved, 0 |
| 61 | 3 | reserved, 0 |

The host warns when the spec digest differs from its own and refuses when
the protocol version differs. The block is a constant in program memory
(the firmware sends the reset cause byte from RAM), so `xumer flash` can
find it in a hex by its magic and read the build id before flashing.

### Abort

abort ends the running command at its next safe point: the end of the
current timed section, which is at most 25 ms away, or the end of a stream
or sniff ([errors](errors.md#abort)). The firmware releases every adapter
output, resets both bulk endpoints (banks emptied) and replies with the
aborted command's tag and count. No status block is sent for that command.
The host then issues CLEAR_FEATURE(ENDPOINT_HALT) on both bulk endpoints,
using the host stack clear-halt call to reset both toggles, and discards any IN transfers
it had queued. With no command running, abort replies with state 0, tag 0, op 0 and
count 0. Even an idle abort releases every output.

## Bootloader entry

Software entry is the only supported path to the DFU bootloader.

1. The host sends enter_dfu with `dfu_magic`. The request is handled at the
   top of the control path, before any other request, and does not depend on
   the bus side. A running command is ended as for abort first.
2. The firmware completes the status stage and waits until the host has
   taken it, for at most `control_service_max_ms` (25 ms); then it goes on
   regardless.
3. It releases every IEC output and returns every pin it uses to its reset
   state (input, no pull-up), disables the watchdog, disables interrupts,
   stops every timer and clears their interrupt masks.
4. It detaches from USB and holds the detach for `detach_hold_ms` (1 ms),
   so the hub sees a disconnect and not a glitch. Then it disables the USB
   controller and the PLL.
5. It jumps to byte address 0x7000 (word 0x3800), the start of the factory
   DFU boot section ([hardware](hardware.md#bootloader)).

The bootloader enumerates as 03eb:2ff0.

### Guarded boot

On every start, if the device has not received SET_CONFIGURATION within
`enumeration_guard_ms` (20 s), the firmware runs steps 3-5 above and enters
the bootloader. Only SET_CONFIGURATION with a nonzero configuration value
disarms the guard, and it stays disarmed until the next start. A firmware that cannot enumerate therefore always leaves an
open path for reflashing. The bound covers a host that enumerates late (for
example during its own boot). If the guard fires there, the tool sees the
bootloader and can start the application ([tool](tool.md)).

### Boot-loop guard

A counter in memory that start-up does not clear counts consecutive
watchdog resets (MCUSR WDRF) that came before the first completed bulk
command. When it reaches `bootloop_limit` (2), the firmware sets it to 0
and then enters the bootloader as above, so a bootloader that itself
starts through a watchdog reset cannot loop. A completed bulk command, or
any reset that is not a watchdog reset, clears it. The record carries a
magic byte and a check byte; a record that fails either counts as 0. A
requested reboot marks the record so that its own watchdog reset is not
counted.

### Reboot

reboot completes its status stage, releases every output and lets the
watchdog reset the device at its shortest period (Table 10-3, WDP = 0:
32 ms). The running watchdog of `usb.timing.watchdog_ms` (64 ms) is
WDP = 1; on this part the reset comes at the second time-out, which is
the table's reset column. The application restarts
and re-enumerates, and the boot-loop counter is not advanced.
