# Timing

Every constant here is in [`spec/xumer.toml`](../../spec/xumer.toml). This
page says who owns each value, how adapter offsets follow from the drive
schedules, and what the cycle checker enforces.

## Ownership

| Values | Owner | toml |
|---|---|---|
| adapter budgets (rise, poll, sync, found, grace, slice, SRQ poll, stream fall poll, stream gap, ATN hold, bank and burst size), USB and watchdog timing | xumer | `[budgets]`, `[usb]`, `[usb.timing]` |
| IEC adapter timing | xumer | `[iec]` |
| drive schedules: XB send and receive cycles and pairs, SR_PERIOD, SRQ gap and loop values, stream keepalive bound | nybulah (drive code), carried here as the values the firmware is built against | `[drive.*]` with `source` |
| derived adapter offsets | computed from both, stored for checking | `[derived.*]` |
| host-side op tables for nybulah's simulations | nybulah | not here |

When nybulah changes a drive schedule, `[drive.*]` is updated from the
named source, `[derived.*]` is recomputed, and the firmware is rebuilt and
rechecked. The generator recomputes `[derived.*]` from the formulas below
and fails if the stored values differ.

## Budgets

Each budget is derived from the drive schedules, the ATmega32U2 datasheet
(doc 7799) or the USB 2.0 specification, and takes the value its
derivation gives. Where the derivation gives a range, the rule that picks
the value is stated.

