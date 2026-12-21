# Clean-room process

xumer is Apache-2.0. OpenCBM and the xum1541 firmware are GPL. To keep their
expression out of xumer, the work is split between two sides that share
only this repository's specification.

## Roles

| Side | Reads | Writes |
|---|---|---|
| specification | anything, including OpenCBM, xum1541 and the fork | facts and requirements in its own words, under `docs/spec/` and `spec/xumer.toml`. Never code |
| implementation | only the allowed sources below | firmware, host package, tools, tests |

Rules:

1. The specification states behaviour, interfaces and numbers with their
   derivations. It does not copy upstream code, comments, identifiers, file
   layout, command numbering or USB request layout. xumer's wire protocol is
   newly designed.
2. Where the specification side is unsure whether something is a fact or
   upstream expression, it records the question in
   [notes](spec/notes.md) instead of deciding silently.
3. The implementer asks questions through issues or PR comments on this
   repository. Answers go into the specification, not into private
   messages.
4. Each side keeps a reading record (below). A source added later is
   recorded before it is read.
5. Code review of implementation PRs checks against the specification
   only.

## Specification side: reading record

The specification side as a whole has read OpenCBM, the xum1541 firmware and
the anarkiwi/OpenCBM fork.

The agent that drafted this version read only:

- nybulah (Apache-2.0, the user's own), branch `stack-drives`:
  `drive/*.s` and `drive/*.inc` (in particular `proto_s1.inc`,
  `proto_x.inc`, `proto_xb.inc`, `proto_srq.inc`, `burst.inc`,
  `monitor.s`, `stream.s`, `mfmstream.s`), `nybulah/simx.py`,
  `nybulah/simsrq.py`, `nybulah/stream.py`, `docs/protocol.md`,
  `docs/hardware.md`, and `scratch/bootloader/report.md` (a report that
  cites OpenCBM; only its datasheet-level facts, the board pin map and the
  hardware round-trip result were used);
- the ATmega32U2 datasheet (Atmel doc 7799) and the Atmel USB DFU
  bootloader document (doc 7618);
- Commodore IEC bus behaviour and timing as public facts;
- vagrant-moses `roms.py` (structure of its ROM table only).

It did not read OpenCBM, xum1541, the fork (`scratch/opencbm-ro`,
`scratch/fork-files`) or `nybulah/opencbm.py`.

The agent that revised it (stream framing, fact checks, budgets, CI) read
only:

- nybulah, branch `stack-drives`: `drive/stream.s`, `drive/mfmstream.s`
  (first 200 lines), `drive/mfm.inc`, the headers of `drive/track.s`,
  `drive/sense.s` and `drive/proto_x.inc`, `drive/Makefile`, and
  `nybulah/stream.py`; search hits in `nybulah/simsrq.py` and
  `drive/monitor.s`. A search for write-protect symbols also showed single
  lines of `nybulah/r1581.py`, `disk1581.py`, `nibbler.py`,
  `vicebench.py` and `jitcache.py`; nothing from them was used;
- the ATmega32U2 datasheet (doc 7799);
- public documents: the USB 2.0 specification (§7.1.7, Table 7-13,
  §9.2.6), the C64 Programmer's Reference Guide serial bus timing pages
  (chapter 6, pages 364-365), the 1541 memory map at sta.c64.org, pages of
  the 1541 and 1571 service manuals and the 1581 service manual, and
  pid.codes' pages on VID 1209 and its test PID;
- the pysayme package (to configure it).

It did not read OpenCBM, xum1541, the fork, `nybulah/opencbm.py` or
nybulah's `docs/protocol.md`.

The agent that made the latest-transport-only revision (handshake and
2 MHz XB removed, implementer questions 35-50 answered, stage 0 results
and the guard steps recorded) read only:

- this repository at main 839a6fe: `docs/`, `spec/xumer.toml`,
  `tools/speccheck.py`, `tools/gen_spec.py`, the `Dockerfile`, the CI
  workflow, and the implementation files needed to keep CI green and to
  check the questions' wording (`firmware/Makefile`,
  `firmware/test/test_command.c`, `xumer/errors.py`, `xumer/adapter.py`,
  `xumer/verify.py`, test files by search);
