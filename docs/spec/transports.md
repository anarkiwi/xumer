# Transports

Fast transports move bytes between the adapter and code that a client
(nybulah) has uploaded to a drive. The drive code, its command format and
its block checks belong to the client. xumer moves bytes and meets the line
timing. Drive behaviour below is from nybulah's drive code (the file is
named in each section). Offsets come from `spec/xumer.toml` `[drive.*]`,
`[budgets]` and `[derived.*]`. Their formulas are in [timing](timing.md).

None of these transports touches ATN, so DOS drives sharing the bus stay
idle (a DOS drive enters its bus code only on ATN). Inside drive code the
drive keeps its ATN acknowledge output in the state that leaves DATA
released while ATN is released.

| Transport | Lines | Clocking | Drives | Caps |
|---|---|---|---|---|
| handshake | CLK, DATA | every bit acknowledged | 1541, 1571, 1581 | handshake |
| XB | CLK, DATA | drive schedule per burst of ≤ 64 bytes | 1541, 1571, 1581 | xb, xb2 |
| SRQ | SRQ, DATA (+ CLK for go and SYNC) | drive CIA shift register | 1571, 1581 | srq, srq2 |
| SRQ stream | SRQ, DATA, CLK (metadata) | drive CIA shift register, no flow control | 1571 at 2 MHz, 1581 | stream |

The `clk2` flag selects the 2 MHz schedule (f = 8). A 1581 always runs at
2 MHz. A 1571 runs at whichever clock its DOS left it at, which the client
reads and passes.

There is no per-byte timed transport. nybulah's X transport
(`drive/proto_x.inc`, one go and SYNC per byte) runs on the same drives
and lines as XB, and XB moves any length from 1 byte with one go and SYNC
per burst of up to 64, so X adds firmware and checker work without serving
a case XB does not. XB uses the same open and close.

## Common rules

### Timed sections