| Budget | Value | Derivation |
|---|---|---|
| clock | 62.5 ns | 16 MHz crystal, prescaler set to 1 at start (the factory fuse divides by 8) |
| poll P | 6 clocks | the shortest SYNC poll loop that also counts the slice: SBIW 2, BREQ not taken 1, SBIC not skipping 1, RJMP 2 (datasheet instruction set summary). A 16-bit counter at 6 clocks spans 24.5 ms, enough for the slice |
| sync S | 1 clock | the input synchroniser delays a pin change by ½ to 1½ clocks (datasheet §12.2.4, port pin synchronisation). 1 is the centre; the ±½ lies inside every slack |
| rise R | 16 clocks (1 µs) | an acceptance bound, not a physical constant: hardware stages measure every line's release time and require ≤ R. R costs slack in every window, so it is the smallest round bound that clears an open-collector bus with drive pull-ups and leaves margin; the tightest window (SRQ read at 2 MHz, 32 clocks) then keeps σ = (32 - R - P) // 2 = 5 clocks a side. R ≤ 24 would keep σ ≥ 1 |
| found F | 2 clocks | detection to the first output write: SBIC skipping a one-word RJMP takes 2 clocks, and the next instruction is an OUT of a value prepared before go. Every first action after detection is that one write: the go release in reads, the first pair in XB writes, the first bit in SRQ writes |
| grace | 21 drive cycles | the drive's longest path from reading go to writing SYNC, 18 cycles (`drive.go_to_sync_max_cycles`), plus the rise and one poll after the release, (R + P) / f rounded up at the faster drive clock (f = 8): 18 + ⌈22 / 8⌉ |
| slice | 20 ms | slice + one USB service pass (`service_pass_max_ms`) ≤ the 25 ms service bound, in whole ms: 25 - 4 - grace (21 µs) = 20.98, so 20 |
| SRQ poll | 5 clocks | the next-byte fall poll counts polls in 8 bits: DEC 1, BREQ not taken 1, SBIC 1, RJMP 2 |
| stream fall poll | 6 clocks | = P: the stream's gap is 20 ms, so the poll counts in 16 bits like the slice |
| stream gap | 20 ms | the drive's keepalive bound (`ADAPTER_GAP_US` in `drive/mfmstream.s`, `drive.stream.keepalive_bound_us`). The 1571 stream sends more often than that while the disk turns |
| ATN hold min | 8624 µs | 256 bytes × 8 cells × 4 µs (zone 0) × 300/285 (slowest speed) = 8623.2 µs, rounded up: the drive checks ATN at least once per 256 bytes |
| ATN quiet | 1000 µs | after its ATN check the drive sends at most its due metadata and its ATN end, SR_PERIOD (40 cycles, 20 µs) apart; 1000 µs of SRQ released is 50 such periods, so the drive has stopped |
| ATN hold max | 29 624 µs | hold min + stream gap + quiet: a drive still clocking after that has gone longer than its own keepalive bound without obeying ATN, and holding longer cannot help |
| bank, burst, stream unit | 32, 64, 64 bytes | [usb](usb.md#endpoints), [transports](transports.md#framing-on-usb) |
| ppm_design | 200 | two crystals, the drive's and the adapter's, each assumed within ±100 ppm; slack is checked with it over a 64-byte burst |

### USB and watchdog timing (`[usb.timing]`)

| Value | Derivation |
|---|---|
| control_service_max_ms = 25 | USB 2.0 §9.2.6.4 and §9.2.6.3: 50 ms for a standard request without a data stage, and for SetAddress. A request can arrive just as a timed section starts and must then wait the whole section and its own service pass, so section + pass ≤ 50 ms; half of 50 leaves the rest for the host's frame scheduling. The longest section otherwise is a 64-byte XB read burst at 1 MHz, 64 × 67 µs = 4.3 ms, so nothing needs more |
| service_pass_max_ms = 4 | the longest control transfer xumer serves, identify: setup, two 32-byte data packets and the status stage, each in its own 1 ms frame at worst |
| watchdog_ms = 64 | the longest stretch without a watchdog restart is a timed section plus a service pass, 29 ms; the watchdog period is the shortest datasheet setting at least twice that (Table 10-3: 4K cycles, 64 ms typical at 5 V) |
| detach_hold_ms = 1 | a hub detects a disconnect after SE0 for TDDIS, 2.5 µs at most (USB 2.0 Table 7-13); 1 ms is the smallest whole-ms hold above it |
| bootloop_limit = 2 | one watchdog reset before the first command can be a single fault; a second in a row is a pattern |
| enumeration_guard_ms = 20000 | a firmware that cannot enumerate must reach the bootloader, and a slow host must not be mistaken for it. The host's attach sequence takes about a second (100 ms debounce, USB 2.0 §7.1.7.3, then reset, address and descriptors); 20 s covers a host that enumerates late, at the cost of 20 s to recovery |

### IEC values

`[iec]` values are the reference ZoomFloppy firmware's, proven on 1541,
1571 and 1581 drives alone and together; each row is in
[iec](iec.md#adapter-obligations), and the sequences in
[byte sequences](iec.md#byte-sequences). `reset_hold_ms` = 500 and
`reset_settle_default_s` = 30 are derived in [IEC constants](#iec-constants).

### Host defaults (`[host.defaults]`)

| Value | Derivation |
|---|---|
| control_timeout_s = 0.5 | USB 2.0 §9.2.6.4 gives a device 500 ms to return a request's first data packet; xumer answers within 29 ms |
| command_timeout_s = 5.0 | USB's general request limit (§9.2.6.1), used as the default for bulk commands; every call may pass its own |
| dos_command_timeout_s = 30.0 | = `iec.reset_settle_default_s`: the drive's longest wait at start-up bounds its DOS work outside formatting, which needs an explicit timeout |
| stream_transfer_bytes = 4096 | 64 units; a multiple of the unit size |
| stream_inflight = 8 | 8 × 4096 bytes is 0.56 s of stream at 58 182 bytes/s, so the host can be late by half a second without an overrun |
| progress_interval_s = 0.5 | twice a second is enough for a person to see progress |

## Derivations

Notation: drive times in cycles, `cyc` the drive cycle in µs, f = 16 cyc,
R, P, S, F in clocks unless marked µs. A pair written by the drive at w is
readable from w + R until the next write. Detection lies up to P after the
true edge. Each offset is centred in its window. Slack values are rounded to
3 decimals, half to even.

### XB (per burst)

XB runs on the 1541 only, at 1 MHz, so only f = 16 is derived
(`[derived.xb.f16]`). The formulas hold for any f. In integer clocks (floor division), w = (14, 26, 50, 62, 74), q = (12, 20,
30, 38), periods 67 (send) and 52 (receive); byte i adds i periods × f:

- sample k = ((w_k + w_k+1) f + R - P) // 2
- change 0 = F; change k = ((q_k-1 + q_k) f - P - R) // 2 - S (k = 1..3);
  next byte P0 = ((q_3 + q_0 + 52) f - P - R) // 2 - S; release = (q_3 + 4) f
- read slack per window (µs) = ((w_k+1 - w_k) cyc - R_µs - P_µs) / 2
- write slack: first window (q_0 - 6) cyc - V - R_µs, with V = cyc / 2 the
  drive's sampling uncertainty; window k ((q_k - q_k-1) cyc - 2V - P_µs -
  R_µs) / 2, the next byte's P0 window included
- with drift: less d = (offset of the last byte's last sample or change) ×
  ppm. The table gives the minimum over all windows at 0 and 200 ppm

### SRQ

U = 2 cycles per CNT phase. Bit j of a byte is valid from its fall at 4j to
4j + 4 cycles after the byte's first fall. The last rise is 30 cycles after
the first fall. The next fall comes 7 to 14 cycles later.

- sample j = ((4j + 4j + 4) f + R - P) // 2
- next start = ((30 + 37) f + R - P) // 2; polls = ((30 + 14 + 32) f - start) // 5 + 2 (one byte past the latest fall)
- σ = (32 - R - P) // 2 = 5 clocks: the slack of the tightest read window (2 MHz, 32 clocks)
- bit = max(2 (R + σ) + f, ⌈((39 + 1) f + R + σ) / 8⌉): DATA settled before the drive can see SRQ rise (low ≥ R + σ) and held until it surely has (high ≥ R + σ + f), and the byte period covers the drive's 39-cycle loop
- low = (bit - f) // 2; byte period = 8 bit; first = F
- read slack = (4 f - R - P) / 2 (µs: / 16)
- write slack: set-up = low - R, hold = (bit - low) - R - f, loop = byte
  period - (39 + 1) f - R
- stream framing check window = [30 f + R, (40 - 1) f - P] = [256, 306] at f = 8

### Drive-bound rates

For the verification floors ([verification](verification.md)). Bytes/s =
drive Hz / period, before per-burst overhead:

| Path | Period (cycles) | 1 MHz | 2 MHz |
|---|---|---|---|
| XB read | 67 | 14 925 | not used |
| XB write | 52 | 19 231 | not used |
| SRQ read | 40 | 25 000 | 50 000 |
| SRQ write | byte period / f | 24 096 | 40 000 |

## IEC constants

`[iec]` values and their derivations are in [iec](iec.md#adapter-obligations).
`reset_hold_ms` = 500, found on hardware: with a 1541 (JiffyDOS) on the bus
beside a 1571 and a 1581, a 100 ms hold left the 1541 holding CLK and DATA
after 2 of 6 resets, and a 500 ms hold released every time (7 of 7). The
drives' reset circuits are not described in the sources checked
([notes](notes.md#open-from-the-review)); 500 ms is still short next to the
DOS boot that follows. `reset_settle_default_s` = 30: the longest stock DOS start-up,
which nybulah derives from the ROMs as 28.64 s, rounded up (the
1581's power-on test plus its boot-file search; nybulah `docs/hardware.md`,
"Outer limit").

| Bound | Value | Derivation |
|---|---|---|
| CLK held per sent bit | between `talker_bit_setup_us` and `talker_bit_hold_max_us`, on every bit, proven by the cycle checker | the whole sent byte is one assembly timed section with no trace write, USB service or interrupt inside it ([iec](iec.md#jiffydos-detection)). The earlier "by construction" bound on a C path did not hold: stage 2 measured 175–317 µs |

## Loop tables

Every adapter timed loop is described completely by the table below: fixed
clock offsets per burst, byte or bit, a fixed poll period, and an explicit
list of waits, which are the only data-dependent timing. Every path through
a loop takes the same number of clocks between the listed events (the
firmware pads short paths), so a host-side simulator steps these tables
directly instead of modelling instructions, and the cycle checker verifies
the firmware against the same tables ([cycle checker](#cycle-checker)).

Conventions: t = 0 at detection, in adapter clocks; f = 16 at 1 MHz, 8 at
2 MHz; values by name from `[budgets]` and `[derived.*]`. A **wait** polls
a line at a fixed period from its first poll, first for one level and then
for the other where marked; it ends at the first poll that sees the level,
which becomes the next t = 0. A simulator places a poll at first + m ×
period and lets an edge become visible S (`sync_clocks`) after it occurs.

### SYNC wait (XB, SRQ, stream)

| Event | Clock |
|---|---|
| go asserted, first poll | 0 |
| wait for release | at most 2 × `poll_clocks` between polls |
| release to first assertion poll and all assertion polls | exactly `poll_clocks` (6) |
| slice end, if no detection | `slice_ms` × 16 000 / `poll_clocks` polls after the first: go released, if SYNC was seen released polling goes on for `grace_cycles` × f / `poll_clocks` more polls, then the loop leaves to service USB and starts again |
| detection | t = 0 for the loop below |

### XB read, burst of n

| Event | Clock |
|---|---|
| go (DATA) released | `found_clocks` (2) |
| byte i, sample k (k = 0..3) | `derived.xb.f16.sample_clocks[k]` + i × `send_period_clocks` |
| bank hand-off | between byte 31's last sample and byte 32's first, at a fixed clock; no bus access |
| end | the last byte's last sample |

### XB write, burst of n

| Event | Clock |
|---|---|
| byte 0, P0 written | `change_clocks[0]` (= `found_clocks`) |
| byte i, P1..P3 written | `change_clocks[1..3]` + i × `recv_period_clocks` |
| byte i + 1, P0 written (i < n - 1) | `change_clocks[4]` + i × `recv_period_clocks` |
| both released | `change_clocks[5]` + (n - 1) × `recv_period_clocks` |

### SRQ read, burst of n

| Event | Clock (from this byte's detection) |
|---|---|
| go (CLK) released, byte 0 only | `found_clocks` (2) |
| sample DATA for bit 7 - j | `sample_clocks[j]` |
| wait for the next byte (bytes 0..n-2) | first poll at `next_start_clocks`, every `srq_poll_clocks` (5): SRQ released, then asserted; at most `next_polls` polls, else `sync_lost` |

### SRQ write, burst of n

| Event | Clock |
|---|---|
| byte i, bit k: SRQ asserted, DATA set to the bit | `first_clocks` + i × `byte_period_clocks` + k × `bit_clocks` |
| SRQ released | the assertion + `low_clocks` |
| DATA released | `first_clocks` + (n - 1) × `byte_period_clocks` + 8 × `bit_clocks` |

### SRQ capture stream (f = 8)

| Event | Clock (from this byte's detection) |
|---|---|
| go (CLK) released, first byte only | `found_clocks` (2) |
| sample DATA for bit 7 - j; CLK with j = 0 | `derived.srq.f8.sample_clocks[j]` |
| framing check: SRQ must read released | `stream_frame_check_clocks[0]` (256) |
| bank hand-off, unit trailer | after the framing check, before the first fall poll; no bus access |
| wait for the next byte | first poll at `stream_first_fall_poll_max_clocks` (306), every `stream_fall_poll_clocks` (6): SRQ asserted; ends the stream with timeout after `stream_gap_us` |

The framing check may sit anywhere in `stream_frame_check_clocks`; the
firmware puts it at the start of the window, and the tables use that.

### Sniff

| Event | Clock |
|---|---|
| sample both input ports | every `sniff_sample_max_clocks` (12) while nothing changes |
| after a sample that saw a change | the EDGE record is written and the next sample follows at `sniff_after_event_max_clocks` (40) |
| timer overflow (every 65 536 clocks) | a TIME record, written within the same 40-clock path; the next sample follows at 40 |

Standard IEC is not in this set: its waits are bounded by the `[iec]`
values with the hardware timer, and a simulator takes those values.

## Cycle checker

A build step that reads the linked firmware ELF and `spec/xumer.toml` and
fails the build when any constraint fails. It runs on every firmware build
and in CI.

### Inputs

- Timed sections: hand-written assembly in a dedicated linker section
  (e.g. `.text.timed`), each between global labels `xt_<section>_enter`
  and `xt_<section>_exit`.
- Points: global labels `xt_<section>_<point>` on instructions that access
  a port: `detect` (the poll that detects), `sample<k>`, `change<k>`,
  `release`, `bank`, `frame`, `fall`, `loop` (the head of a periodic
  loop).
- A constraint table, generated from the [loop tables](#loop-tables) and
  the toml, maps each pair of points to an exact value. Example rows:

| Section | From → to | Relation | Value |
|---|---|---|---|
| xb_write | detect → change0..5 (byte 0) | = | `derived.xb.f16.change_clocks` |
| xb_read | detect → sample0..3 (byte 0) | = | `derived.xb.f16.sample_clocks` |
| xb_read | loop → loop | = on every path, bank hand-off included | `send_period_clocks` |
| srq_read_f8 | detect → sample0..7; detect → first next-fall poll; fall poll period | =, =, = | `sample_clocks`, `next_start_clocks`, `srq_poll_clocks` |
| srq_write_f16 | detect → first SRQ assertion; assertion → release; bit period; byte period | = | `first_clocks`, `low_clocks`, `bit_clocks`, `byte_period_clocks` |
| stream | detect → frame; detect → first fall poll; fall poll period, on every path including bank hand-offs and the unit trailer | =, =, = | `stream_frame_check_clocks[0]`, `stream_first_fall_poll_max_clocks`, `stream_fall_poll_clocks` |
| any | SYNC assertion poll loop period, hand-over and slice count included | = | `poll_clocks` |
| any | SYNC release poll period | ≤ | 2 × `poll_clocks` |
| sniff | loop period; event or overflow → next sample | =, = | `sniff_sample_max_clocks`, `sniff_after_event_max_clocks` |
| iec | ready seen → CLK asserted; 8th bit → frame ack; EOI ack → CLK | ≤ (in clocks) | `[iec]` maxima × 16 |
| iecsend | CLK asserted (DATA released) → DATA write; DATA write → CLK release; CLK release → CLK assertion; CLK held per bit, from the first bit's CLK assertion (the wait's act) or the previous bit's release → assertion | =, =, =, between | `talker_bit_setup_us` × 16, `talker_data_setup_us` × 16, `talker_data_valid_us` × 16; `talker_bit_setup_us` × 16 and `talker_bit_hold_max_us` × 16 |
| iecrecv | sample → next sample, in the idle loop or through an edge (a CLK edge to the sample that sees it, which reads DATA too; trace records are written after the section, so traced or not); sample → frame ack write; release write → start stamp; sample → stamp | <, ≤, =, = | `[iec.public] t_v_min` × 16 (under every drive talker's CLK release on the emulated drives), `listener_frame_ack_max_us` × 16, the section's constants |

### Rules

1. **Cycle counts** come from the instruction set summary in the ATmega32U2
   datasheet for a part with a 16-bit program counter (for example CALL 4,
   RCALL 3, RET 4, LDS and STS 2, skips 1 to 3, taken branches 2). An
   offset is counted from the access cycle of the `from` instruction to
   the access cycle of the `to` instruction. The access cycle of each
   instruction class (read for IN, SBIS, SBIC, LDS of a PIN register;
   write for OUT, SBI, CBI, STS) is fixed in the checker's table with its
   datasheet reference.
2. **All paths**: the checker follows every branch between two points. An
   exact constraint must hold on every path, so the loop tables stay true
   whatever the data. A bound (the IEC rows only) must hold on the longest
   path.
3. **Loops**: a backward branch inside a timed section must start at a
   `loop` label with a period constraint, or be a counted wait whose
   iteration bound the checker can read from the immediate that loads the
   counter.
4. **Interrupts**: every path into `enter` executes CLI or runs with I
   clear. Nothing in a section sets I (SEI, RETI, writes to SREG from a
   register that may hold I).
5. **Calls** from a timed section go only to other checked labels in the
   timed linker section. No compiler-generated code runs inside a timed
   section.
6. **Duration**: the longest path through any timed section, slices
   included, is at most `control_service_max_ms`. The stream and sniff
   loops are exempt and are bounded by their end rules instead.
7. **Output**: a table of every constraint with the measured and required
   value; non-zero exit on any failure.

Timeouts (command timeout, IEC maxima, guards) are measured with the
hardware timers, never by counting loop iterations. The exceptions are
counted waits inside timed sections whose bound the checker verifies: the
slice (poll count × checked loop period ≥ `slice_ms`, within 1 %) and
`next_polls`.

### AVR stack budget

The firmware build runs `cyclecheck.py --stack` on both images. For each
image the available stack is the space from the linker's `_end` through
`__stack`, inclusive. This accounts for the aligned sniff table, initialized
data, zeroed storage and persistent boot state. The USB service loop runs
with interrupts off and does not allocate from the heap.
The linker rejects AVR libc heap functions and checks that the full image
reserves a page-aligned 256-byte sniff table in SRAM before `.data`.
Firmware C builds reject variable-length arrays and explicit `alloca`.
Static assertions check USB packet sizes, trace packing and stream layout.

The checker follows GCC's `-fcallgraph-info=su` edges from `main` and sums
static frame sizes, which include AVR return addresses. For assembly leaves
it follows linked instructions and counts register pushes. It rejects
recursive paths, missing frames and a longest path exceeding available
SRAM. The reported bound is a static estimate. It can include
mutually exclusive branches and excludes compiler helpers absent from the
GCC call graph.

The build log and the cycle report list SRAM symbols by address and size.
The checker requires an empty `.data` load range, including any read-only
tables copied into SRAM at startup. Command descriptors live in program
memory and use flash reads on AVR.

`firmware/memory.toml` caps the largest reachable frame and total stack,
records the deepest call path and sets a minimum reserve for each image.
The reserve is available stack minus the estimated longest chain. The
limits preserve the headroom of the reviewed build for unmodelled calls.
Any change to the deepest path requires review even if the stack shrinks.
Check the symbol list and GCC frame reports before changing a budget.

Packet staging, IEC operations with trace state, and fast transfers share
one workspace. A decoded command owns its parameters before the engine
reuses the packet storage. The fast burst and stream state must coexist
while emitting a stream tail. Line settling calls the underlying wait
directly so it never nests two wait buffers.
