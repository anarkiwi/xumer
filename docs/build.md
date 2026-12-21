# Build, test and flash

## Firmware

The toolchain is pinned in the `Dockerfile`: Alpine's `gcc-avr` 16.2.0,
`avr-libc` 2.3.1 and `binutils-avr` 2.45.1, checked against
`firmware/toolchain.sha256`, and LUFA-210130 (commit `fa2cc3e`) checked by
archive SHA-256.

```sh
docker build --target firmware-out --output artifacts/firmware \
  --build-arg GIT_COMMIT=$(git rev-parse HEAD) \
  --build-arg GIT_DIRTY=$(git diff --quiet HEAD && echo 0 || echo 1) .
```

writes `minimal.hex`, `full.hex`, their ELFs and the cycle checker report to
`artifacts/firmware/` (gitignored). Both images come from the same sources;
`-DXU_IMAGE_MINIMAL` or `-DXU_IMAGE_FULL` selects the image kind, its
capability bits and whether the hardware layer touches the IEC pins. The
build fails if an image does not fit the application area, if the port check
fails (`tools/portcheck.py`: the minimal image addresses no IEC port; in the
full image only `xu_hw_*` and the timed sections do, and the sniff loop only
reads them), or if the cycle checker fails (`tools/cyclecheck.py`).

The cycle checker disassembles each linked ELF, follows every path between
the `xt_<section>_<point>` labels of the timed sections in `timed.S` and
checks them against the toml: the sniff loop's sample period, its period
after an event or a timer overflow, the timestamp offset, the 4-clock phase
the sync prologue sets up and the line table's alignment; and for
release_time the first poll, the poll period and the counted bound; and for
the IEC wait loop its sample period, the sample to timestamp and sample to
act-write offsets against `ready_to_clk`, `eoi_talker_resume` and
`listener_frame_ack`, and its longest path; for the byte send the same wait
checks, then per bit DATA released from the CLK assertion to the DATA
write, the DATA set-up of `talker_data_setup_us`, data valid, and CLK held
between `talker_bit_setup_us` and `talker_bit_hold_max_us`, and that wait
and byte stay under half a wrap of fine time; for the byte receive its
sample period, the longest path from one sample to the next (through an edge
included) under `t_v_min`, so every CLK edge and the DATA it carries are
sampled within the shortest data valid time traced or not, the sample to
timestamp and sample to frame ack offsets against `listener_frame_ack`, the
17 edges loaded, a wait limit that keeps each stamp within one wrap of the
one before, and its longest path. For the transport sections in
`fast.S` it checks the go and SYNC wait (poll period, detection to the first
write, the slice and grace counts loaded); for XB the burst offsets, byte
loop period, bank hand-off and longest path against `[derived.xb.f16]`; for
SRQ reads the samples and first next-fall poll from each byte's detection,
the next-fall poll period and count, and for SRQ writes the SRQ low time,
bit and byte periods and DATA release, against `[derived.srq.*]`; for the
capture stream the samples, framing check and first fall poll from each
byte's detection on the plain, bank and unit paths, the fall poll period and
the gap count. Counted
waits (`ldi rN, K; dec rN; brne .-4`) are followed as 3K clocks. The report
lists every constraint with its measured value.

The full image links `.sniff_table` at the start of RAM (0x100, 256-byte
aligned) and `.data` after it.

`firmware/gen/xumer_spec.h` and `xumer/spec.py` are generated from
`spec/xumer.toml` by `python tools/gen_spec.py`, including the pin map and
the firmware version; CI fails when they are stale. `tools/buildinfo.py`
writes the build id and dirty flag at build time.

`python tools/sessiondump.py SESSION.jsonl` decodes a recorded USB session
(`xumer verify` and `--record`): each command, its status, and the records
of traced ops with edge times in microseconds.

