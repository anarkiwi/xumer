# Tool

`xumer` is the management CLI installed with the host package. Every
command takes `--serial S` (choose an adapter), `--json` (one JSON object
per result on stdout), `--record FILE` (record the USB session) and
`--timeout S`. Exit status 0 means success, 1 a failed check, and 2 a usage
or environment error (no adapter, no permission). Long steps show tqdm
progress on stderr with count and rate.

| Command | Does |
|---|---|
| `xumer identify` | identity block: protocol, firmware, image kind, build id, spec digest, board, serial, reset cause. Reports a 03eb:2ff0 bootloader if that is all there is |
| `xumer caps` | capability bits by name |
| `xumer flash HEX` | [flash](#flash) |
| `xumer flash --enter-only` | send enter_dfu and wait for 03eb:2ff0 |
| `xumer flash --start-only` | from 03eb:2ff0, start the application and re-identify |
| `xumer reset` | bus_reset with settle wait; `--hold-ms`, `--settle S`, `--no-settle` |
| `xumer reset --adapter` | abort (adapter reset, no USB reset); `--reboot` for a watchdog reboot |
| `xumer selftest` | [selftest](#selftest) |
| `xumer lines` | read the lines once; `--watch` prints each change (lines_wait for the opposite level of each line in turn, 20 ms slices) until interrupted; `--set`/`--release LINE` (raw) |
| `xumer trace --sniff S` | sniff for S seconds; writes records to `--out FILE` (`.npz`: records and decoded events) and prints a summary |
| `xumer trace --active -- OP ARGS` | run one IEC op (for example `status 8`, `dir 8`, `mr 10 0xF900 255` for one memory-read, `reset`) with the trace flag and print or save the events |
| `xumer verify --stage N` | run a hardware checklist stage ([verification](verification.md)) |
| `xumer udev` | [udev](#udev) |

## Flash

`xumer flash HEX` runs from end to end, with no manual step:

1. Check the hex: Intel HEX that fits 0x0000-0x6FFF, and an identify block
   template inside it (magic, board id). Read its build id and image kind.
2. If the application is running, identify it, then send enter_dfu. If
   only the bootloader is present, go on from it.
3. Wait for 03eb:2ff0 (`bootloader.dfu_wait_ms`, 30 s).
4. Over the Atmel DFU protocol (Atmel DFU bootloader document §4): erase
   the application area, blank-check, write the image, read it back and
   compare, with the details in
   [hardware](hardware.md#dfu-details-proven-on-hardware).
5. Start the application ("start application", jump to 0).
6. Wait for a device that matches the ID and product string
   (`bootloader.app_wait_ms`, 10 s; [usb](usb.md#identifying-the-device)),
   identify it, and require the build id and image kind of the hex. For
   the guard test kinds (`guard_no_disarm`, `guard_no_usb`) this step is
   replaced by the observation of [step 0.6b](verification.md#step-06b-guard-test-images-optional);
   `xumer flash` refuses those kinds unless `verify` runs it.

Every wait for a device rescans the bus and needs no udev
([usb](usb.md#discovery-without-udev)).

Each step reports its result. Any failure stops with the adapter left in
the bootloader, from which `xumer flash` or dfu-programmer can continue
([hardware](hardware.md#restore-to-the-previous-firmware)). `--dry-run`
does steps 1-2 without entering DFU.

## Selftest

Needs no drive. Drives may stay connected and powered. The board has no
pull-ups ([hardware](hardware.md#no-pull-ups-on-the-board)), so what can
be checked depends on whether a powered drive is on the bus. Steps, in an
order that leaves powered drives in their DOS idle state:

1. USB echo: sizes 0 to 4096 including every bank boundary (31, 32, 33,
   63, 64, 65 …), random data, compared. Rate reported.
2. Bus power: with all outputs released, read the lines for 1 s. If ATN,
   CLK and DATA read asserted throughout, report "bus unpowered: no
   pull-ups" and skip steps 3 and 4, each reported as skipped for that
   reason. This is not a failure.
3. Stuck lines: with all outputs released, every input must read released.
   A line held asserted longer than 1 s fails and is named.
4. Presence, then loopback per line. Presence: wait up to 0.1 s
   (lines_wait) for every input to read released, assert ATN and CLK
   together, and read the lines after 1 ms. DOS answers ATN with DATA and
   holds it while CLK is held, so DATA asserted means drives are present,
   which is reported and is not an error. Release ATN with CLK still held.
   The following lines_wait releases CLK on entry and waits up to 0.1 s
   for DATA released (DOS leaves ATN service). Before each
   line's loopback, wait up to 0.1 s for every input to read released; a
   busy bus fails the check and the report names the held lines. A timeout
   waiting for idle or DATA release during the presence probe also fails the check.
   CLK, DATA and SRQ
   first: assert the output, the input reads asserted, and no other input
   changes; release, and the input reads released within R
   (release_time). SRQ is pulsed at most 4 times so idle fast-serial drives
   do not take it as a byte. With drives present, hold CLK
   before asserting ATN, compare the inputs against that baseline, and
   release ATN, then use the same lines_wait as the presence probe. This
   checks ATN against SRQ and RESET. CLK is already asserted, so a
   one-way ATN-to-CLK fault requires a drive-free check. Use zero extra
   hold for the separate ATN release-time pulse so it ends before DOS
   can enter byte reception. Without drives, test ATN like CLK.
   RESET last, skipped with `--no-reset`. While RESET is
   asserted, drives may assert CLK or DATA as part of their reset; that is
   the drives, not cross-talk, so with drives present a change on CLK or
   DATA is reported as the drives' answer and not judged (found at stage 1:
   one run saw DATA during RESET, the next none). A change on ATN or SRQ is
   still cross-talk. The RESET loopback is followed by a reset by state
   ([iec](iec.md#reset-by-state)) when drives are present.
5. Timer: a sniff of 10 s on the idle bus. TIME records are compared with
   the host clock and must agree within 200 ppm. Fit device time against
   the host arrival times of IN reads ending in TIME. Report the fitted
   slope minus one in ppm. This needs no pull-ups.
6. Report: bus powered or unpowered, the five line levels read in step 2,
   and, when powered, per-line release time, stuck lines, cross-talk and
   drives seen; clock error.

Exit status 0 when every step that ran passed, whether or not the bus was
powered. `--require-powered` makes "bus unpowered" a failure (exit 1);
stage 2 uses it.

## udev

`xumer udev` prints a rule file and, with `--install` (root), writes
`/etc/udev/rules.d/60-xumer.rules` and reloads udev. It grants the
logged-in user (`TAG+="uaccess"`) and group `plugdev` access to:

- 1209:0001 with the product string `xumer ZoomFloppy` only, so the rule
  does not open other devices that use the same testing ID (the rule is
  generated from the toml);
- the DFU bootloader 03eb:2ff0, needed by `flash`.

### Incomplete active traces

If USB times out during an active capture, the command fails and the timing
report marks the capture incomplete. The NPZ file contains complete records
and decoded events received before the timeout, with `incomplete_N` set
for that operation. An empty array means no complete records were available.
The USB session preserves any partial input as hex in the timeout record's
`partial` field, including bytes short of a complete record.