- nybulah, branch `stack-drives`: the file list of `drive/` and
  `drive/Makefile` (which monitors are built for which drive);
- the ATmega32U2 datasheet (doc 7799): §23.8.10 and Table 23-6 (serial
  number), §10.5 and Tables 10-1 and 10-3 (watchdog);
- the stage 0 hardware results reported by the user.

It did not read OpenCBM, xum1541, the fork or `nybulah/opencbm.py`. To keep
CI green after the toml change it regenerated `firmware/gen/xumer_spec.h`
and `xumer/spec.py` with `tools/gen_spec.py`, and replaced the list of op
numbers in `firmware/test/test_command.c` with the toml's new numbers; it
wrote no other implementation code.

The agent that wrote [drivecode](spec/drivecode.md) (stage 3 drive code)
read only:

- this repository at main a1e3177: `docs/`, `tools/speccheck.py`, the
  `Dockerfile`, and by search the names of `xumer/dos.py`'s memory helpers;
- nybulah at main d2bf401 (0.2.0): `drive/monitor.s`, `drive/burst.inc`,
  `drive/proto_xb.inc`, `drive/proto_srq.inc`, the head of
  `drive/proto_x.inc`, `drive/stream.s`, the head and prep of
  `drive/track.s`, the header, entry and exit of `drive/mfmstream.s`, the
  header of `drive/mfm.s`, `drive/wdtest.inc`, `drive/Makefile` and the
  linker configs; `nybulah/monitor.py`, `nybulah/link.py`,
  `nybulah/fastx.py`, `nybulah/stream.py`, `nybulah/mfmstream.py`,
  `nybulah/r1581.py` (to the stream), `nybulah/nibbler.py`,
  `nybulah/bench.py`, `nybulah/tool.py`, `nybulah/cli.py`, `recover` in
  `nybulah/bus.py`; the session, burst X and SRQ sections of nybulah's
  `docs/protocol.md`; and, in `nybulah/opencbm.py`, the four wrappers
  `upload`, `download`, `command` and `status` (to learn that nybulah's
  upload delegates its chunking). It also wrote `nybulah drivecode`
  (nybulah/dcexport.py).

It did not read OpenCBM, xum1541 or the fork.

For the [IEC interface analysis](spec/drive-interface.md), the specification
side read Commodore circuit diagrams and 1571 gate-array pin assignments,
the local JiffyDOS ROMs, sessionA loopbacks and the vagrant-moses 0.45.0
drive interface and timing tests.

## Implementation side

### Allowed sources

- this specification (`docs/spec/`, `spec/xumer.toml`, this file);
- the ATmega32U2 datasheet (Atmel doc 7799), including its instruction set
  summary;
- the Atmel USB DFU bootloader document (doc 7618);
- the ZoomFloppy pin facts as stated in [hardware](spec/hardware.md);
- LUFA's own documentation and source (MIT);
- the program files and manifest.json written by `nybulah drivecode`,
  loaded as data ([drivecode](spec/drivecode.md));
