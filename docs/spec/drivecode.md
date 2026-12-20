# Drive code

Stage 3 ([verification](verification.md#stage-3-transports-per-drive-model))
runs nybulah's drive programs through xumer's transports. This page states
what the verify tool needs to do that: what the drive code directory
holds, how to start a monitor, the monitor's commands and block check,
how to change a 1571's clock, how to leave, and how to run a stream.

The programs are data to xumer. The tool loads their bytes where the
manifest says and never inspects or changes them. Every fact here is from
nybulah (Apache-2.0); each section names its source files. Addresses are
drive addresses. Multi-byte fields are little endian.

## The directory

`nybulah drivecode --out DIR` (nybulah/dcexport.py) writes the programs
and a manifest named manifest.json into DIR. The manifest is a JSON
object: `format` (1) and `programs`, a list with one object per program:

| Field | Meaning |
|---|---|
| `file` | the program's file name in DIR |
| `sha256` | SHA-256 of the file, lower-case hex. The tool refuses a file that does not match |
| `size` | the file's length in bytes |
| `model` | `1541`, `1571` or `1581`: the drive it is built for |
| `transport` | `xb` or `srq`: the monitor it runs under; `stream` for a stream program |
| `clock` | the drive clocks it runs at, a list of MHz values: [1], [2] or [1, 2] |
| `target_mhz` | required for clock programs, the clock selected on return (1 or 2). Regenerate older exports before stage 3. |
| `purpose` | `monitor`, `clock` (the 1571 clock switch), `prep` (head and motor routines a stream needs) or `stream` |
| `load` | address of the file's first byte |
| `entry` | the lowest address in `entries` |
| `entries` | name → address of each routine a J command may call |
| `segments` | list of `{address, offset, size}`: file bytes offset to offset + size - 1 go to address. Most programs have one segment; a program larger than its first area has a second |
| `params` | name → address of each parameter byte the host writes before a call |

The tool takes every address from the manifest. The table below shows the
programs and the layout of the current build; the per-program sections
say what the names mean.

| File | Model | Purpose | Segments | Entries | Params |
|---|---|---|---|---|---|
| monitor_xb.bin | 1541 | monitor | 0x0500 | monitor 0x0500 | |
| monitor_s4.bin | 1571 | monitor | 0x0500 | monitor 0x0500 | |
| monitor_s4_1581.bin | 1581 | monitor | 0x0500 | monitor 0x0500 | |
| clock1_1571.bin, clock2_1571.bin | 1571 | clock | the first address after monitor_s4.bin | clock (= load) | |
| seek_1571.bin | 1571 | prep | 0x0300, 512 bytes | prep 0x0300 | pbset 0x60, side 0x61, steps 0x62, stepms 0x63, settle 0x64 |
| stream_1571.bin | 1571 | stream | 0x0300 (512 bytes), the rest at 0x0060 | stream 0x0300 | revs 0x0060, ticks 0x0303 |
| mfm_1581.bin | 1581 | prep | 0x0300 (512 bytes), the rest at 0x0782 | sense, motor, side, restore, seek, index, readaddr, readsec, writesec, writetrk, settrk at 0x0300 + 3k | arg, sec, cnt, cyl, flags, tmo, buf (2), len (2): a 10-byte block after a tag |
| mfmstream_1581.bin | 1581 | stream | 0x0300 (512 bytes), the rest at 0x0782 | stream 0x0300 | list, tmo (16 bytes after list) |

Layout rules the build keeps (nybulah's tests check them on the exported
files):

- A monitor fits 0x0500-0x07FF.
- The clock switch ends at or below 0x0800.
- The first segment of every helper and stream program ends at or below
  0x0500, so loading one never overwrites the monitor.
- The 1571 stream's second segment is zero page and starts at revs.
- The 1581 programs' second segment starts at or after the end of
  monitor_s4_1581.bin. It fits only beside that monitor.

Loading: a monitor goes in with `write_memory` before it runs. Every other
program goes in with the monitor's W command (below), one W per segment.
The second segment of a program is part of it, so it is
loaded every time the program is.

## Starting a monitor

Sources: nybulah/monitor.py (Monitor.start, Monitor.dos_clock),
nybulah/fastx.py (`XLink.open`), drive/monitor.s, drive/proto_xb.inc,
drive/proto_srq.inc.

1. **Pick the monitor** by the model from `drives()`: 1541 monitor_xb.bin
   (XB), 1571 monitor_s4.bin (SRQ), 1581 monitor_s4_1581.bin (SRQ).
2. **Find the clock.** A 1541 runs at 1 MHz and a 1581 at 2 MHz. For a
   1571, read one byte at 0x180F (VIA1 port A, no handshake) with a
   memory-read before uploading: bit 5 set means DOS runs it at 2 MHz. The
   monitor starts at that clock. Every XB and SRQ op of the session uses
   `clk2` to match, until a clock switch changes it.
3. **Upload** the monitor at 0x0500 with `write_verified` (DOS memory-write
   commands, read back with memory-reads). nybulah uploads through its adapter library, so it fixes no
   chunk size. The monitor reads none of its own bytes until it runs, so
   any chunk size DOS accepts works. The whole image must be in place
   before step 4.
4. **Execute** at 0x0500 (`execute`, DOS memory-execute). On entry the
   monitor masks interrupts, saves zero page 0x30-0x36 and its timer
   state, and on a 1541 or 1571 also DOS's listen and talk addresses
   (0x77, 0x78). Every exit restores all of them.
5. **Wait for ready.** Release ATN, CLK and DATA and poll the lines. Ready
   is CLK asserted by the drive. A DOS drive never asserts CLK alone.
   nybulah waits up to 2 s.
6. **Bus not idle.** When CLK is seen, or when the wait ends without it,
   DATA or ATN asserted means another device holds the bus. nybulah raises
   BusNotIdle. CLK never asserted with DATA and ATN released is a
   handshake timeout. After either failure nybulah resets the bus and waits
   until the drive answers its status channel.
7. **Open** with fast_open ([transports](transports.md#open-and-close)).
   nybulah sets its adapter's transfer timeout to the 10 s idle window
   here. The monitor then waits for its first command.

## Commands

Sources: drive/burst.inc, drive/proto_xb.inc, drive/proto_srq.inc,
nybulah/fastx.py (`XBLink`, `SrqLink`, `xsum`, `xbsum`).

XB and SRQ carry the same commands. A command is one host-to-drive
transfer of 5 bytes: address low, address high, length low, length high,
op (an ASCII letter). The drive takes it into zero page 0x30-0x34.

| Op | Address, length | The drive then | Response, 3 bytes |
|---|---|---|---|
| R (0x52) | addr, len | sends len bytes from addr | s1, s2, 0x52 |
| W (0x57) | addr, len | receives len bytes and stores them from addr | s1, s2, 0x57 |
| J (0x4A) | routine address; length ignored (nybulah sends 0) | calls the routine, which returns with RTS | the routine's A, X, Y |
| Q (0x51) | ignored (nybulah sends 0) | runs the exit handshake and returns to DOS | none |

Any other op, including the 0 that a truncated command leaves, is ignored.
The drive sends nothing and waits for the next command.

**Data.** The drive moves data in bursts that end at 64-byte aligned
drive addresses. The host therefore moves a block of len bytes at addr as
two transfers: first min(len, 64 - addr mod 64) bytes, then the rest, which
the adapter cuts into 64-byte bursts from its start
([transports](transports.md#xb)). A len of 0 moves no data and still gets
the response. nybulah moves at most 8 KiB (0x2000) per command and splits
longer reads and writes into 8 KiB commands.

**Response.** One 3-byte drive-to-host transfer after the data (the
drive's response buffer never crosses a 64-byte boundary). It must start
within the command window ([watchdog](#watchdog)).

**Block check.** s1 and s2 are 8-bit sums that start at 0 for each
command. They run over the 5 command bytes, then the len data bytes in
transfer order. For each byte b:

- s1 = s1 + b + d (mod 256), with carry c out of that addition;
- s2 = s2 + s1 + c (mod 256), using the new s1.

d is 0 for every byte the drive receives (command bytes and W data) and
for every byte an SRQ monitor sends. For a byte an XB monitor sends (R
data), d is bit 3 of b.

In closed form: let T_k be the sum of b + d over the first k bytes and n
the byte count. Then s1 = T_n mod 256 and s2 = (Σ_{k=1..n} (T_k mod 256)
+ ⌊T_n / 256⌋) mod 256.

The host computes the same two values and compares them with the
response's first two bytes. nybulah does not check the third. On a
mismatch nybulah repeats the whole command (command, data and response) up
to 3 more times, then fails. A mismatched R block's data is discarded.
xumer's monitor client treats an R whose IN data was lost (`InDataLost`)
as a mismatch: it reads the rest of the block and the response, then
repeats the command.

### Stage 3 transfers

Steps 3.1 and 3.2 move blocks with these commands, each block one W or R
of 8192 bytes at one address with its response checked, as nybulah's
bench does (nybulah/bench.py: a W of the block, then R of it, default
address 0x8000). The check proves the transfer, so the bytes need not land
in RAM: a W to ROM is discarded by the hardware, and the drive's check
still covers every byte it received. On a 1541 an 8 KiB block cannot be
RAM: its RAM is 0x0000-0x07FF, and the monitor occupies 0x0500-0x07FF.
0xC000-0xDFFF is ROM on all three models
([host-api](host-api.md#dos-helpers) gives the memory maps). R from
ROM returns the same bytes every time, and a memory-read of the same range
can confirm them.

## Clock switch (1571)

Sources: nybulah/fastx.py (clock_code, XLink.set_fast),
nybulah/monitor.py (`Monitor.set_fast`, `Monitor.stop`),
drive/proto_srq.inc (`ciarest`).

A 1571 runs at 2 MHz while VIA1 port A (0x1801) bit 5 is 1. clock2_1571.bin
sets that bit and clock1_1571.bin clears it. Each leaves the other bits as
they are and returns. To switch:

1. W the program at its load address.
2. Send J to its entry.
3. The drive switches before it sends the response, so read the 3-byte
   response at the new clock (`clk2` set for 2 MHz).

From then on every op uses the new clock, and the watchdog windows scale
with it. nybulah changes a 1571's clock only through this J while the SRQ
monitor runs. It never switches a 1581, which always runs at 2 MHz, and it
refuses 1 MHz there. The 1541 has no clock switch.

Every exit of the 1571 SRQ monitor (Q, watchdog, host gone mid-burst)
puts port A bits 1 and 5 back to their values at entry. A 1571 left at
2 MHz by the session therefore returns to DOS at DOS's clock. nybulah also
switches back to DOS's clock itself before it sends Q.

## Watchdog

Sources: drive/monitor.s (WAIT, `wdtick`), nybulah/link.py (`WATCHDOG_S`,
`WATCHDOG_IDLE_S`), nybulah/monitor.py (`Monitor.transact`).

The monitor counts timer periods only while it waits for the host. Inside
a command it allows 1 s for each burst to start. Between commands it
allows 10 s for the next command. Each burst restarts the command window.

| Drive | Timer | Period | Command window | Idle window |
|---|---|---|---|---|
| 1541, 1571 at 1 MHz | VIA1 timer 1, free-running | 62 500 cycles | 16 periods: 1 s | 160 periods: 10 s |
| 1571 at 2 MHz | the same counts | 62 500 cycles = 31.25 ms | 0.5 s | 5 s |
| 1581 (2 MHz) | CIA timer B counting timer A underflows | 131 072 cycles | 16 periods: 1.049 s | 152 periods: 9.96 s |

The first period counted can be partial, so a window ends between n - 1
and n periods after it starts. On the 1581 any other CIA interrupt flag
DOS enables (an ATN edge, a shift register byte) also counts as a period,
so its windows can end sooner.

When a window runs out, the drive leaves exactly as for Q but without the
exit handshake. It releases every line, restores what it saved and returns
to DOS. The host sees `timeout` on its next transfer
([transports](transports.md#errors)). An SRQ monitor also leaves when the
host stops in the middle of a write burst
([transports](transports.md#srq), `recv_empty_polls`).

A routine called by J runs with no watchdog. The response after it must
start within the command window. nybulah restarts the monitor (Q, or bus
recovery, then a fresh start) before any command sent more than 0.9 of the
idle window after the previous one: 9 s, or 4.5 s for a 1571 at 2 MHz.

## Leaving

Sources: nybulah/monitor.py (`Monitor.stop`, `Monitor.recover`, `lost`),
drive/burst.inc (cmd_quit, close).

1. For a 1571, switch back to the clock DOS had at start.
2. Send the Q command (5 bytes, op 0x51).
3. Run fast_close ([transports](transports.md#open-and-close)). The drive
   is back in DOS with every line released.
4. After an SRQ session, send UNLISTEN before any other IEC traffic
   ([transports](transports.md#srq)). nybulah sends it after every SRQ
   session, whether or not other drives are on the bus.

If Q cannot be sent, or the close handshake times out, nybulah releases
every line, resets the bus and waits until the drive answers its status
channel. A session that has written over DOS's zero page (the 1571
stream's helpers, below) is recovered the same way after any failure.

## 1571 stream

Sources: drive/stream.s, drive/track.s (prep; seek_1571.bin is its SEEK
build), nybulah/nibbler.py (`Nibbler.open`, `close`, `_prep`, `seek`,
_stream, stream_size).

The stream reads the track under the head and sends every byte the
1571's byte-ready latch delivers. Before it starts, the SRQ monitor must be
running, the head must be on the track and the disk in. Steps:

1. **Head.** nybulah places the head itself (homing on the 1571's track 00
   sensor, nibbler.py `locate`). Stage 3 lets DOS place it instead: a DOS
   read of a sector on track T, made just before the monitor starts,
   leaves the head on T. Track 18, side 0, is on every DOS disk. nybulah
   also reads DOS's current track from 0x22.
2. **1 MHz.** If DOS left the drive at 2 MHz, switch to 1 MHz with the
   clock switch. prep's step and settle delays count 1000 cycles per ms.
3. **Save** with R: 0x60-0xFF (160 bytes), VIA2 port B at 0x1C00, VIA2
   PCR at 0x1C0C, VIA1 port A at 0x1801.
4. **Set up the timers and PCR** with R and W:
   - VIA1 ACR (0x180B): clear bit 5, so timer 2 counts down one-shot and
     keeps counting.
   - Timer 2 (0x1808, 0x1809): 0xFF, 0xFF.
   - PCR (0x1C0C): (PCR AND 0xF1) OR 0x0C, which turns byte ready to SO
     off.
5. **Prep.** Load seek_1571.bin. Write the parameters:
   - pbset = 0x0C (motor and LED) OR zone shifted left 5. The density zone
     is 3 for tracks 1-17, 2 for 18-24, 1 for 25-30 and 0 for 31 and up.
   - side = 0, or 0x04 for side 1 (the VIA1 port A bit 2 value).
   - steps = 0: signed halftracks to step.
   - stepms = 5, settle = 20 (ms).

   Then J prep. A = 0. prep sets the motor, LED and density bits in VIA2
   port B and the side bit in VIA1 port A. It ends by putting the WD1770 in
   type I status, whose bit 1 is the live index; the stream needs that.
   If the motor was off, wait 0.5 s for it to spin up.
6. **Load the stream.** Load stream_1571.bin, both segments. Then write
   ticks = 15 and revs = R + 1 for R whole revolutions. revs must be
   written after the load, because it lies in the second segment:
   - ticks is the number of VIA1 timer 1 periods (62 500 cycles, 31.25 ms
     at 2 MHz) the drive waits for a rising index edge before it ends with
     0x44. nybulah uses ⌈2 revolutions at 285 rpm / one period⌉ + 1 = 15.
   - revs is the number of rising index edges after which the drive ends.
7. **2 MHz.** Switch with the clock switch. The stream refuses to run at
   1 MHz: it returns A = 0x10 without streaming.
8. **Start.** Send the J command for the stream entry, then start the SRQ
   capture stream op at once, without reading a response. The drive waits
   up to ticks periods for go (CLK asserted). Without go it returns
   A = 0x11 without streaming.
9. **Stream.** The first metadata byte is START (0x04). Each rising index
   edge sends INDEX (0x08). At the revs-th edge the drive sends that
   INDEX, then END 0x40. Other ends: 0x44 when no index edge comes within
   ticks periods, and 0x48 when it sees ATN (the adapter's stop,
   [transports](transports.md#stop)). Every metadata value is in
   [transports](transports.md#framing-on-usb).
   No byte arrives while a sync lasts, but the drive can send a block's
   first byte before the sync's end mark, so a block starts at its sync's
   start mark. A data block is whole when its ID, 256 data bytes and
   checksum decode as GCR and check; the two bytes after the checksum are
   not checked.
10. **Response.** After the stream op ends, read the J response, 3 bytes
    at 2 MHz, within the 0.5 s command window:
    - A = the end value sent (0x40, 0x44 or 0x48), or 0x10 or 0x11;
    - X = the WD1770 status at the start;
    - Y = the index level at the end (bit 1).
11. **Close.** Switch to 1 MHz. Load seek_1571.bin again and J prep with
    pbset = the saved port B AND 0x6C (the motor, LED and density bits
    as DOS left them), side = 0 and steps = 0. DOS keeps the motor's state
    in RAM (0x3E, the drive whose motor runs, 0xFF for none) and its job
    loop starts the motor only when 0x3E names another drive, so a motor
    stopped behind DOS's back stays stopped and the next read finds no
    sync (21 READ ERROR). DOS sets the density bits itself before every
    job. W back the
    saved 0x60-0xFF, PCR and port A. Port A was saved at 1 MHz, so the W
    does not change the clock, and the monitor's exit restores DOS's clock
    bit. nybulah saves port A before step 2 and clears bit 5 with a W
    ([notes](notes.md#drive-code), item 97). Then leave
    ([leaving](#leaving)).

**Revolutions.** A stream with revs = R + 1 has R + 1 INDEX bytes. It
starts at an arbitrary point of the turn, so the bytes before the first
INDEX are part of a revolution. The bytes between the first and the last
INDEX are R whole revolutions.

**Size.** The drive writes its shift register at most once per 40 cycles
at 2 MHz. At the slowest motor speed nybulah allows (285 rpm) one
revolution is 60 / 285 s, so at most 10 527 bytes (data and metadata) per
revolution. nybulah sizes a stream for R + 2 revolutions. The adapter's
`in_len` follows from that count at 55 payload bytes per unit, plus the
terminal unit ([transports](transports.md#framing-on-usb)).

## 1581 stream

Sources: drive/mfmstream.s, drive/mfm.s, nybulah/r1581.py (`Mfm1581.open`,
`close`, `motor`, `stream`, read_ids), nybulah/mfmstream.py.

The 1581 stream runs a list of WD177x commands and sends every byte the
controller delivers, with records describing each command. It needs the
SRQ monitor running (2 MHz) and the motor on. The head stays where DOS
left it: Read Address reads the IDs of whatever track is under it. Steps:

1. **Load** mfm_1581.bin, both segments.
2. **Save** the CIA port A byte at 0x4000 (R, 1 byte), and the WD track
   register: J sense returns it in X.
3. **Motor on.** Write the 10-byte parameter block at arg with arg = 1 and
   every other byte 0, and J motor. Wait 0.8 s for spin-up: DOS waits 0x50
   ticks of its 20 000-cycle controller timer.
4. **Load the stream.** Load mfmstream_1581.bin, both segments. Write the
   list at list and the timeout at tmo:
   - The list holds up to three 4-byte entries followed by 0xFF. Each entry
     is op, trk, sec, rep. op is 0x00 (wait for the next rising index edge),
     0xC8 (Read Address), 0x88 (Read Sector) or 0xE8 (Read Track). trk and
     sec go to the WD's track and sector registers; the track register is
     restored at the end. rep bits 0-6 are the times to run the entry
     (1-127); bit 7 adds 1 to the sector each time.
   - For IDs nybulah sends: (0x00, 0, 0, 1), (0xC8, 0, 0, count),
     (0x00, 0, 0, 2), 0xFF.
   - tmo is the number of timer B wraps (65 536 µs each) one command or one
     index wait may take. nybulah sends ⌈6 × period / 65 536⌉ + 1, where
     period is the index period in µs: 20 for 200 000 µs (300 rpm).
5. **Start.** Send the J command for the stream entry, then start the SRQ
   capture stream op at once. The drive waits up to tmo wraps for go.
   Without go it returns A = 0xFF without streaming.
6. **Stream.** The metadata bytes have their low two bits clear, except
   chunks:
   - START 0x04 comes first.
   - After each command its data bytes follow, then REC 0x0C and 19
     chunks.
   - Each index wait sends INDEX 0x1C and 7 chunks.
   - KEEP 0x14 comes while the drive waits, often enough to keep SRQ
     traffic inside `stream_gap_us`.
   - It ends with END 0x40 (list done), 0x44 (a command timed out: its REC
     was forced out) or 0x48 (ATN seen).

   A chunk is a metadata byte with low bits 01 that carries 6 payload bits
   in bits 7-2. A record's payload of n bytes is ⌈8n / 6⌉ chunks, most
   significant bit first. A REC's 14 bytes are two 5-byte stamps (first
   data byte, command end), the WD status, flags (bit 0: forced out by the
   timeout) and the data byte count (low, high). That count is the number
   of data bytes since the previous REC or START. A Read Address that
   finds an ID has 6 data bytes: C, H, R, N and the two CRC bytes.
7. **Response.** Read the J response, 3 bytes:
   - A = the end code (0x40, 0x44 or 0x48), or 0xFF;
   - X = the entries started;
   - Y = the WD status.

   An A that is none of these means the bytes read were stream bytes. The
   drive is out of step, so nybulah sends it nothing more and recovers the
   bus.
8. **Close.** Load mfm_1581.bin again. Then:
   - J motor with arg = 0;
   - J settrk with arg = the saved track register;
   - W 0x4000 with its current value, except bits 0 (side), 2 (motor) and
     6 (LED), which take the saved values.

   Then leave ([leaving](#leaving)).

**Size.** One revolution delivers at most 6250 MFM bytes. nybulah sizes a
stream for (2 + the revolutions the list may take) × (6250 + 64) drive
bytes. An index wait or a Read Address counts one revolution for each rep,
and Read Track two.

## Client interface

Xumer owns the host implementation of this wire protocol. Stage 3 and
nybulah use `xumer.monitor.Monitor(adapter, code, dev, model)` for startup,
checked reads and writes, calls, clock transitions and shutdown. A client
can build a `DriveCode` from its own manifest rows and program bytes with
`xumer.drivecode.program_from_bytes`. The clock selector uses `target_mhz`
independently of file names.

Nybulah owns the programs, session recovery policy, seek and capture
procedures and interpretation of drive records. Xumer's verification
procedures use only this specification and the exported data. Xumer never
imports the nybulah client.