| Source | Role |
|---|---|
| `firmware/src/main.c` | AVR glue: clock, watchdog, LUFA callbacks, management requests, DFU jump |
| `firmware/src/usb_poll.c` | LUFA's USB general events, polled with interrupts off |
| `firmware/src/hw_avr.c` | the hardware layer: IEC pins, Timer 1, bulk endpoints |
| `firmware/src/timed.S` | timed sections: the sniff loop, release_time's poll, the IEC wait loop (sample, timestamp, act on match) and the byte send (the wait for DATA released, then the eight bits on a fixed schedule) |
| `firmware/src/fast.S` | timed sections of the fast transports: the go and SYNC wait with its slice, the XB bursts, the SRQ bursts at 1 and 2 MHz and the SRQ capture stream |
| `firmware/src/{bus,command,control,descriptors,engine,fast,guards,iec,identify}.c` | portable logic, unit-tested on the host against `firmware/test/fake_hw.c` (which simulates one IEC device and XB, SRQ and stream drive code) |

## Tests and lint

Both AVR images use GCC static analysis and treat diagnostics as errors,
including dangling pointer, use-after-free and array bounds warnings.
The [stack check](spec/timing.md#avr-stack-budget) uses the linked SRAM layout.
CI also runs the portable firmware tests with AddressSanitizer and
UndefinedBehaviorSanitizer, including stack lifetime and strict bounds
checks. These instrument executed host C paths. The AVR assembly, hardware
registers and LUFA callbacks run outside that sanitizer coverage.

`docker build --target check .` runs everything CI runs: the spec check,
generator check, black, pylint, `pysayme check --behaviour`, clang-format
(LLVM), the firmware unit tests on the host with a coverage gate, the built
hex's identify block, and pytest with xdist and coverage.

Locally, with `pip install -r requirements-dev.txt` and `pip install -e .`:

```sh
pytest                       # host tests including the native engine (gcc + make)
make -C firmware sanitize    # instrumented portable firmware tests
make -C firmware test        # portable firmware modules, gcc + gcovr
```

## Host tool

```sh
pip install .
xumer udev --install         # as root: rule for 1209:0001 (xumer) and 03eb:2ff0
xumer identify
xumer flash artifacts/firmware/minimal.hex
xumer flash --enter-only     # to the DFU bootloader
xumer flash --start-only     # back to the application
xumer verify --stage 0 --hex artifacts/firmware/minimal.hex \
  --v14-hex V14.hex --v14-tool TOOL --v14-enter "CMD" --v14-check "CMD"
xumer flash artifacts/firmware/full.hex
xumer selftest               # no drive needed
xumer lines                  # --watch, --set LINE, --release LINE
xumer reset                  # bus reset; --adapter for abort, --adapter --reboot
xumer sniff 10 --out t.npz   # same as: xumer trace --sniff 10
xumer verify --stage 1 --hex artifacts/firmware/full.hex
xumer trace --active -- status 8   # one traced op: status DEV, dir DEV, mr DEV ADDR N or reset
xumer verify --stage 2 --hex artifacts/firmware/full.hex --drives 8,9,10
xumer verify --stage 3 --hex artifacts/firmware/full.hex --drives 8,9,10 \
  --drive-code DIR           # DIR from: nybulah drivecode --out DIR
```

`xumer verify` writes a JSON lines record and a recorded USB session to
`artifacts/`. Stage 1 needs a passing stage 0 record of the same build id in
`--artifacts`: run stage 0 with the minimal image built from the same commit
first. Disconnect IEC for step 1.1a or leave the drives connected and
powered off for stage 1 and add `--drives-off`. This records the setup and
checks for an unpowered bus. Checks requiring pull-ups are skipped on an
unpowered bus.
Stage 2 needs a passing stage 1 record of the same build id, the full image
of that build running, and powered drives with readable DOS disks;
`--drives` lists their device numbers (without it, devices 8-30 are
searched). It refuses an unpowered bus. Its session file replays in tests
(`ReplayBackend`); replay does not reproduce timing, so the selftest clock
check in step 2.11 cannot pass on replay.
Stage 3 needs a passing stage 2 record of the same build id and the drive
code directory `nybulah drivecode --out DIR` writes; it refuses a file that
does not match the manifest. Each transport runs only on the drives it
serves, and a step with no such drive on the bus is recorded as skipped. In
tests, `xumer.fakemonitor.MonitorHub` models the drive code on FakeAdapter;
a drive it does not model records its steps as not run.

### Limiting drive resets

Pass `--planned-resets-only` to both stages 2 and 3 to stop on an initially
held bus, a failed boot or a failed reset trace. The verifier releases its
outputs on failure and suppresses recovery resets. The normal retry policy
still applies when this flag is omitted.

Stage 2 requests two resets for step 2.1 (settling and sniffing), one for
the power-up status in 2.3 and one after the RESET loopback in 2.11.
The loopback also asserts RESET directly and measures its release with
a short pulse. Stage 3 requests one reset to identify the drives. This
gives seven RESET assertions across the two stages. Adding `--no-reset`
to stage 2 skips only the RESET loopback and its follow-up reset.

### Where to run `xumer verify`

`verify` runs the v14 enter and check commands and `dfu-programmer` itself,
in its own environment, so each must be runnable where `xumer` runs. Run it:

- on the hardware host, after `pip install .`, with the v14 tools and
  `dfu-programmer` installed there; or
- in a container that has the v14 tools and `dfu-programmer` installed in it,
  started with `--privileged -v /dev/bus/usb:/dev/bus/usb`.

Do not pass `docker run ...` as `--v14-enter` or `--v14-check` from inside a
container: the container has no Docker. On the host, wrappers that call
Docker are fine. For example, on the host:

```sh
xumer verify --stage 0 --hex artifacts/firmware/minimal.hex \
  --v14-hex /opt/v14/v14.hex --v14-tool /opt/v14/bin/TOOL \
  --v14-enter "/opt/v14/bin/enter-dfu" --v14-check "/opt/v14/bin/check"
```

The tool rescans USB with a new libusb context at every poll, so it sees
devices re-enumerate without udev, as in a container. Restoring the previous firmware:
[hardware](spec/hardware.md#restore-to-the-previous-firmware).

## Offline emulation

The Docker `fixtures` stage uses pyfixturecache to fetch and verify the stock
drive ROMs from `fixtures.toml`. CI caches that layer separately from source
changes and runs the checks with networking disabled. The `drivecode`
stage extracts a pinned nybulah release. Neither fixture set enters the
firmware export or the wheel.

For local runs after installing development dependencies:

```sh
fixturecache fetch fixtures.toml
fixturecache verify fixtures.toml
FIXTURECACHE_OFFLINE=1 pytest -o addopts= tests/test_emubus.py
```

Use `fixturecache prime fixtures.toml --from-dir DIR` to populate the cache
from local files. Set `XUMER_JD_ROMS` to a private directory containing
`jd1541.bin`, `jd1571.bin` and `jd1581.bin` to include JiffyDOS. Keep it
outside Docker build contexts and shared caches. `XUMER_DRIVE_CODE` selects
a local nybulah drive-code export for transport tests.

`EmuBus.build` accepts per-unit Drive options, including disk, expansion,
jitter and seed. `bus.save()` snapshots the virtual host and native drive
bus together. Use `bus.load(snapshot)` on that same instance to rerun a
sequence without a new boot. Snapshots stay in memory and are specific to
one bus. The double-clock test switches the VIA after the ROM enters the
receiver. It checks the JiffyDOS instruction path at the maximum specified
hold and at a deliberately extended hold.

### Reset timing

`EmuBus`, `EmuBoard` and the portable board share the
[board reset model](spec/drive-interface.md#offline-reset-model).
Use `bus.put(R)`, `bus.idle(hold_us)` and `bus.put(0)` to exercise a pulse.
`bus.reset()` includes the subsequent boot interval. The default 1541
profile assumes a 1541-II. Override individual units when building the bus.

```python
from xumer.emubus import EmuBus
from xumer.emureset import ResetCircuit

bus = EmuBus.build(roms, reset_circuits={8: ResetCircuit(4700, 47, rising=1.7)})
```

Use `FIXTURECACHE_OFFLINE=1 pytest -o addopts= -v tests/test_emureset.py`
for pulse, timing, timeout and checkpoint tests.

### First DOS command after reset

`profile` runs a virtual RESET on an existing emulated bus and restores the
original checkpoint on return. Use one bus with all the drives and a second
with a peer omitted to measure how long a shared TALK takes.

```python
from xumer.emuboot import profile

result = profile(bus, duration_us=5_000_000, gaps_us=(0, 804))
print(result.cpu_release_us, result.clk_us, result.idle_us)
for unit, events in result.changes.items():
    print(unit, events)
for transaction in result.transactions:
    print(transaction)
```

Times are microseconds from RESET release. CPU release follows each board's
reset circuit. The passive run samples local CLK, DATA and motor control
every `sample_us` and records changes. Shorter pulses can fall between samples.
Motor control indicates the drive command, not measured spindle motion.
The shared CLK and idle times use the bus edge detector.

Each probe starts from the same idle checkpoint plus the requested gap.
The first received bit and the completed DOS reply establish observable
service times. A busy peer can delay either. A motor transition alone cannot
establish DOS readiness. Pass `command(bus, unit)` returning bytes to try
another transaction. The observation duration limits the passive recording
and idle wait. Commands use their normal protocol timeouts.

### Portable firmware and USB recovery

Run `FIXTURECACHE_OFFLINE=1 pytest -o addopts= -v tests/test_portable.py`
after populating the cache. The tests build `firmware/build/host/engine.so`
with make and GCC. Each virtual board has an isolated engine loaded through
ctypes. Host packets pass through the C command decoder and engine. The
firmware test backend samples a shared emulated bus at microsecond intervals
during waits and applies timed output changes on the CPU clock.

The missing-unit test checks recovery before reading across a page boundary
on every peer. A listener that drops DATA before the secondary address yields
`no_device`. A missing frame acknowledgement yields `frame`. Hypothesis
checks held lines across command sequences on a board without drives.

USB enumeration uses the fake backend. The host services the engine on OUT
packets and while waiting for IN data. A poll costs one timer tick plus
firmware fine time. Full OUT banks report backpressure immediately. This
model excludes AVR instruction timing, electrical rise times, USB retries
and the assembly fast transports.

### Mixed-drive capture tests

The Docker check uses the v0.4.1 drive-code export as the negative control.
It uses pyfixturecache to verify the nybulah source pinned in
`tests/drivecode.toml`, builds the five changed programs with cc65, keeps
the four unchanged programs, and validates the result with the export's
`tests/drivecode.json`. When updating the pin, regenerate that file from
the new `nybulah drivecode` export. No ROM or executable bytes are tracked.

For a local run, set `XUMER_DRIVE_CODE` to the current export directory.
Set `XUMER_LEGACY_DRIVE_CODE` to the unpacked v0.4.1 `dc` directory to
also reproduce the peer failure. Both manifests are verified at load time.

```sh
FIXTURECACHE_OFFLINE=1 pytest -o addopts= -v tests/test_emustream.py
```

Each capture runs with its target leading the simulation and again with
the 1541 leading. The host begins each burst after the selected drive and
the shared bus have reached the next available transfer time.

The emulated monitor is placed in RAM directly and started through DOS
M-E. Host programs sample DATA and CLK at the SRQ offsets. A capture either
drains continuously or exhausts both banks after the first unit. The tests
execute the monitor's J response, cleanup and Q handshake, then UNLISTEN
and a status read from each drive. Disk images are synthetic and write
protected. This checks the drive programs, protocol and decoders. It does
not execute the AVR firmware or measure USB scheduling or electrical timing.