- nybulah's drive code (`drive/*.s`, `drive/*.inc`) and
  `nybulah/simx.py`, `nybulah/simsrq.py`, `nybulah/stream.py`.
  These files mention upstream constant and file names in comments. Treat
  those as pointers you do not follow, and take only the numbers and
  behaviour stated in the files themselves. `nybulah/stream.py` is allowed
  for the meaning of the drive's metadata bytes only. Its USB framing is
  superseded by [transports](spec/transports.md#framing-on-usb);
- vagrant-moses, for the drive ROM digests (`vagrant_moses.roms.DRIVE_ROMS`),
  the images modules for GCR, sector blocks and D64 images, and its emulated
  drives (`vagrant_moses.drive`) as a test bench, used directly;
- the USB 2.0 specification, the Commodore IEC bus as public facts
  (including the C64 Programmer's Reference Guide's serial bus timing
  table), the drives' public memory maps and service manuals,
  python-libusb1 and libusb documentation.

### Forbidden sources

- OpenCBM, in any version, including its xum1541 firmware, plugins,
  `xum1541cfg` and bundled dfu-programmer sources;
- the anarkiwi/OpenCBM fork, including `x.c`, `x_timing.h`, `xb_ready.h`,
  `misc/x_timing.py` and `misc/srq_timing_test.c`;
- `nybulah/opencbm.py`, nybulah's `docs/protocol.md` (it describes the
  upstream adapter side), and `scratch/bootloader/report.md`;
- any other xum1541-derived firmware.

Running dfu-programmer as a separate tool for restores is allowed. Reading
its source is not needed.

### Implementer reading record

