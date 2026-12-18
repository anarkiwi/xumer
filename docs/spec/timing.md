# Timing

Every constant here is in [`spec/xumer.toml`](../../spec/xumer.toml). This
page says who owns each value, how adapter offsets follow from the drive
schedules, and what the cycle checker enforces.

## Ownership

| Values | Owner | toml |
|---|---|---|
| adapter budgets (rise, poll, sync, found, grace, slice, SRQ poll and encode, stream fall poll, stream gap, ATN hold, bank and burst size) | xumer | `[budgets]`, `[usb]` |
| IEC adapter timing | xumer | `[iec]` |
| drive schedules: X and XB send and receive cycles and pairs, SR_PERIOD, SRQ gap and loop values, stream keepalive bound | nybulah (drive code), carried here as the values the firmware is built against | `[drive.*]` with `source` |
| derived adapter offsets | computed from both, stored for checking | `[derived.*]` |
| host-side op tables for nybulah's simulations | nybulah | not here |

When nybulah changes a drive schedule, `[drive.*]` is updated from the
named source, `[derived.*]` is recomputed, and the firmware is rebuilt and
rechecked. The generator recomputes `[derived.*]` from the formulas below
and fails if the stored values differ.

## Budgets

| Budget | Value | Derivation |
|---|---|---|
| clock | 62.5 ns | 16 MHz crystal, prescaler set to 1 at start (the factory fuse divides by 8) |
| rise R | 16 clocks (1 µs) | longest time from the last device's release to the adapter's input reading released. Hardware stages measure every line with release_time and require ≤ R |
| poll P | 6 clocks | SYNC poll loop period (test, branch and slice count). A faster loop is allowed: P is the detection uncertainty in every formula |
| sync S | 1 clock | the input synchroniser delays a pin change by ½ to 1½ clocks (datasheet, port pin synchronisation). 1 is the centre, and the ±½ lies inside every slack |
| found F | 4 clocks | detection to the first data-carrying output change (write P0, the go release in bursts is F + 2) |
| go release, X read | 2 clocks | DATA released right after detection, long before the drive's first pair write (13 cycles) |
| go release, bursts and SRQ | 6 clocks | F + 2 |
| grace | 32 drive cycles | over the drive's longest path from reading go to writing SYNC, 18 cycles |
| slice | 20 ms | with grace and one USB service pass it stays under the 25 ms service bound, half of the 50 ms USB 2.0 §9.2.6.4 gives a standard request without a data stage |
| SRQ poll | 5 clocks | next-byte fall poll inside an SRQ read burst |
| SRQ encode | 3 clocks | building a bit's port value; SRQ write first bit at F + encode = 7 |
| stream fall poll | 6 clocks | = P |
| stream gap | 20 ms | equals the drive's keepalive bound (`ADAPTER_GAP_US` in `drive/mfmstream.s`). The 1571 stream sends more often than that while the disk turns |
| ATN hold min | 8624 µs | 256 bytes × 8 cells × 4 µs (zone 0) × 300/285 (slowest speed) = 8623.2 µs, rounded up: the drive checks ATN at least once per 256 bytes |
| ATN quiet | 1000 µs | 25 byte periods at 2 MHz with SRQ released: the drive's shift register has stopped |
| ATN hold max | 50 ms | bounds the stop when a drive keeps clocking |
| bank, burst, stream unit | 32, 64, 64 bytes | [usb](usb.md#endpoints), [transports](transports.md#framing-on-usb) |
| ppm_design | 200 | two crystals at ±100 ppm; slack is checked with it over a 64-byte burst |
| handshake sample | 16 clocks | = R |

## Derivations

Notation: drive times in cycles, `cyc` the drive cycle in µs, f = 16 cyc,
R, P, S, F in clocks unless marked µs. A pair written by the drive at w is
readable from w + R until the next write. Detection lies up to P after the
true edge. Each offset is centred in its window.

### X (per byte)

Read, with w = (13, 25, 35, 47, 57) drive writes after SYNC:

- sample k (µs) = ((w_k + w_k+1) cyc + R_µs - P_µs) / 2, in clocks rounded
- slack k (µs) = ((w_k+1 - w_k) cyc - R_µs - P_µs) / 2

Write, with q = (12, 21, 34, 43) drive reads, CLK released at 6, V = cyc / 2
(drive sampling uncertainty):

- change 0 = F; change k (k = 1..3, µs) = ((q_k-1 + q_k) cyc - P_µs - R_µs) / 2 - S_µs; release = (q_3 + 4) cyc
- slack 0 = (q_0 - 6) cyc - V - R_µs; slack k = ((q_k - q_k-1) cyc - 2V - P_µs - R_µs) / 2

### XB (per burst)

In integer clocks (floor division), w = (14, 26, 50, 62, 74), q = (12, 20,
30, 38), periods 67 (send) and 52 (receive); byte i adds i periods × f:

- sample k = ((w_k + w_k+1) f + R - P) // 2
- change 0 = F; change k = ((q_k-1 + q_k) f - P - R) // 2 - S (k = 1..3);
  next byte P0 = ((q_3 + q_0 + 52) f - P - R) // 2 - S; release = (q_3 + 4) f
- slack: as for X per window, less the drift d = (offset of the last byte's
  last sample or change) × ppm. The table gives the minimum over all
  windows at 0 and 200 ppm

### SRQ

U = 2 cycles per CNT phase. Bit j of a byte is valid from its fall at 4j to
4j + 4 cycles after the byte's first fall. The last rise is 30 cycles after
the first fall. The next fall comes 7 to 14 cycles later.

- sample j = ((4j + 4j + 4) f + R - P) // 2
- next start = ((30 + 37) f + R - P) // 2; polls = ((30 + 14 + 32) f - start) // 5 + 2 (one byte past the latest fall)
- σ = (32 - R - P) // 2 = 5 clocks: the slack of the tightest read window (2 MHz, 32 clocks)
- bit = max(2 (R + σ) + f, ⌈((39 + 1) f + R + σ) / 8⌉): DATA settled before the drive can see SRQ rise (low ≥ R + σ) and held until it surely has (high ≥ R + σ + f), and the byte period covers the drive's 39-cycle loop
- low = (bit - f) // 2; byte period = 8 bit; first = F + encode
- stream framing check window = [30 f + R, (40 - 1) f - P] = [256, 306] at f = 8

### Drive-bound rates

For the verification floors ([verification](verification.md)). Bytes/s =
drive Hz / period, before per-burst overhead:

| Path | Period (cycles) | 1 MHz | 2 MHz |
|---|---|---|---|
| XB read | 67 | 14 925 | 29 851 |
| XB write | 52 | 19 231 | 38 462 |
| SRQ read | 40 | 25 000 | 50 000 |
| SRQ write | byte period / f | 24 096 | 40 000 |

## IEC constants

`[iec]` values and their derivations are in [iec](iec.md#adapter-obligations).
`reset_hold_ms` = 100: far longer than any drive's reset circuit needs, and
short next to a DOS boot. `reset_settle_default_s` = 30: above the longest
stock DOS start-up, which nybulah derives from the ROMs as 28.64 s (the
1581's power-on test plus its boot-file search; nybulah `docs/hardware.md`,
"Outer limit").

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
- A constraint table, generated from the toml, maps each pair of points to
  an exact value or a bound. Example rows:

| Section | From → to | Relation | Value |
|---|---|---|---|
| x_read_f16 | detect → sample0..3 | = | `derived.x.f16.sample_clocks` |
| x_write_f8 | detect → change0..4 | = | `derived.x.f8.change_clocks` |
| xb_read_f16 | detect → sample0..3 (byte 0) | = | `derived.xb.f16.sample_clocks` |
| xb_read_f16 | loop → loop | = on every path, bank hand-off included | `send_period_clocks` |
| srq_read_f8 | detect → sample0..7; detect → first next-fall poll; fall poll period | =, =, ≤ | `sample_clocks`, `next_start_clocks`, `srq_poll_clocks` |
| srq_write_f16 | detect → first SRQ assertion; assertion → release; bit period; byte period | = | `first_clocks`, `low_clocks`, `bit_clocks`, `byte_period_clocks` |
| stream | detect → frame; detect → first fall poll; fall poll period, on every path including bank hand-offs and the unit trailer | in, ≤, ≤ | `stream_frame_check_clocks`, `stream_first_fall_poll_max_clocks`, `stream_fall_poll_clocks` |
| any | SYNC poll loop period | ≤ | `poll_clocks` |
| sniff | loop period; event → next sample | ≤ | 12, 40 |
| hs_read | release → sample | ≥ | `hs_sample_after_release_clocks` |
| iec | ready seen → CLK asserted; 8th bit → frame ack; EOI ack → CLK | ≤ (in clocks) | `[iec]` maxima × 16 |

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
   exact constraint must hold on every path. A bound must hold on the
   longest (or shortest, for ≥) path.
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
