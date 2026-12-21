# Verification

## Without hardware

| Check | What it proves | Where |
|---|---|---|
| spec check | `tools/speccheck.py`: the toml parses, every constant named in docs/spec is a key with the value given there, `[derived.*]` match the formulas in [timing](timing.md), and the layout rules hold. Runs now, in Docker, on every PR | CI |
| spec generator | generated firmware header and host constants are current | build, CI |
| cycle checker | every timed section meets its constraints in the linked ELF | firmware build, CI |
| image size | the application fits 0x0000-0x6FFF. The minimal image and the two guard test images ([0.6b](#step-06b-guard-test-images-optional)) are built alongside the full one | firmware build |
| firmware unit tests | the portable C modules (command parsing, framing, status, stream unit packing, trace record packing) compiled for the host and tested there | CI |
| host tests | API, framing, errors, safety refusals, record and replay, stream and trace parsing, against `FakeAdapter`; flash flow against the fake bootloader | CI |
| ROM and transport emulation | [Offline tests](../build.md#offline-emulation) run selftest with shared DOS peers, native XB and SRQ monitors, media decoding and stream-stop recovery | CI with stock ROMs, optional local JiffyDOS |
| replay tests | recorded hardware sessions (from the stages below) replay without mismatch | CI |
| lint | black, pylint (no unused imports or variables), pysayme in behaviour mode; clang-format (LLVM style) for C | CI |
| coverage | host package > 85 % line coverage, firmware portable modules > 85 %. Tests assert behaviour, never only that code ran | CI |

## Hardware checklist

`xumer verify --stage N` runs each stage on the hardware host with no
manual step. Each run writes a JSON lines record (step, result, measured
values, firmware build id) to a gitignored `artifacts/` directory and a
recorded USB session for replay tests. A failed step's values hold its
error and type, plus any results it measured before it failed, in full:
a failed selftest keeps every check's result, and its error names the
failed checks. A stage requires a passing record of
the stage before it for the same build id. A stage recovers hung drives on
its own: before its first bus step, and after any step that fails, it reads
the lines, and if CLK, DATA or ATN is held while the adapter's outputs are
released it resets the bus and records the held lines and the reset's
result. Every bus reset a stage makes, its own and 2.1's included, is
made by state ([iec](iec.md#reset-by-state)): a boot that does not start
(CLK still held 500 ms after RESET is released) is reset again, up to ten
attempts in all, and each failed attempt is recorded with the lines it left
held. The step's own result stands. Restore at any point:
[hardware](hardware.md#restore-to-the-previous-firmware).

### Stage 0: DFU round trip with the minimal image

The minimal image enumerates, answers identify (caps = `dfu_entry` only,
image kind minimal) and enters DFU, and does nothing else: its bulk
endpoints answer every command with `not_supported`, and it never touches
an IEC pin. It must pass this stage before any image with bus code is
flashed.

Inputs to `xumer verify --stage 0`: the v14 hex, the v14 tools to
inventory, a command that puts v14 into DFU, and a command that exits 0
when v14's tools see the adapter. If step 0.2 starts with the adapter not
on v14, it first restores v14 with dfu-programmer, as in 0.5.

**Guard requirement.** Before any image with bus code is flashed, the
enumeration guard ([usb](usb.md#guarded-boot)) must have been proven on
the adapter, by step 0.6 or, on a host without root, by step 0.6b. The
guard is the only way back to the bootloader for an image that cannot
enumerate, other than the untested HWB path
([hardware](hardware.md#derived-untested-documentation-only)).

| Step | Pass when |
|---|---|
| 0.1 inventory | the v14 hex and its tools are present on the host; their SHA-256 is recorded |
| 0.2 enter DFU from v14 | the installed v14 tools put the adapter into the bootloader; 03eb:2ff0 within 30 s |
| 0.3 flash minimal | `xumer flash minimal.hex` from the bootloader: erase, write, read-back compare, start; 1209:0001 within 10 s; identify shows the hex's build id, image kind minimal, caps `dfu_entry` |
| 0.4 round trip × 3 | `xumer flash --enter-only` gives 03eb:2ff0 within 10 s; `xumer flash --start-only` gives 1209:0001 and the same build id |
| 0.5 restore rehearsal | from minimal: enter DFU with xumer, then dfu-programmer erase, flash v14, start (judged by enumeration, [hardware](hardware.md#restore-to-the-previous-firmware)); v14 enumerates and its tools see it; then back to minimal through 0.2 and 0.3 |
| 0.6 guarded boot | needs root (a privileged container is fine); see [below](#step-06-guarded-boot). Guard hold: after the reboot the adapter's hub port is held disabled for `enumeration_guard_ms` + `enumeration_guard_slack_ms` (together 25 s) and then enabled; 03eb:2ff0 appears and 1209:0001 does not. Control hold: the same with `enumeration_guard_control_ms` (10 s); 1209:0001 appears with the same build id. Then `--start-only` back to the application. Without root: recorded as skipped, and 0.6b is required instead |

#### Step 0.6: guarded boot

The test keeps the host from configuring the adapter by disabling the
adapter's own port on its hub, so nothing else on the host is touched:

1. Find the adapter's hub and port in sysfs (the device's path
   `<hub>-<port>`, with the port's control at
   `/sys/bus/usb/devices/<hub>:1.0/<hub>-port<port>/disable`).
2. `xumer reset --adapter --reboot`, and at once write 1 to the port's
   `disable`. The adapter restarts with no host to configure it, so the
   guard is armed and not disarmed.
3. Hold for `enumeration_guard_ms` + `enumeration_guard_slack_ms`
   (25 s), write 0 to `disable`, and wait for a device
   (`bootloader.dfu_wait_ms`). Pass: 03eb:2ff0, and 1209:0001 never seen.
4. `xumer flash --start-only`; the application comes back with the same
   build id.
5. Control: repeat 2 and 3 with a hold of `enumeration_guard_control_ms`
   (10 s), shorter than the guard. Pass: 1209:0001 with the same build
   id, and no 03eb:2ff0. This shows that the bootloader in step 3 came
   from the guard's time-out and not from disabling the port.

The port is enabled again on every exit path, including failures.

#### Step 0.6b: guard test images (optional)

For a host without root. Not needed once 0.6 has passed. Two images are
built from the minimal image's source, each with one build-time switch
that the full image build never sets; their identify blocks carry their
own image kinds, so no tool can take either for a usable image:

| Image | `image_kind` | Differs from minimal |
|---|---|---|
| guard no-disarm | `guard_no_disarm` (2) | enumerates and answers as the minimal image, but SET_CONFIGURATION does not disarm the guard |
| guard no-USB | `guard_no_usb` (3) | never initialises the USB controller or attaches; it only waits for the guard |

Run in this order; each part needs only the ordinary udev access:

1. Flash guard no-disarm (steps 1-5 of [flash](tool.md#flash)). Pass:
   1209:0001 appears and identifies with image kind `guard_no_disarm`, then
   leaves, and 03eb:2ff0 appears between `enumeration_guard_ms` and
   `enumeration_guard_ms` + `enumeration_guard_slack_ms` (20-25 s) after
   the start request. If the guard does not fire, the image still answers
   enter_dfu, so this part cannot lose the adapter.
2. Only after part 1 passed: flash guard no-USB. Pass: 1209:0001 never
   appears, and 03eb:2ff0 appears in the same window. This proves the path
   that matters, an image that never enumerates. Its only risk, the guard
   failing without USB, is narrowed by part 1, which runs the same timer
   and bootloader jump.
3. Flash the minimal image again (0.3).

### Stage 0 results

Run on the user's adapter with xumer main 839a6fe.

| Step | Result | Observed |
|---|---|---|
| 0.1 inventory | passed | |
| 0.2 enter DFU from v14 | passed | |
| 0.3 flash minimal | passed | 5632 bytes verified; identify: protocol 0.1, firmware 0.1.0, image kind minimal, caps `dfu_entry` |
| 0.4 round trip × 3 | passed | 3 round trips, about 1.8 s each |
| 0.5 restore rehearsal | passed | v14 restored with dfu-programmer and seen by its own tool, then back to minimal |
| 0.6 guarded boot | passed | run as root in a privileged container with the port-disable method: port held 25 s gave 03eb:2ff0; held 10 s (control) gave 1209:0001 |

The guard requirement is met by 0.6; 0.6b was not needed. Rerun with
`xumer verify --stage 0` for build a86c787 (main e0a3d4e): 0.1-0.6 passed.

### Stage 1: identify, selftest, lines (full image)

For step 1.1a, disconnect IEC or leave all connected drives powered off.
The test checks the adapter's output flags. The bus levels alone cannot
distinguish an unplugged cable from connected, unpowered drives. Use
`--drives-off` to record the latter setup and require the no-pull-ups
pattern before exercising the outputs. Keep those drives off throughout
stage 1. The board has no pull-ups
([hardware](hardware.md#no-pull-ups-on-the-board)), so steps marked
"powered drive" need at least one powered drive on the bus. Without one
they are recorded as skipped with the reason "bus unpowered: no pull-ups",
which does not fail the stage; stage 2 runs them unconditionally.

| Step | Pass when |
|---|---|
| 1.1 flash full image | as 0.3; identify shows image kind full and every capability bit of the build |
| 1.1a outputs released | run before any drive is powered. The adapter's outputs byte from `lines` reads 0: right after 1.1's start, before any other command; after `xumer reset --adapter --reboot`; after a lines_wait that times out; after an abort of a lines_wait; after a request answered with `bad_request`; and after lines_set asserting every line followed by abort. A nonzero byte at any point fails the stage, and no drive is powered until 1.1a passes |
| 1.2 DFU round trip | as 0.4 with the full image |
| 1.3 selftest | `xumer selftest` exits 0 ([tool](tool.md#selftest)). Without a powered drive it reports "bus unpowered: no pull-ups" and runs only the checks that need no pull-ups |
| 1.4 lines | with all outputs released, `xumer lines` reads the five lines. Without a powered drive: ATN, CLK and DATA read asserted, and SRQ and RESET are recorded. With one: every line reads released |
| 1.5 loopback (powered drive) | selftest's loopback and release times: every line asserts, releases, and reads released within R |
| 1.6 sniff idle | 10 s sniff: TIME records continuous, no EDGE unless a drive boots, END duration |
| 1.7 abort | abort during a lines_wait with a long timeout, waiting for a value the bus does not show at the start (from a lines read), returns state 1 within 25 ms; the next echo succeeds |
| 1.8 reboot and boot-loop | reboot re-enumerates with the same build id; the boot-loop counter is not advanced |

### Stage 1 results

Run with `xumer verify --stage 1`, build a86c787 (main e0a3d4e), no drive
connected.

| Step | Result | Observed |
|---|---|---|
| 1.0 stage 0 record | passed | same build id |
| 1.1 flash full image | passed | 9152 bytes; caps dfu_entry, echo, bus_reset, raw, trace_sniff, release_time |
| 1.1a outputs released | passed | outputs byte 0 at all six points |
| 1.2 DFU round trip × 3 | passed | |
| 1.3 selftest | passed | echo at 385 sizes; bus unpowered: stuck lines and loopback skipped |
| 1.4 lines | passed | all five lines read asserted (no pull-ups), outputs 0 |
| 1.5 loopback | skipped | bus unpowered: no pull-ups |
| 1.6 sniff idle | passed | 10 s, TIME records continuous, END duration |
| 1.7 abort | passed | |
| 1.8 reboot and boot-loop | passed | WDRF in both reset causes |

Found on hardware and fixed before this run: dfu-programmer `start` and
the v14 bootloader entry exit 1 when they work
([hardware](hardware.md#restore-to-the-previous-firmware)); a raw
CLEAR_FEATURE does not reset the host's data toggle (notes item 71); fwupd
briefly claims a new DFU interface ([usb](usb.md#claiming-after-enumeration)).

### Stage 2: IEC with drives

Drives at their usual addresses (for example 1571 on 8, 1581 on 9,
1541-II on 10), each powered, with a readable DOS disk. Every stage 2 and
3 step needs the drives' pull-ups; the stage refuses to start, and fails,
when the bus reads unpowered.

| Step | Pass when |
|---|---|
| 2.1 bus reset | `xumer reset` completes by state ([iec](iec.md#reset-by-state)) within ten attempts (each failed one recorded), CLK released within 500 ms and both lines within 30 s of the release of RESET; a sniff started just after a no-settle reset starts with CLK or DATA held and ends with both released. The lines are a wired OR, so with several drives the sniff may show a single release, when the slowest drive finishes booting (found at stage 3 setup: three drives gave one edge) |
| 2.2 drives | `drives()` finds every drive and gives each a model, from a `DRIVE_ROMS` match (model from the ROM name, dos1541 → 1541) or else its 73 text. A ROM with no match is recorded with its SHA-256 (not a failure); no model at all is |
| 2.3 status | after reset, each status is the drive's 73 power-up message. A reset that does not settle fails with the lines it was waiting on |
| 2.4 directory and file | directory parses; PRG entries are tried in listing order, skipping names that DOS would read as options or patterns (`,` `:` `*` `?` `=`, a leading `@`) and names the safety rules refuse, until one reads at least 1 byte; a second read of it is identical. Entries that fail are recorded with their DOS status. Listed block counts are recorded, not compared: a listing can show any count (found at stage 2: a 2-block file listed as 664 blocks). Fails only when PRG entries are listed and none reads. A disk that lists no PRG entry (a freshly formatted disk) passes on its directory alone, with the file read recorded as not run (found at stage 3 setup: three blank disks) |
| 2.5 sector | `read_sector(18, 0)` (1581 uses track 40 sector 0) matches the directory's header name and id; the names are compared with trailing padding (0xA0 and 0x20) removed from both, since a disk may pad its name with either (found at stage 2: a name padded with 0x20). Names and ids are compared and recorded as bytes (hex in the record), never decoded as text; a header sector that cannot be read is recorded with its status and fails |
| 2.6 memory | `read_memory` of 0xFFFA-0xFFFF matches the identified ROM; write_memory and read_memory round trip in drive RAM, then restored; I/O reads are refused without `allow_io` |
| 2.7 execute | `upload_and_run` of a single RTS returns, and status still reads |
| 2.8 safety | every refused command in [host-api](host-api.md#safety) raises `SafetyRefused`, and the recorded session shows no bulk command for it |
| 2.9 write protect | `write_protected()` returns a value for each drive (reported, not asserted). The record names the register and bit read, so a 1581 result can be compared with its disk's tab |
| 2.10 IEC timing | an active trace of a status read shows every bit cell and handshake within [iec](iec.md#adapter-obligations), checked from the records |
| 2.11 loopback and release times | selftest without "bus unpowered", and release_time on every line ≤ R with all drives powered |
| 2.12 read_d64 | a 1541 or 1571 disk image is read twice. Sectors without an error are identical in both reads; sectors with an error (20-29) are recorded with both reads' codes, and their data is not compared. An error-free sector whose data differs between the reads is checked for where the difference comes from: its block is read into a drive buffer once more and that buffer is transferred twice over the bus without touching the disk. If the two transfers match, the bus is sound and the sector is unstable on the disk; it is recorded with its differing byte positions and not compared. If they differ, the step fails (found at stage 3 setup: a blank 1571 disk whose sector 5/14 returned 6 different contents in 20 reads, 2 of them with error 23; the 1541 format's XOR data checksum passes some multi-byte changes). A status above 29 fails the step. Run it on a plain DOS disk where one is available; copy-protected disks are expected to show error sectors |

### Stage 2 results

Run with `xumer verify --stage 2`, firmware build fbdcabe (host main
6d81ee7), one 1571 with a JiffyDOS 6.0 ROM on device 8 and a commercial
disk with a trick directory.

| Step | Result | Observed |
|---|---|---|
| 2.0, 2.0a | passed | stage 1 record of the same build; bus powered |
| 2.1 bus reset | passed | settles in 0.67 s; boot releases in the sniff |
| 2.2 drives | passed | device 8, ROM not in `DRIVE_ROMS` (recorded by SHA-256), model 1571 from the 73 text |
| 2.3 status | passed | `73, JIFFYDOS 6.0 1571,00,00` |
| 2.4 directory and file | passed | the first PRG reads 354 bytes twice identically; listed as 664 blocks |
| 2.5 sector | passed | 18/0 name and id match the listing (name padded with 0x20) |
| 2.6 memory, 2.7 execute | passed | |
| 2.8 safety | passed | 20 refusals, no bulk command for any |
| 2.9 write protect | passed | not protected (0x1C00 bit 4) |
| 2.10 IEC timing | passed | every rule within [iec] |
| 2.11 loopback and release times | passed | 0.375 µs release on every line |
| 2.12 read_d64 | passed | 683 sectors clean in both reads |

Found on hardware and fixed before this run: an absent device's primary
was acknowledged by the present drive, so the next byte reported `frame`
instead of `no_device`; M-R replies end with a CR with EOI that must be
drained; the directory listing needs its fixed layout
([host-api](host-api.md#directory-listing)); a listed block count is not
the file's size; a header name may be padded with 0x20; and a read that
fails before its first byte is explained by reading the error channel
(the drive had reported `74, DRIVE NOT READY`).

### Stage 3: transports per drive model

Drive code comes from a nybulah build (`--drive-code DIR`, written by
`nybulah drivecode --out DIR`): its XB monitor for the 1541, its SRQ
monitors for the 1571 and 1581, the 1571 clock switch, and its stream
programs with their helpers. [drivecode](drivecode.md) gives the
manifest, how each program is loaded and started, the monitor commands
and block check, and how each stream is run and ended. Before its first transport step a stage 3 run finds the drives as 2.2
does, after a reset by state ([iec](iec.md#reset-by-state)), so a drive
whose ROM matches no `DRIVE_ROMS` entry still takes its model from its 73
power-up message (found at stage 3: three JiffyDOS drives read `00, OK`
without a reset and had no model). Each transport is verified only on the drives it serves
([transports](transports.md#one-transport-per-drive)): no XB step on the
1571 or 1581, and no SRQ or stream step on the 1541.

| Step | Pass when |
|---|---|
| 3.1 XB (1541) | 100 blocks of 8 KiB each way: no check mismatch; rate ≥ 0.8 × drive-bound ([timing](timing.md#drive-bound-rates)); every length 1-4096 across bank boundaries once |
| 3.2 SRQ (1571 at 1 and 2 MHz, 1581) | as 3.1; UNLISTEN after the session; DOS idle drives still answer status |
| 3.3 stream (1571 at 2 MHz) | one-revolution and five-revolution streams of a DOS track: terminal status done, terminal counts match the decode, drive end done, START first, INDEX count = revolutions + 1 ([drivecode](drivecode.md#1571-stream)), data between sync marks parses as GCR sectors that match `read_sector`. The record keeps the drive's state, read before the streams and after each close: VIA1 and VIA2 except the registers whose read clears an interrupt flag, the CIA except its ICR, zero page 0x00-0x5F and 0x02AC |
| 3.4 stream (1581) | a Read Address list ([drivecode](drivecode.md#1581-stream)): done/done, records frame their data |
| 3.5 stream stop | stop draining mid-stream: terminal status overrun; the drive returns to DOS and answers status; if a second adapter is attached, its sniff shows ATN held for 8624 µs to 29 624 µs |
| 3.6 timeouts | a transfer with the drive code not running ends with `timeout` and lines released; the drive is still in DOS |

For stage 3 the monitor timeout is 2 s. Use 0xC000 for the W/R pair
and compare the first R against M-R after leaving the monitor. Sweep
lengths 1–4096 at offset (7 × length) mod 64, odd lengths R and even
lengths W. Time the complete command. Read the 1571 on track 18 side 0
after DOS positions the head by reading sector 0. Compare all sectors
with DOS reads. Allow 0.5 s for spin-up. The 1581 requests ten IDs
with tmo 20. For 3.5 pause for 0.1 s after the first 4096 bytes.
Without a second adapter record the ATN hold as unobserved.

## Build and CI

- **Toolchain**: a current avr-gcc and avr-libc release, pinned by version
  and checksum, built or fetched in a cached stage of a multistage
  Dockerfile. LUFA is the current release, pinned by tag and commit.
  Timing never depends on compiler output ([timing](timing.md)).
- **Docker stages**: toolchain → LUFA → firmware build (hex, minimal hex,
  generated headers, cycle checker report) → host test image. Build
  caches live in a gitignored directory of the repo. CI uses the registry
  or GitHub cache for layers.
- **CI** (GitHub Actions, on every PR): spec generator check, firmware
  build, cycle checker, firmware unit tests, host tests with xdist,
  coverage gate, lint. Dependabot watches pip, GitHub Actions and Docker
  base images.
- **Tags** (`vX.Y.Z`) mark builds that passed the hardware stages. CI
  keeps the full and minimal hex, `spec/xumer.toml`, the cycle checker
  report and SHA256SUMS as build artifacts of the tag. xumer is not
  distributed as a product: its USB ID is not allocated
  ([usb](usb.md#the-id-is-not-allocated)).

## Xumer 0.1.0 hardware verification

The host and both firmware images used commit
`53b727727f38d1d484c57941e8060647c47d688b` on a ZoomFloppy.
The full image SHA-256 was
`a332fcb9e2af5a03a37c08494c250756c98ffa901fc9adaa2f76a975ba3b368f`
and the minimal image SHA-256 was
`ae9d8151a2f1a3a4ca43c51c9cd089a20c78fb2c27f09d0a0be830841c8dae2c`.

| Unit | Drive with expansion RAM | JiffyDOS | ROM SHA-256 |
|---|---|---|---|
| 8 | 1571 | 6.0 | `4c0277542ec3d4cc93ece8a5c5dcc2a3fedafd3521a3be06f5d2d9ffbde85355` |
| 9 | 1581 | 6.0 | `ed5fd5b75b204c7134b6294584b80cd2b68611393549f68d0b21c5b9d1818525` |
| 10 | 1541-II | 5.0 | `d4e5033a856fbbe5995443b6692f745a12495d42366757699d8b9fb135a51b96` |

| Stage | Result and scope |
|---|---|
| 0 | Recovery, minimal image verification and guarded boot passed. |
| 1 | Full image, echo, timer, abort and reboot passed with drives off. Checks requiring pull-ups ran in stage 2. |
| 2 | Powered IEC, drive identification, directory and header reads, RAM, execution, safety, timing and loopback passed. The disks listed no PRG files. Two D64 reads on unit 8 had seven repeatable sector errors and one unstable sector at track 5 sector 14. |
| 3 | XB on unit 10, SRQ on units 8 and 9, 1571 track 18, 1581 sector IDs, stream stop and timeout recovery passed with the drive programs from nybulah PR 110. |

Stage 2 spanned multiple sessions after boot timeouts with CLK and DATA
held. The continuation verified steps 2.0 through 2.2 by replaying the
original USB recording, then ran 2.3 through 2.12 live. The verifier used
a local wrapper limiting settled resets to three attempts with three seconds
between retries. Stage 3 needed one retry. The intermittent startup failure
remains unexplained. No disk writes were tested.