| Date | Source | Version or commit | Purpose |
|---|---|---|---|
| 2026-12-18 | `docs/cleanroom.md`, `docs/spec/*.md`, `spec/xumer.toml` | xumer main 6d433f9 | the specification: stage 0 scope |
| 2026-12-18 | `tools/speccheck.py`, `tests/test_speccheck.py`, `Dockerfile`, `.github/` | xumer main 6d433f9 | the existing build and CI to extend |
| 2026-12-18 | Atmel USB DFU Bootloader Datasheet (doc 7618), from ww1.microchip.com | 7618C-AVR-07/08, PDF SHA-256 42cc7cc9...a676d0 | DFU requests, status, command frames for the flash flow |
| 2026-12-18 | ATmega8U2/16U2/32U2 datasheet (doc 7799), from ww1.microchip.com | 7799D-AVR-11/10, PDF SHA-256 182d44b3...a5d03a | signature row serial (§23.8.10), watchdog (§10, Tables 10-1 to 10-3), clock prescaler, MCUSR |
| 2026-12-18 | LUFA source: `LUFA/Version.h`, `Drivers/USB/Core/` (`USBTask.c`, `DeviceStandardReq.c`, `AVR8/USBController_AVR8.c`, `AVR8/USBInterrupt_AVR8.c`, endpoint and device headers), `Build/` | LUFA-210130, commit fa2cc3e1c3abab7c971506bd86ca4e28ecc7d288 (MIT) | polled device mode without the USB interrupt |
| 2026-12-18 | Alpine package index (`apk search`) for `gcc-avr`, `avr-libc`, `binutils-avr` | Alpine 3.23-3.25, edge | toolchain choice and pins |
| 2026-12-18 | PyPI version lists and `pysayme --help` | current | dependency pins |
| 2026-12-18 | GitHub tag list of abcminiuser/lufa | current | LUFA release pin |
| 2026-12-19 | `docs/cleanroom.md`, `docs/spec/*.md`, `spec/xumer.toml` | xumer main b14cd5e | the specification: stage 1 scope |
| 2026-12-19 | ATmega8U2/16U2/32U2 datasheet (doc 7799), as above | 7799D-AVR-11/10 | 16-bit Timer/Counter1 (TCNT1 access order, TOV1 timing, prescaler), USB device endpoint registers (UEINTX, UEDATX, RWAL, FIFOCON, TXINI), I/O ports (SBI and CBI), instruction set summary (clock counts) |
| 2026-12-19 | LUFA source: `Drivers/USB/Core/AVR8/Endpoint_AVR8.h`, `EndpointStream_AVR8.c` | LUFA-210130, commit fa2cc3e (MIT) | endpoint selection, bank hand-off and reset from the hardware layer |
| 2026-12-19 | avr-libc `<avr/io.h>` (`_SFR_IO_ADDR`, `_SFR_MEM_ADDR`), GNU as and ld manuals (sections, `--section-start`, `-Tdata`) | avr-libc 2.3.1, binutils 2.45.1 | the timed sections and the sniff line table's placement |
| 2026-12-19 | xumer's own stage 1 hardware session recording (`artifacts/hw/stage1-20261219T005459Z.session.jsonl`) | build 82c1b8e | the missing status after abort |
| 2026-12-19 | LUFA source: `Drivers/USB/Core/DeviceStandardReq.c` (`USB_Device_ClearSetFeature`), `AVR8/Endpoint_AVR8.h` (`Endpoint_ResetEndpoint`, `Endpoint_ResetDataToggle`) | LUFA-210130, commit fa2cc3e (MIT) | the device side of CLEAR_FEATURE(ENDPOINT_HALT) |
| 2026-12-19 | ATmega8U2/16U2/32U2 datasheet (doc 7799), as above | 7799D-AVR-11/10 | §21.3 endpoint reset (data toggle unchanged), §21.14 IN endpoint management, UECONX RSTDT |
| 2026-12-19 | python-libusb1 `USBDeviceHandle.clearHalt` | python-libusb1 3.4.0 | the host stack's clear-halt call |
| 2026-12-19 | `docs/spec/usb.md#claiming-after-enumeration`, `spec/xumer.toml` (`usb.timing.claim_retry_ms`, `claim_retry_poll_ms`) | xumer main e426d06 | claim retry on Busy |
| 2026-12-19 | `docs/cleanroom.md`, `docs/spec/*.md`, `spec/xumer.toml` | xumer main 8557d09 | the specification: stage 2 scope |
| 2026-12-19 | ATmega8U2/16U2/32U2 datasheet (doc 7799), as above | 7799D-AVR-11/10 | Timer/Counter1 at clk/1 and TOV1, PIND/PINC reads, instruction set summary (LDS, STS, SBIC, ST X+ clock counts) |
| 2026-12-19 | vagrant-moses 0.38.1 wheel from PyPI: `vagrant_moses/roms.py` (`Rom`, `DRIVE_ROMS`) and its METADATA | 0.38.1 | drive ROM digests for `drives()`; the licence metadata (notes 80) |
| 2026-12-19 | `docs/cleanroom.md`, `docs/spec/*.md`, `spec/xumer.toml` | xumer main 697cb84 | `[drive_roms]`, model identification, the held IEC role; vagrant-moses removed |
| 2026-12-19 | xumer's own stage 2 hardware recordings (`artifacts/hw/stage2/`: the stage 2 session, its record, an active trace of a status read) | build aa8ec62 | the absent-device `frame` and the M-R trailing CR (notes 93, 94) |
| 2026-12-19 | vagrant-moses 0.39.0 wheel from PyPI: `vagrant_moses/roms.py` (`Rom`, `DRIVE_ROMS`) | 0.39.0 | drive ROM digests for `drives()` |
| 2026-12-19 | `docs/spec/host-api.md#directory-listing` | xumer main c2b6ea0 | the fixed-layout directory parser |
| 2026-12-19 | xumer's own stage 2 recordings (`artifacts/hw/stage2/`: the 2.4 rerun session, `trace-dir8-1/2/3`) | build fbdcabe | the silent talker after a directory open (notes 96) |
| 2026-12-19 | `docs/spec/verification.md` stage 2 (branch spec-stage2-odd-disks, ac0a57f) | ac0a57f | steps 2.4, 2.5 and 2.12 on odd and protected disks |
| 2026-12-19 | Commodore DOS public facts: error channel format, power-on 73 messages, `$`, `#`, U1, M-R, M-W, M-E, D64 layout and error-info codes, 1541/1571/1581 header and directory sectors | public | the DOS helpers and the fake drive |
| 2026-12-19 | `docs/spec/transports.md`, `docs/spec/timing.md`, `docs/spec/host-api.md` (transports, FakeAdapter), `spec/xumer.toml` `[budgets]`, `[drive.xb]`, `[derived.xb.f16]` | xumer main a1e3177 | fast_open, fast_close and XB: timed loops, cycle checker rules, host XB class, fake model (notes 101-105) |
| 2026-12-19 | ATmega32U2 datasheet (doc 7799): instruction set summary, USB endpoint registers (UESTA0X NBUSYBK, UEINTX, UEDATX) | public | XB timed loops and bank readiness |
| 2026-12-19 | `docs/spec/transports.md#srq`, `docs/spec/timing.md` (SRQ derivations, loop tables), `spec/xumer.toml` `[drive.srq]`, `[derived.srq.*]` | xumer main e8a3b3d | srq_read and srq_write at 1 and 2 MHz: timed loops, checker rules, host Srq, fake model (note 106) |
| 2026-12-19 | `docs/spec/transports.md#srq-capture-stream`, `docs/spec/timing.md` (stream loop table, checker rows), `docs/spec/host-api.md` (transports, FakeAdapter), `spec/xumer.toml` `[stream]`, `[drive.stream]`, `[budgets]` stream and ATN values; ATmega32U2 datasheet UEINTX RWAL; python-libusb1 asynchronous transfer API | xumer main e8a3b3d; public | srq_stream: timed loop, unit tail and ATN stop, checker rules, `xumer.stream`, queued IN reads, fake model (notes 107-111) |
| 2026-12-19 | `docs/spec/drivecode.md`, `docs/spec/verification.md` stage 3, `docs/spec/timing.md#drive-bound-rates`; public facts about Commodore GCR (nybble codes, sector header and data block layout) | xumer main e8a3b3d; public | `xumer verify --stage 3`, the monitor session, stream content decoders, MonitorHub fake drive code (notes 112-115) |
| 2026-12-19 | xumer's own stage 2 records (`artifacts/hw/stage2/stage2-b0a474d27cf4-20261219T225313Z.jsonl`, `…225359Z.jsonl`); `docs/spec/verification.md` 2.1 and 2.3 (spec-2-1-wired-or); public facts about JiffyDOS detection on the IEC bus | build b0a474d; public | 2.1 start-held/end-released check, reset timeout naming its lines, 2.2 ROM candidates and UNTALK/UNLISTEN after failures (notes 116-119) |
| 2026-12-19 | `spec/xumer.toml`, `docs/spec/timing.md`, `docs/spec/iec.md`, `docs/spec/verification.md` (spec-reset-hold 79fcd8d) | xumer | reset hold 500 ms, stage recovery of hung drives, the ATN bit-gap bound (notes 119-121) |
| 2026-12-19 | xumer's own records `artifacts/hw/stage0-b62402d99fda-20261219T232029Z.jsonl`, `artifacts/hw/stage1-b62402d99fda-20261219T232209Z.jsonl`; `docs/spec/verification.md` 2.4 (spec-2-4-empty f2486b8) | build b62402d | 2.4 on blank disks, dfu-programmer enumeration wait and retry, reopening by serial after a reboot (notes 122-124) |
| 2026-12-19 | `docs/spec/verification.md` reset retries (spec-reset-retry 33a5b0c); xumer's own record `stage2-b62402d99fda-20261219T233541Z.jsonl` (vek-x) | xumer; build b62402d | reset retries in stages 2 and 3, the attempt count kept out of the toml (note 125) |
| 2026-12-20 | `docs/spec/verification.md` 2.12 (spec-2-12-unstable 924277e); public facts about CBM DOS B-P and U1 | xumer; public | 2.12 unstable sectors told from bus faults by two transfers of one buffer (note 126) |
| 2026-12-20 | `docs/spec/verification.md` stage 3 drive detection (spec-3-0-models be0bcf9); xumer's own record `stage2-b62402d99fda-20261220T010450Z.jsonl` | xumer; build b62402d | 3.0c after a reset by state, 2.12 records DOS codes (note 127) |
| 2026-12-20 | `docs/spec/host-api.md` read_memory/write_memory (spec-mr-pages 307cd7b) | xumer | memory chunks within one page (note 128) |
| 2026-12-20 | `docs/spec/usb.md`, `errors.md`, `transports.md`, `drivecode.md` (watchdog); xumer's own log `stage3-hang.log` | xumer; build b62402d | bounded srq_write, dropped OUT data of ended commands, host transfer bounds and resync (note 129) |
| 2026-12-20 | `docs/spec/tool.md` selftest step 4 (spec-reset-loopback c2257b2) | xumer | drives' RESET answer is not cross-talk; reset by state after the RESET loopback (note 130) |
| 2026-12-20 | vagrant-moses `images.gcr`, `images.sector`, `images.d64` | 0.45.0 | 1571 stream blocks, geometry, D64 error codes and serialization |
| 2026-12-20 | `docs/spec/host-api.md` record and replay, DOS helpers; vagrant-moses DRIVE_ROMS sizes | xumer; vagrant-moses (data) | incremental session files, short memory-op timeouts, talker recovery, events (note 131) |
| 2026-12-20 | xumer's own stage 2 session and log of the second 2.2 stall (`artifacts/hw/session-stage2-stall.jsonl`, `run-stage2-stall.log`); python-libusb1 3.4.0 transfer and event API (installed package) | build 5cf1e97 | iec_read bound proven in fake_hw, silent-adapter read on the libusb path, stall stacks, `trace --active mr` (note 132) |
| 2026-12-20 | vagrant-moses `drive.Drive`, `drive.Drives`, `roms.drive_rom` and its `docs/drives.md`; the drives' DOS ROMs and the bench's JiffyDOS ROMs run in it, never committed; a 1541 instruction trace (program counters and port B reads) located its first CLK poll after the ready | 0.45.0 (docs 0.46.0) | the step list on emulated drives sharing one bus (note 136) |
| 2026-12-20 | simavr 1.6 (Debian package) running xumer's own listener code (iec.c and the timed sections) against a scripted talker; vagrant-moses `drive.Drive` timing each drive talker's CLK edges in emulation | xumer; simavr 1.6; vagrant-moses 0.45.0 | the receive as one timed section, its edge latency against the drives' CLK release (note 138) |
| 2026-12-20 | ATmega8U2/16U2/32U2 datasheet (doc 7799), as above; xumer's own stage 3 session `artifacts/hw/session-stage3-238580a.jsonl` | 7799D-AVR-11/10; build 67a1ee6 | §21.14 IN endpoint management, §21.18.15 UEINTX bit 2 (KILLBK on an IN endpoint): the lost IN packets of 3.2 (note 144) |
| 2026-12-20 | vagrant-moses hostprog and drive APIs, nybulah simx.py and simsrq.py | 0.45.0, nybulah main | drive monitor execution on the emulated bus |
| 2026-12-20 | pyfixturecache usage and manifest format, vagrant-moses Drive and Drives interfaces, stock DOS digest table, nybulah drivecode release | pyfixturecache 0.1.0, vagrant-moses 0.45.0, nybulah 0.4.1 | content-addressed CI fixtures, bus snapshots and offline testing |
| 2026-12-20 | nybulah drive programs and exported manifest, simsrq.py, Xumer transports specification, vagrant-moses host programs and images | nybulah v0.4.1 and c8c4ae3, vagrant-moses 0.45.0 | emulated mixed-bus stream completion and stop |
| 2026-12-20 | Commodore 1541 reset circuit, 340503, 310420 and 252380 schematics, TI 7406 and LS14 characteristics, vagrant-moses drive reset, VIA/CIA port and clock scheduling | [drive interface sources](spec/drive-interface.md), vagrant-moses 0.45.0 | offline reset thresholds and drive suspension |
| 2026-12-21 | nybulah monitor exports, shared bus and SRQ programs, vagrant-moses drive clocks and host programs, Jennings scheduling | nybulah 5ee274f, vagrant-moses 0.52.2, Jennings 0.51.1 | mixed-drive capture tests and emulated burst start times |
