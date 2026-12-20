# IEC bus

## Lines

The Commodore serial bus has five open-collector lines, each pulled up and
pulled low (asserted) by any device: ATN, CLK, DATA, SRQ and RESET. A line
reads asserted if any device asserts it. xumer masks use the `[lines]` bits
(ATN 0, CLK 1, DATA 2, SRQ 3, RESET 4), 1 = asserted, whatever the pin
polarity.

On the ZoomFloppy ([hardware](hardware.md#pins)) each line has an output pin
and an input pin:

- **Output**: the pin drives an open-collector inverter whose input has a
  pull-down. Pin high asserts the line. Pin low, or the pin as an input,
  releases it. At reset every pin is an input, so the pull-downs keep every
  line released until the firmware runs.
- **Input**: the pin reads the bus line through a 4.7 kΩ series resistor.
  It reads 0 when the line is asserted and 1 when it is released.

An output only asserts. Releasing a line means the adapter stops asserting
it; the line reads released only when no other device asserts it and it
has risen. The board has no pull-ups: with no powered drive on the bus,
every line reads asserted ([hardware](hardware.md#no-pull-ups-on-the-board)). The adapter treats a released line as reading released no
sooner than `budgets.rise_clocks` (1 µs) after its own release
([timing](timing.md#budgets)).

See [drive interfaces](drive-interface.md) for acknowledgement gates,
reset conditioning and the limits of the loopback measurements.

The firmware never asserts ATN together with a timed transport, never
asserts RESET except in bus_reset, raw ops and the self-test, and releases
every output at the end of every command, error, abort, timeout and
watchdog reset, except for the
[held lines between commands](#held-lines-between-commands).

## Bus reset

bus_reset (op) asserts RESET for `hold_ms` (default `iec.reset_hold_ms`,
500 ms), with every other output released, then releases it. If `settle_ms`
is nonzero it then waits, asserting nothing, until CLK and DATA both read
released. Drives assert CLK and DATA while their DOS boots, so this marks
the end of the boot. `detail` is the settle time in ms. If the lines are
still held at `settle_ms`, the status is `timeout` with the lines. The wait
services USB between polls. The host's default settle bound is
`iec.reset_settle_default_s` (30 s), longer than the slowest stock DOS boot
(see the derivation in [timing](timing.md#iec-constants)).

### Reset by state

The host library's `reset_bus` follows the boot on the lines instead of
waiting out one long bound. Measured on a 1541, a 1571 and a 1581 together
(all JiffyDOS), every boot that succeeds shows the same sequence after RESET
is released: CLK and DATA held, CLK released at 83 ms, DATA released at
1.03 s. A boot that fails (seen on the 1541, one reset in five to one in three, at
every hold from 100 ms to 2 s) shows CLK and DATA held with no change; the
next reset recovers it.

1. bus_reset with `settle_ms` 0. RESET is asserted for `hold_ms` and then
   released; its status confirms both (`lines` shows RESET released).
2. **Boot started:** `lines_wait` for CLK released, bounded by
   500 ms (about six times the measured 83 ms; a host constant,
   RESET_BOOT_CLK_MS).
   If CLK is still held at the bound, the boot did not start: record the
   attempt with its lines and go back to step 1.
3. **Boot done:** `lines_wait` for CLK and DATA released, bounded by
   `iec.reset_settle_default_s` from the release of RESET. A drive that
   is still booting holds DATA only; a timeout here fails with the lines.
4. The result reports the attempts made, the time of each milestone from
   the release of RESET, and the final lines.

Step 1 is repeated at most ten times (a host constant, RESET_ATTEMPTS); with failures independent at the measured rate (8 of 40 resets in one run), ten attempts all failing is below one in a million. If no attempt passes
step 2, `reset_bus` fails naming the held lines. With no powered drive, CLK
and DATA read released at step 2 and the boot counts as done at once.

If RESET reads asserted before the op starts (another device holds it),
the op fails with `bus_busy` and asserts nothing. With no powered drive the
settle wait cannot end, since CLK and DATA never read released, and ends
with `timeout`.

## Byte transfer (bus facts)

Roles: one talker, one or more listeners. Outside ATN the controller
(the adapter) may be the talker or the listener. Under ATN the controller
is always the talker. Bits go least significant first. DATA released = 1.

Per byte:

1. Between bytes the talker asserts CLK and the listeners assert DATA.
2. The talker releases CLK: ready to send.
3. Each listener releases DATA when ready to receive. DATA reads released
   only when all have.
4. Not EOI: the talker asserts CLK within T_NE (typically 40 µs, at most
   200 µs) of DATA released.
   EOI (last byte): the talker waits instead. A listener that sees no CLK
   for more than 200 µs takes the byte as the last, asserts DATA for at
   least T_EI (60 µs) and releases it. The talker then asserts CLK within
   T_RY (at most 60 µs).
5. For each of 8 bits: with CLK asserted the talker sets DATA to the bit,
   waits at least T_S (20 µs), releases CLK (data valid), holds at least
   T_V (20 µs), asserts CLK and releases DATA.
6. Frame handshake: a listener asserts DATA within T_F (at most 1000 µs)
   of the last bit. If none does, the talker reports a frame error.
7. Between bytes at least T_BB (100 µs).

### ATN and commands

The controller asserts ATN and CLK and releases DATA. Every device present
asserts DATA within T_AT (1000 µs). If DATA stays released, no device is
present. The controller then sends command bytes as talker (never with
EOI). After the last frame handshake it waits at least T_R (20 µs) and
releases ATN.

| Byte | Command |
|---|---|
| 0x20 + dev | LISTEN |
| 0x3F | UNLISTEN |
| 0x40 + dev | TALK |
| 0x5F | UNTALK |
| 0x60 + sa | secondary address (data channel) |
| 0xE0 + sa | CLOSE |
| 0xF0 + sa | OPEN |

Talk turnaround: after TALK and its secondary address, the controller
asserts DATA, releases CLK and then releases ATN. The addressed device
asserts CLK within T_TK (at most 100 µs) and is then the talker. The
controller is the listener.

### Public timing

Values from the serial bus timing table of the Commodore 64 Programmer's
Reference Guide, chapter 6, page 365 (public transcription:
<https://www.devili.iki.fi/Computers/Commodore/C64/Programmers_Reference/Chapter_6/page_365.html>;
the timing diagrams are on page 364). Checked against it row by row;
`[iec.public]` holds the values xumer uses.

| Symbol | Meaning | Min | Typ | Max (µs) |
|---|---|---|---|---|
| T_AT | ATN response (required) ¹ | | | 1000 |
| T_H | listener hold-off | 0 | | none |
| T_NE | non-EOI response to ready-for-data ² | | 40 | 200 |
| T_S | bit set-up, talker ⁴ | 20 | 70 | |
| T_V | data valid | 20 | 20 | |
| T_F | frame handshake ³ | 0 | 20 | 1000 |
| T_R | frame to ATN release | 20 | | |
| T_BB | between bytes | 100 | | |
| T_YE | EOI response | 200 | 250 | |
| T_EI | EOI response hold ⁵ | 60 | | |
| T_RY | talker response limit | 0 | 30 | 60 |
| T_PR | byte acknowledge ⁴ | 20 | 30 | |
| T_TK | talk-attention release | 20 | 30 | 100 |
| T_DC | talk-attention acknowledge | 0 | | |
| T_DA | talk-attention acknowledge hold | 80 | | |
| T_FR | EOI acknowledge | 60 | | |

Notes of the table: ¹ past the maximum, device not present; ² past the
maximum, an EOI response is required; ³ past the maximum, frame error;
⁴ T_V and T_PR must be at least 60 µs for an external device (one other
than the computer) to be a talker; ⁵ T_EI must be at least 80 µs for an
external device to be a listener.

### Adapter obligations

The adapter's standard serial bus follows the reference ZoomFloppy
firmware's sequences and timings exactly, because they are proven on
1541, 1571 and 1581 drives, alone and several on one bus. Where the
reference differs from the public table, the reference wins: the table's
typical bit set-up (70 µs) is too short for a 1541, which needs 72 µs or
more, so the reference uses 75 µs; its data valid time is 20 µs.

| Constant | Value | Use |
|---|---|---|
| atn_response_max_us | 2000 | after asserting CLK (and ATN), wait for any device's DATA, else `no_device` |
| talker_ready_delay_us | 40 | after that DATA, wait this long before the first ready (T_NE typical; below about 10 µs transfers become unreliable) |
| talker_bit_setup_us | 80 | per bit, CLK asserted with DATA released before the bit's DATA is written; see the window below |
| talker_data_setup_us | 2 | the bit's DATA written to CLK release |
| talker_bit_hold_max_us | 90 | most CLK held per bit, set-up plus data set-up plus poll slack ([JiffyDOS detection](#jiffydos-detection)) |
| talker_data_valid_us | 20 | CLK released per bit |
| frame_ack_wait_max_us | 2000 | after the 8th bit, wait for the listener's DATA, else `frame` |
| between_bytes_us | 100 | after a frame ack, before the next ready |
| frame_to_atn_release_us | 20 | on an error, before releasing CLK and ATN |
| ready_to_clk_max_us | 40 | as talker, DATA released (ready for data) to CLK asserted, non-EOI (T_NE max is 200) |
| turnaround_wait_max_us | 2000 | after the turnaround, wait for the device's CLK, else `no_device` |
| talker_ready_wait_max_ms | 1000 | as listener, wait for the talker to release CLK (ready to send), else `timeout` |
| eoi_detect_us | 400 | as listener, after releasing DATA: no CLK this long means EOI |
| eoi_ack_hold_us | 70 | as listener, DATA asserted to acknowledge EOI |
| bit_wait_max_us | 2000 | as listener, longest wait for any CLK edge inside a byte, else `frame` |
| listener_frame_ack_max_us | 20 | as listener, 8th bit to DATA asserted |
| listener_byte_max_us | 10000 | as listener, step 4 to the 8th bit of one byte, in all; past it `frame`. Keeps a failing byte inside `control_service_max_ms` |
| atn_gap_min_us | 1000 | from the end of one op's bus activity to the next ATN assertion |
| listener_ack_gap_us | 50 | as listener, after the frame ack, before looking for the next byte |
| eoi_talker_resume_max_us | 30 | as talker, EOI acknowledge released to CLK asserted |

### The bit set-up window

The set-up (CLK held with DATA released, before the bit's DATA) has a
floor and a ceiling set by the drives' ROM loops:

- Floor, about 74 µs (with the 2 µs data set-up): after releasing DATA
  for ready-for-data, the stock 1541 and 1571 and the JiffyDOS 1571 take
  about 70 µs before they first look for CLK released; a first bit
  released before that is missed and bit 1 is taken for bit 0. Found
  with the emulated drives running the real ROMs (72 µs fails, 74 µs
  passes). The reference firmware's comments report the same on a real
  1541: 70 µs too short, 72 µs works, 75 µs chosen.
- Ceiling, about 96 µs: the JiffyDOS 1571 at 2 MHz takes a host for a
  JiffyDOS host past that hold ([JiffyDOS detection](#jiffydos-detection));
  about 192 µs at 1 MHz.

80 µs set-up (82 µs hold) sits inside both. The emulated drives put the
floor at 76 µs on the 1571 (74 µs on the 1541), so the margin is 4 µs at
the floor and about 14 µs at the ceiling, more than crystal and poll
tolerances.

### Byte sequences

These are the bus sequences, step by step; the ops below are built from
them. "Wait" is bounded by the named constant or, where none is named, by
the command's timeout, with USB serviced between polls. Each byte's bits
and the listener's receive of a byte are timed sections with no USB
service, trace write or interrupt inside.

**Talker start (iec_listen, iec_talk, iec_atn, iec_open, iec_close, and
iec_write as talker):**

0. For an ATN phase: at least `atn_gap_min_us` since the previous op's
   last bus change (found with the emulated drives: back-to-back ATN
   phases with no gap hang a drive still leaving the previous one).
1. Wait up to 2 ms for ATN and RESET not both asserted, else `bus_busy`.
2. Release DATA; assert CLK, and ATN for an ATN phase.
3. Wait up to `atn_response_max_us` for DATA asserted, else release CLK
   and ATN and fail `no_device`.
4. Wait `talker_ready_delay_us`.

**Each byte as talker:**

1. DATA must read asserted (a listener is there), else `no_device`.
2. Release CLK (ready to send). Wait for DATA released by every listener
   (no bound but the command's timeout: T_H has no maximum).
3. For the last byte of a data phase with EOI: wait up to 2 ms for the
   listener to assert DATA (its EOI acknowledge), then up to 2 ms for it
   to release DATA.
4. Assert CLK at once: within `ready_to_clk_max_us` of seeing DATA
   released, so no listener takes a non-EOI byte for EOI.
5. Eight bits, least significant first, each: CLK held with DATA
   released for `talker_bit_setup_us`; DATA written to the bit (asserted
   for 0) and held `talker_data_setup_us`; CLK released for
   `talker_data_valid_us`; CLK asserted and DATA released together.
6. Wait up to `frame_ack_wait_max_us` for DATA asserted (frame ack), else
   `frame`.
7. Wait `between_bytes_us`.

**End of an ATN phase:**

- Talk turnaround: assert DATA and release ATN together; release CLK;
  wait up to `turnaround_wait_max_us` for the device to assert CLK, else
  `no_device`.
- Every other ATN phase (LISTEN, UNLISTEN, UNTALK, OPEN, CLOSE and
  `iec_atn`): release ATN only. CLK stays asserted and DATA keeps its
  state: the adapter stays talker, holding CLK, until the next op
  starts (talker start asserts CLK and ATN with DATA released) or a
  non-IEC op takes the bus (it first releases CLK and DATA). This is
  what the reference firmware does, and it never releases ATN and CLK
  together.
- On any error: wait `frame_to_atn_release_us`, release CLK and ATN.

**Receiving a byte is one timed section.** Steps 4 to 6 below run in
assembly with no C, USB service, interrupt or trace write inside them.
With tracing active, the section stores each CLK edge's fine time in a
fixed 16-entry buffer (two edges per bit) and the trace records are
written after the frame ack, from that buffer. The cycle checker bounds
the latency from a CLK edge to its detection (and from CLK released to
the DATA sample) below the shortest drive talker's data valid time, read
from the drives' ROMs, with tracing on and off. Found at stage 2 on
hardware: with the receive in C and trace records written between edges,
an active trace of a 1571 status read lost a bit (`frame`), while the
same reads untraced passed.

**Each byte as listener (iec_read):**

1. Wait up to `talker_ready_wait_max_ms` for CLK released (talker ready
   to send), else `timeout`. If the previous byte was EOI, end.
2. Release DATA (ready for data).
3. Wait up to `eoi_detect_us` for CLK asserted. If CLK is still released,
   the byte is EOI: assert DATA for `eoi_ack_hold_us`, release it.
4. Wait up to `bit_wait_max_us` for CLK asserted.
5. Eight bits, each: wait up to `bit_wait_max_us` for CLK released, read
   DATA (released is 1), wait up to `bit_wait_max_us` for CLK asserted.
   Any wait that runs out, or the byte passing `listener_byte_max_us`
   from step 4, gives `frame`.
6. Assert DATA (frame ack) within `listener_frame_ack_max_us` of the 8th
   bit. DATA stays asserted until step 2 of the next byte.
7. Wait `listener_ack_gap_us`. End at in_len bytes or after the EOI byte.

### JiffyDOS detection

A JiffyDOS drive takes a host for a JiffyDOS host when, while receiving a
byte under ATN, CLK stays asserted too long before a bit: it then checks
whether the 7 bits so far match its own LISTEN or TALK address, and if so
pulses DATA, sets a flag that only the next ATN clears, and serves that
LISTEN or TALK with the JiffyDOS protocol instead of the standard one. A
standard host then sees a TALK whose talker never becomes ready: the
JiffyDOS talker leaves CLK asserted and DATA released and waits for the
host. Read from the drives' ROMs on the test bench (JiffyDOS 5.0 1541,
6.0 1571 and 1581):

| Drive | Wait before detection | Where |
|---|---|---|
| 1541 | about 192 µs | bit-wait loop $E9EC–$E9FD, X = $0C, 16 cycles a pass; check at $F674 |
| 1571 at 1 MHz | about 192 µs | loop $B140–$B151, check at $B3A8, last bit only |
| 1571 at 2 MHz | about 96 µs | the same loop at twice the clock |
| 1581 | about 195 µs | loop $E03B–$E046, X = $1A, 15 cycles a pass at 2 MHz; check from $E05C |

Each bit runs: CLK asserted with DATA released; DATA written to the
bit's value `talker_data_setup_us` before CLK is released; CLK released
for `talker_data_valid_us`; CLK asserted and DATA released together, which
starts the next bit. DATA never changes in the first part of the hold:
every listener is still waiting to see DATA released (all listeners
ready), and a drive whose poll loop misses a short release loses the
byte. Found at stage 2 on hardware: writing bit 0's DATA together with
the first CLK assertion gave a frame error on every drive.

So every bit the adapter sends keeps CLK asserted for at least
`talker_bit_setup_us` and at most `talker_bit_hold_max_us` (CLK asserted to
CLK released), on every byte, under ATN or not. The reference ZoomFloppy
firmware holds 75 µs. The whole byte, from the first bit's CLK assertion
to the eighth bit's release, is one timed section in assembly with the
data bits written from the byte: no C, trace write, USB service or
interrupt between bits, and the cycle checker bounds every hold
([timing](timing.md)). Trace records for the byte's edges are written
after the byte from the section's known schedule.

Found at stage 2 on hardware: the C bit loop held CLK 175–317 µs per bit
under ATN, and after 100–300 memory-reads a drive took the adapter for a
JiffyDOS host and left CLK held.

A talker left holding CLK after a failed or timed-out read is recovered
with ATN and UNTALK (ATN clears the drive's JiffyDOS flag and ends its
wait), then a reset by state if a line stays held.

Waits outside a byte that have no bus maximum (a listener holding off, a
talker preparing data) are bounded only by the command's timeout. They
service USB between polls. Minima are enforced with the hardware timer,
never with instruction counts. The paths with response maxima
(ready_to_clk, eoi_talker_resume, listener_frame_ack) are timed sections in
assembly, and the cycle checker bounds them ([timing](timing.md)).

### Op semantics

RESET or ATN held at entry can give bus_busy. The adapter rejects
devices above 30, listen/talk secondaries above 31 except 0xFF (none),
open/close channels above 15 and iec_atn after values above 2.
The host accepts devices 4–30 and secondaries 0–15. After release,
allow `rise_clocks` before testing that line. Apply `between_bytes_us`
within each ATN or data phase only.

| Op | Bus sequence |
|---|---|
| iec_listen dev sa | ATN: LISTEN dev, then 0x60+sa unless sa = 0xFF. Release ATN, stay talker (CLK asserted) |
| iec_talk dev sa | ATN: TALK dev, 0x60+sa (unless 0xFF). Turnaround: wait up to turnaround_wait_max_us for CLK, else `no_device` |
| iec_unlisten | ATN: UNLISTEN; release ATN, stay talker (CLK asserted) |
| iec_untalk | ATN: UNTALK (talker start released the listener's DATA); release ATN, stay talker (CLK asserted) |
| iec_open dev sa name | ATN: LISTEN dev, 0xF0+sa; release ATN; send name with EOI on its last byte (none if empty); ATN: UNLISTEN; release ATN, stay talker |
| iec_close dev sa | ATN: LISTEN dev, 0xE0+sa; ATN: UNLISTEN; release ATN, stay talker |
| iec_write data | as talker, send data; EOI on the last byte if `eoi_last` |
| iec_read | as listener, receive until EOI (status flag EOI) or in_len bytes |
| iec_atn bytes after | ATN: the bytes; then stay talker (0), turn around (1), or end the sequence (2): ATN released, CLK held as after 0 |

ATN in the ops is controller-asserted; if ATN reads asserted before an op
starts, the op fails with `bus_busy`. On a bus with no powered drive this
is what every IEC op gets; the host reports it as "bus unpowered: no
pull-ups" when the status's bus lines show ATN, CLK and DATA asserted.

### Presence

Before releasing CLK as talker for each byte, check that a listener
holds DATA. Report `no_device` if DATA is released, including at the
secondary address after an unaddressed primary.

A device is present if, after iec_talk dev 15, it asserts CLK within
`turnaround_wait_max_us`. The host probe reads the
status channel to EOI and sends UNTALK
([host-api](host-api.md#dos-helpers)).

## Raw line access

| Op | Behaviour |
|---|---|
| lines_set mask value | for each line in mask, assert (1) or release (0) the adapter's output. Others unchanged. Outputs stay as set after the command |
| lines_wait mask value | poll until `(bus & mask) == value`, servicing USB between polls, or `timeout` |
| release_time line hold_us | assert the line, hold hold_us, release, count clocks until the input reads released (a poll every `poll_clocks`, 6), up to 4096 µs |
| lines (management) | bus lines and adapter outputs, read between timed sections |

Raw ops are refused by the host library unless the adapter was opened with
`raw=True` ([host-api](host-api.md)). The firmware does not gate them.

## Held lines between commands

Two things leave an adapter output asserted after a command:

1. lines_set, until the next command, abort, reboot, enter_dfu or a
   watchdog reset.
2. The IEC role. After a successful iec op the adapter keeps CLK asserted
   as talker (after every ATN phase but TALK's) or DATA asserted as
   listener (after TALK), so that the next iec op continues the
   transaction; releasing it would let the drive time out and take EOI.
   While the adapter holds CLK a drive's CLK cannot be seen on the bus;
   the next ATN phase ends a drive left talking. Only an iec op continues from it. Any
   other command, any error status, abort, reboot, enter_dfu and a
   watchdog reset release it first.

Every other command starts by releasing both, so it never inherits a
leftover line.
