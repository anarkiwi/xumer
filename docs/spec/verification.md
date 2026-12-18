# Verification

## Without hardware

| Check | What it proves | Where |
|---|---|---|
| spec check | `tools/speccheck.py`: the toml parses, every constant named in docs/spec is a key with the value given there, `[derived.*]` match the formulas in [timing](timing.md), and the layout rules hold. Runs now, in Docker, on every PR | CI |
| spec generator | generated firmware header and host constants are current | build, CI |
| cycle checker | every timed section meets its constraints in the linked ELF | firmware build, CI |
| image size | the application fits 0x0000-0x6FFF. A minimal image is built alongside the full one | firmware build |
| firmware unit tests | the portable C modules (command parsing, framing, status, stream unit packing, trace record packing) compiled for the host and tested there | CI |
| host tests | API, framing, errors, safety refusals, record and replay, stream and trace parsing, against `FakeAdapter`; flash flow against the fake bootloader | CI |
| replay tests | recorded hardware sessions (from the stages below) replay without mismatch | CI |
| lint | black, pylint (no unused imports or variables), pysayme in behaviour mode; clang-format (LLVM style) for C | CI |
| coverage | host package > 85 % line coverage, firmware portable modules > 85 %. Tests assert behaviour, never only that code ran | CI |

## Hardware checklist