Every burst of XB and SRQ, and the stream, runs as a timed section:
hand-written assembly, interrupts disabled, no USB servicing, cycle counts
verified by the checker ([timing](timing.md#cycle-checker)). Offsets are
counted in clocks from **detection**: the first poll that sees SYNC after a
poll that saw the line released.

### Go, SYNC and slices

Used by XB, SRQ and the stream:

1. The adapter makes sure it can complete the whole burst without
   USB (below), disables interrupts and asserts go.
2. It polls the SYNC line at most every `poll_clocks` (6): first for
   released, then for asserted. That poll is detection.
3. If there is no detection within `slice_ms` (20 ms), it releases go and
   keeps polling for `grace_cycles` (21) drive cycles. A drive that read go
   just before the release asserts SYNC within 18 cycles
   (`drive.go_to_sync_max_cycles`), and that detection is served normally.
   Otherwise the adapter enables interrupts, services USB, and asserts go
   again unless the command's timeout has passed (`timeout`). The status
   flag `retracted` records that this happened.
4. Go is released at `found_clocks` (2) after detection, by the first
   output write: in a read the go line is released, in a write the first
   pair replaces it.
5. Go is released whenever the adapter is not inside a burst, so a
   host that stops leaves the drive waiting in a loop its own watchdog
   ends (1 s inside a command, 10 s between commands; half at 2 MHz).

### USB readiness

- Read bursts start only when both IN banks are free (64 bytes of room).
- Write bursts of k bytes start only when the bytes are already in the OUT
  banks: for k ≤ 32 the current bank holds at least k bytes; for k > 32 the
  current bank holds 32 and both banks are full. If the bytes do not
  arrive within the command timeout: `out_underrun`.
- Bank hand-offs inside a burst (after byte 31) are at a fixed point of the
  loop. Every path through the byte loop has the same cycle count.

### Errors

| Event | Status | Lines after |
|---|---|---|
| no SYNC within the command timeout | `timeout`, count = bytes completed | all released |
| SRQ next byte not seen | `sync_lost`, count = bytes completed | all released |
| OUT data missing | `out_underrun` | all released |
| bit error | none at adapter level; the client's block check finds it | |
| abort | ([errors](errors.md#abort)) | all released |

The adapter never retries a byte on its own. A partial transfer reports
its count, and the IN data so far is delivered.

## Handshake

Drive side: `drive/proto_s1.inc`, built for 1541/1571 and with `M1581` for
the 1581. Self-clocked: every bit is acknowledged, so there are no adapter
schedules and the transport works at any drive clock. While the session is
open the adapter holds CLK between commands
([iec](iec.md#held-lines-between-commands)).

Idle (session open): adapter asserts CLK, drive asserts DATA.

**hs_open** (the drive has just started its code):

1. Wait for CLK asserted with DATA released. A DOS drive never asserts CLK
   alone, so this is the drive saying it is ready.
2. Assert DATA.
3. Wait for CLK released (the drive dropped it).
4. Assert CLK, then release DATA.
5. Wait for DATA asserted (the drive took it). The session is open.

**hs_write**, per byte, most significant bit first. Per bit:

1. Set the adapter's DATA output to the bit (asserted = 1), then release
   CLK.
2. The drive sees CLK released, releases its DATA, samples DATA 4 cycles
   later (asserted = 1) and asserts CLK.
3. Wait for CLK asserted, then invert the adapter's DATA output.
4. The drive sees DATA differ from its sample and releases CLK.
5. Wait for CLK released, then assert CLK and release DATA.
6. Wait for DATA asserted (the drive saw CLK and took DATA).

Step 2 needs DATA released by the adapter (bit 0) to read released within 4
drive cycles of the drive's release: 2 µs at 2 MHz, which the 1 µs rise
budget covers.

**hs_read**, per byte, least significant bit first. Per bit:

1. The drive, seeing CLK asserted, releases DATA and asserts its CLK if
   the bit is 1, in one write.
2. Wait for DATA released. Release CLK, wait `hs_sample_after_release_clocks`
   (16, the rise budget), then sample CLK: asserted = 1.
3. Assert DATA (acknowledge).
4. The drive inverts its CLK.
5. Wait for CLK to read the opposite of the sample, then release DATA.
   This confirms the sample: a wrong sample leaves the wait unsatisfied
   and the command times out.
6. The drive sees DATA released and asserts DATA, releasing CLK.
7. Wait for DATA asserted, then assert CLK.

**hs_close**: release CLK and DATA. The client sends its quit command
first, and the drive releases its lines on exit.

Waits poll the lines and service USB between polls. They are bounded only
by the command timeout. The sample in hs_read step 2 is the only timed
point. It is a short assembly section, and the checker verifies that the
sample comes at least 16 clocks after the release.

## Open and close

Drive side: `drive/proto_x.inc` (`open`, `close`), shared by nybulah's XB
and SRQ monitors. CLK and DATA only; idle: both released.

**fast_open** (the drive has just started its code): wait for CLK asserted
alone, assert DATA, wait for CLK released, release DATA. The drive then
waits for DATA released and the bus is idle.

**fast_close** (after the client sent its quit command): wait for CLK
asserted (the drive is leaving), assert DATA, wait for CLK released (the
drive released everything), release DATA.

Both are waits that service USB, bounded by the command timeout.

## XB

Drive side: `drive/proto_xb.inc` and `drive/burst.inc`. Model:
`nybulah/simx.py` (`BurstTiming`). CLK and DATA only. Idle: both
released. Go is DATA asserted. SYNC is CLK asserted by the drive at t = 0.
One go and SYNC per burst of up to 64 bytes. After SYNC the drive runs a
branch-free loop with a fixed period per byte, and the adapter follows it
open loop to the end of the burst. Each bus slot carries two bits as
(DATA, CLK), asserted = 1; the slots and their bits are in the schedule
below.

Bursts: the adapter cuts each transfer into 64-byte bursts from its start.
The drive ends its bursts at 64-byte aligned drive addresses, so the client
moves the unaligned head of a block as a transfer of its own. The final
burst is the remainder.

Drive schedule (drive cycles after the SYNC write; byte i adds i periods):

| | P0 | P1 | P2 | P3 | end | period |
|---|---|---|---|---|---|---|
| read: drive writes | 14 (b1,b3) | 26 (b5,b7) | 50 (b0,b2) | 62 (b4,b6) | release 74 after the last byte | 67 |
| write: drive reads | 12 (b5,b7) | 20 (b4,b6) | 30 (b1,b3) | 38 (b0,b2) | CLK released at 6 | 52 |

**xb_read**, per burst of n: both IN banks free; assert go; detect; release
DATA at `found_clocks` (2); for byte i sample at
`sample_clocks[k] + i × send_period_clocks` (f = 16: 325 613 901 1093,
period 1072; f = 8: 165 309 453 549, period 536).

**xb_write**, per burst of n: bytes buffered; assert go; detect; P0 of byte
0 at `change_clocks[0]` (2); for byte i, P1-P3 at `change_clocks[1..3] +
i × recv_period_clocks`, P0 of byte i + 1 at `change_clocks[4] + i ×
period`, and after the last byte release both at `change_clocks[5] + (n-1)
× period` (f = 16: 2 244 388 532 804 672, period 832; f = 8: 2 116 188 260
396 336, period 416).

Smallest slack (read / write): f = 16 5.31 / 2.81 µs; f = 8 2.31 / 1.06 µs.
With the adapter clock off by `ppm_design` (200 ppm) over a 64-byte burst:
4.45 / 2.15 µs and 1.88 / 0.73 µs.

## SRQ

Drive side: `drive/proto_srq.inc` and `drive/burst.inc`. Model:
`nybulah/simsrq.py` (`SrqTiming`). Bytes travel through the drive's CIA
shift register: CNT on SRQ, SP on DATA, most significant bit first,
non-inverting (SP = 1 leaves DATA released; CNT low asserts SRQ). The CIA
runs at its fastest shift clock, one CNT phase per 2 drive cycles. Open and
close are [fast_open and fast_close](#open-and-close).

After an SRQ session the client sends UNLISTEN before other IEC traffic. An
idle 1571 or 1581 that sees SRQ clocking can set its fast-serial flag,
which DOS clears only on UNLISTEN or UNTALK. The same traffic can switch an
idle 1571 to 2 MHz.

**srq_read** (drive → adapter). Go is CLK asserted. The drive writes a byte
to the shift register every `sr_period_cycles` (40), open loop. CNT falls
at the start of each bit and rises mid-bit. The first fall of a byte is
SYNC (SRQ released then asserted).

Per burst of up to 64 bytes:

1. Both IN banks free. Assert CLK (go). Detect the first SRQ fall with the
   go/SYNC rules.
2. Release CLK at `found_clocks` (2).
3. Sample DATA at `sample_clocks[j]` for bit 7-j (f = 16: 37 101 165 229
   293 357 421 485; f = 8: 21 53 85 117 149 181 213 245). Released = 1.
4. From `next_start_clocks` after this byte's detection (541 / 273), poll
   SRQ every `srq_poll_clocks` (5): first released, then asserted. That is
   the next byte's detection. After `next_polls` polls (137 / 69) without
   it: `sync_lost`.

Each byte is timed from its own first fall, so drift does not accumulate.
The drive's gap from a byte's last CNT rise to the next byte's first fall is
`sr_period - 30` = 10 cycles at any CIA start delay, inside the adapter's
window [`gap_min_cycles`, `gap_max_cycles`] = [7, 14].

**srq_write** (adapter → drive). Go is DATA asserted. SYNC is CLK asserted
by the drive at t = 0, released at 6, as XB writes. The drive's CIA shifts
DATA in on each rising SRQ. Its loop reads each byte within
`recv_loop_cycles` (39), and it leaves for DOS after `recv_empty_polls`
(255) polls with no byte.

Per burst of n bytes (bytes buffered): detect SYNC, then for byte i, bit k
(most significant first), at `first_clocks + i × byte_period + k × bit`:
assert SRQ with DATA asserted if the bit is 0 and released if 1. Release SRQ
`low_clocks` later, with DATA unchanged. One bit period after the last
SRQ assertion of the burst, release DATA.

| | f = 16 | f = 8 |
|---|---|---|
| first (found; the first bit's port value is built before go) | 2 | 2 |
| bit, SRQ low / high (clocks) | 83, 33 / 50 | 50, 21 / 29 |
| byte period | 664 (drive loop bound) | 400 (bit timing bound) |
| set-up / hold / loop slack | 1.06 / 1.13 / 0.5 µs | 0.31 / 0.31 / 4.0 µs |
| smallest read slack | 1.31 µs | 0.31 µs |

## SRQ capture stream

Drive side: `drive/stream.s` (1571 at 2 MHz) and `drive/mfmstream.s`
(1581). Model: `nybulah/simsrq.py` (`srq2_stream`). The USB framing is
xumer's own ([below](#framing-on-usb)). The drive sends every byte it
reads from the disk through the shift register as it arrives, with no flow
control. The adapter forwards it to USB. f = 8 only (`clk2` required).

### Line behaviour

- Go: CLK asserted by the adapter. The drive starts after it sees go; if
  it never does, it returns `ST_NOGO` to the client without streaming.
- The first SRQ fall is detected with the go/SYNC rules. The adapter
  releases CLK at `found_clocks` (2).
- Each byte: DATA sampled at the SRQ read offsets (21 … 245). The drive
  asserts CLK from at least 2 cycles before a metadata byte's shift register
  write until at least 14 cycles after it, and releases it at least 2
  cycles before the next data byte's write. CLK sampled together with bit 7
  (the first sample, 4 to 14 drive cycles after the write) marks a
  **metadata** byte. CLK released marks a data byte.
- Framing check: one poll at a clock in `stream_frame_check_clocks`
  [256, 306] after detection must see SRQ released. Earlier, the byte
  cannot have finished (30 cycles × 8 + rise). Later than 306, the next
  byte (40 cycles after) could already have started.
- The next fall is polled every `stream_fall_poll_clocks` (6), the first
  poll no later than clock 306. No fall within `stream_gap_us` (20 ms):
  timeout. The 1571 stream sends a byte at least every byte time while the
  disk turns, and inside a sync a timestamp at least every 256 cycles. The
  1581 stream sends a keepalive metadata byte inside the same bound
  (`ADAPTER_GAP_US` in `drive/mfmstream.s`, which must equal
  `budgets.stream_gap_us`).

### Framing on USB

The IN data is a sequence of 64-byte **units** (`[stream]`). Each unit is
both banks, written in order and handed to USB as each bank fills. A unit
is either a data unit or the terminal unit, which is always the last.

Data unit:

| Offset | Size | Field |
|---|---|---|
| 0 | 55 | payload: drive bytes in arrival order, data and metadata mixed |
| 55 | 7 | metadata bitmap: bit i (byte 55 + i // 8, bit i % 8, least significant first) is 1 when payload byte i is a metadata byte; bit 55 is 0 |
| 62 | 1 | seq: the unit's number modulo 256, 0 for the first unit |
| 63 | 1 | tag: the number of valid payload bytes, 1-55 |

Every data unit holds 55 valid payload bytes except the last data unit
before the terminal unit, which may hold fewer. Its unused payload bytes
and bitmap bits are 0.

Terminal unit (multi-byte fields little endian):

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | status (`[stream.end]`, below) |
| 1 | 3 | reserved, 0 |
| 4 | 4 | payload count: valid payload bytes in all data units |
| 8 | 4 | metadata count: bitmap bits set in all data units |
| 12 | 4 | data units sent before this one |
| 16 | 46 | reserved, 0 |
| 62 | 1 | seq, continuing the data units' sequence |
| 63 | 1 | tag `stream.tag_end` (0xFF) |

Tags 0 and 56-254 are never sent. A metadata byte's position is the
number of data bytes before it in the stream.

Terminal status (`[stream.end]`):

| Code | Name | Condition |
|---|---|---|
| 0 | done | a drive end metadata byte (`drive.stream.drive_end`: 0x40, 0x44, 0x48) was delivered |
| 1 | overrun | a byte needed a bank and neither was free. That byte is lost |
| 2 | framing | SRQ still asserted at the framing check. That byte is not delivered |
| 3 | timeout | no SRQ fall within `stream_gap_us` (20 ms) after a byte |
| 4 | truncated | a byte needed a new data unit and only the terminal unit's room was left in `in_len`. That byte is not delivered |

On any end the adapter completes the current data unit if it holds any
payload (unused bytes 0, tag = its count), then sends the terminal unit.
This tail is not timed: after an overrun it waits for banks with USB
serviced. `in_len` is a multiple of `stream.in_len_multiple` (64) and at
least `stream.in_len_min` (128), one data unit and the terminal unit;
otherwise `bad_request`. The IN data then ends as any IN data does: a ZLP,
since it is a multiple of 32, unless it is exactly `in_len`. Then the status
block: code `ok` when the terminal status is done, `stream_end` otherwise;
detail = the terminal status; count = IN bytes sent, units × 64. If no
first fall arrives within the command timeout: `timeout`, no units at all.

Metadata values come from the drive code. The host decodes them; the
adapter only compares metadata bytes with `drive.stream.drive_end`:

| Value | Meaning |
|---|---|
| `%tttttt01` / `%tttttt10` / `%tttttt11` | 1571 sync start / continue / end with a timestamp |
| 0x04 | start |
| 0x08 | index (1571); 1581 records use 0x0C, 0x14, 0x1C and `%dddddd01` chunks |
| 0x40 / 0x44 / 0x48 | drive end: done / no index (1571) or command timeout (1581) / ATN seen |

#### Decoding

The host decodes a stream with whole-array operations and no per-byte
loop: view the IN data as rows of 64. The last row is the terminal unit
(tag 0xFF), every other row a data unit (tag 1-55, only the last of them
below 55). The seq column must step by 1 modulo 256 from 0. Unpack the
seven bitmap bytes of each row into 56 flags, least significant bit first,
and keep the first 55. A payload byte is valid when its column is below its
row's tag. The valid payload bytes in row order are the drive's bytes;
their flags split them into data and metadata. A metadata byte's position
is the running count of data flags before it. The terminal unit's counts
check the result: payload count = sum of tags, metadata count = flags set,
units = data rows.

#### Design

Each point below weighs one of: the 176 bytes of endpoint memory, the
cost per byte in the timed loop, unambiguous end and error reporting,
recovery from a lost packet, and numpy parsing in both host clients.

- **Endpoint memory.** A unit is exactly both banks of the IN endpoint
  (`usb.banks` × `usb.bank_bytes`), which the memory allows
  ([usb](usb.md#endpoints)). Bytes go straight to the endpoint FIFO as
  they arrive; nothing is staged in the 1 KiB of SRAM.
- **Cost per byte.** The work per byte is the same whatever the byte:
  store it in the FIFO and shift the CLK sample into the bitmap. Nothing
  expands, so every path through the byte loop has one length, which the
  cycle checker requires ([timing](timing.md#cycle-checker)). The bank
  hand-off after payload byte 31, and the trailer and hand-off after
  payload byte 54, run between the byte's last sample and its framing
  check, and the checker verifies them on every path.
- **Trailer, not header.** The FIFO is written in order, and a unit's
  bitmap is known only after its last byte.
- **Fixed overhead.** 9 bytes of every 64 are framing, so the USB rate is
  64/55 of the drive's: at most 58 182 bytes/s for one byte per 40 cycles
  at 2 MHz, whatever the data. An escape scheme would cost nothing on most
  bytes but double the 0x00 runs of MFM data, and its worst case sets the
  bank budget.
- **End and errors.** The terminal unit is always the last row and cannot
  be mistaken for data (tag 0xFF). It carries the status and three counts,
  so a short or damaged stream fails the count checks rather than parsing
  as a shorter one. The status block repeats the status for hosts that
  read only it.
- **Lost data.** USB bulk transfers are checked and retried by the host
  controller, so packet loss shows as a transfer error, which ends the
  stream on the host. Host transfers are whole units (`stream_transfer_bytes`
  is a multiple of 64), so rows never misalign. The seq byte detects a unit
  missing for any other reason, such as a host bug that drops a transfer,
  and locates it; the counts in the terminal unit confirm it.
- **numpy.** Fixed 64-byte rows make the parse a reshape, a bit unpack,
  a mask and a cumulative sum ([decoding](#decoding)), the same in nybulah
  and jennings-handler.

### Stop

On any end other than done, the adapter stops the drive through ATN: it
asserts ATN for at least `atn_hold_min_us` (8624 µs), then keeps it until
SRQ has stayed released for `atn_quiet_us` (1000 µs), and at most until
`atn_hold_max_us` (29 624 µs), then releases it. The drive checks ATN at
least once per 256 bytes. At the slowest rate (zone 0, 4 µs cells, at
285 rpm) that is 256 × 8 × 4 × 300 / 285 = 8623.2 µs, rounded up. The drive
then sends its ATN end, restores its CIA and port state, and returns to the
client. The hold is not a timed section, and USB is serviced during it.

The host stops a stream early by ceasing to drain IN: the adapter ends
with overrun within two bank times (at most 55 payload bytes, 1.1 ms at
one byte per 20 µs) and stops the drive. The stream does
not service control requests while it runs, so abort waits for that end.

### Host side

The host keeps `stream_inflight` (8) bulk IN transfers of
`stream_transfer_bytes` (a multiple of 64) queued so the two banks never
wait for the host. Transfers complete in order. The one that ends with the
ZLP, or reaches `in_len`, ends the stream; its last unit is the terminal
unit. The next holds the 16-byte status, and the remaining queued transfers
are cancelled.