`xumer verify --stage N` runs each stage on the hardware host with no
manual step. Each run writes a JSON lines record (step, result, measured
values, firmware build id) to a gitignored `artifacts/` directory and a
recorded USB session for replay tests. A stage requires a passing record of
the stage before it for the same build id. Restore at any point:
[hardware](hardware.md#restore-to-the-previous-firmware).

### Stage 0: DFU round trip with the minimal image

The minimal image enumerates, answers identify (caps = `dfu_entry` only,
image kind minimal) and enters DFU, and does nothing else: its bulk
endpoints answer every command with `not_supported`, and it never touches
an IEC pin. It must pass this stage before any image with bus code is
flashed.

| Step | Pass when |
|---|---|
| 0.1 inventory | the v14 hex and its tools are present on the host; their SHA-256 is recorded |
| 0.2 enter DFU from v14 | the installed v14 tools put the adapter into the bootloader; 03eb:2ff0 within 30 s |
| 0.3 flash minimal | `xumer flash minimal.hex` from the bootloader: erase, write, read-back compare, start; 1209:0001 within 10 s; identify shows the hex's build id, image kind minimal, caps `dfu_entry` |
| 0.4 round trip × 3 | `xumer flash --enter-only` gives 03eb:2ff0 within 10 s; `xumer flash --start-only` gives 1209:0001 and the same build id |
| 0.5 restore rehearsal | from minimal: enter DFU with xumer, then dfu-programmer erase, flash v14, start; v14 enumerates and its tools see it; then back to minimal through 0.2 and 0.3 |
| 0.6 guarded boot | if the host allows it (root, sysfs `authorized_default`): new devices on the adapter's bus left unauthorized, `xumer reset --adapter --reboot`; 03eb:2ff0 appears 20-25 s later; authorize it and `--start-only`. Otherwise recorded as skipped |

### Stage 1: identify, selftest, lines (full image)

Stage 1 runs with or without a powered drive. The board has no pull-ups
([hardware](hardware.md#no-pull-ups-on-the-board)), so steps marked
"powered drive" need at least one powered drive on the bus. Without one
they are recorded as skipped with the reason "bus unpowered: no pull-ups",
which does not fail the stage; stage 2 runs them unconditionally.

| Step | Pass when |
|---|---|
| 1.1 flash full image | as 0.3; identify shows image kind full and every capability bit of the build |
| 1.2 DFU round trip | as 0.4 with the full image |
| 1.3 selftest | `xumer selftest` exits 0 ([tool](tool.md#selftest)). Without a powered drive it reports "bus unpowered: no pull-ups" and runs only the checks that need no pull-ups |
| 1.4 lines | with all outputs released, `xumer lines` reads the five lines. Without a powered drive: ATN, CLK and DATA read asserted, and SRQ and RESET are recorded. With one: every line reads released |
| 1.5 loopback (powered drive) | selftest's loopback and release times: every line asserts, releases, and reads released within R |
| 1.6 sniff idle | 10 s sniff: TIME records continuous, no EDGE unless a drive boots, END duration |
| 1.7 abort | abort during a lines_wait with a long timeout, waiting for a value the bus does not show at the start (from a lines read), returns state 1 within 25 ms; the next echo succeeds |
| 1.8 reboot and boot-loop | reboot re-enumerates with the same build id; the boot-loop counter is not advanced |

### Stage 2: IEC with drives

Drives at their usual addresses (for example 1571 on 8, 1581 on 9,
1541-II on 10), each powered, with a readable DOS disk. Every stage 2 and
3 step needs the drives' pull-ups; the stage refuses to start, and fails,
when the bus reads unpowered.

| Step | Pass when |
|---|---|
| 2.1 bus reset | `xumer reset` settles within 30 s; a sniff started just after a no-settle reset shows each drive's boot releases |
| 2.2 drives | `drives()` finds every drive; each ROM SHA-256 matches a `DRIVE_ROMS` entry |
| 2.3 status | after reset, each status is the drive's 73 power-up message |
| 2.4 directory and file | directory parses; `read_file` of the first PRG returns blocks × 254 ± 254 bytes; a second read is identical |
| 2.5 sector | `read_sector(18, 0)` matches the directory's header name and id |
| 2.6 memory | `read_memory` of 0xFFFA-0xFFFF matches the identified ROM; write_memory and read_memory round trip in drive RAM, then restored; I/O reads are refused without `allow_io` |
| 2.7 execute | `upload_and_run` of a single RTS returns, and status still reads |
| 2.8 safety | every refused command in [host-api](host-api.md#safety) raises `SafetyRefused`, and the recorded session shows no bulk command for it |
| 2.9 write protect | `write_protected()` returns a value for each drive (reported, not asserted). The record names the register and bit read, so a 1581 result can be compared with its disk's tab |
| 2.10 IEC timing | an active trace of a status read shows every bit cell and handshake within [iec](iec.md#adapter-obligations), checked from the records |
| 2.11 loopback and release times | selftest without "bus unpowered", and release_time on every line ≤ R with all drives powered |
| 2.12 read_d64 | a 1541 or 1571 disk image read twice is identical; error info consistent |

### Stage 3: transports per drive model

Drive code comes from a nybulah build (`--drive-code DIR`): its handshake,
XB and SRQ monitors and stream programs for each model. Per drive and
clock that the model supports:

| Step | Pass when |
|---|---|
| 3.1 handshake | open; read the drive ROM and compare with its image; write and read back 2 KiB of RAM; close; status still reads |
| 3.2 XB (1541, 1571 at 1 and 2 MHz, 1581) | 100 blocks of 8 KiB each way: no check mismatch; rate ≥ 0.8 × drive-bound ([timing](timing.md#drive-bound-rates)); every length 1-4096 across bank boundaries once |
| 3.3 SRQ (1571 at 1 and 2 MHz, 1581) | as 3.2; UNLISTEN after the session; DOS idle drives still answer status |
| 3.4 stream (1571 at 2 MHz) | one-revolution and five-revolution streams of a DOS track: terminal status done, terminal counts match the decode, drive end done, START first, INDEX count = revolutions, data between sync marks parses as GCR sectors that match `read_sector` |
| 3.5 stream (1581) | a Read Address list: done/done, records frame their data |
| 3.6 stream stop | stop draining mid-stream: terminal status overrun; the drive returns to DOS and answers status; if a second adapter is attached, its sniff shows ATN held for 8624 µs to 29 624 µs |
| 3.7 timeouts | a transfer with the drive code not running ends with `timeout` and lines released; the drive is still in DOS |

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
