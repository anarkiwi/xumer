# Trace

Two modes report timestamped edges of ATN, CLK, DATA, SRQ and RESET:

| Mode | How | Adapter outputs | Driver of an edge | Cap |
|---|---|---|---|---|
| active | `trace` flag on a bus_reset, raw, iec or fast_open/fast_close command | as the command drives them | adapter, the addressed device, or unknown | trace_active |
| sniff | sniff op | all released for the whole op | unknown (-1) | trace_sniff |

The timed transports (XB, SRQ, stream) cannot be traced actively. The
flag gets `not_supported` there. A second adapter sniffing the bus can
watch them.

## Time base

Timer 1 runs free at the CPU clock: one tick = 62.5 ns
(`trace.tick_ns`). Records carry the low 16 bits of the tick count. A
TIME record marks each overflow (every 4096 µs). An EDGE's full time is
`wraps × 65536 + low`, where `wraps` is the count in the latest preceding TIME record. The firmware emits TIME and EDGE records in time order: an edge
sampled after an overflow follows that overflow's TIME record.

## Records

Each record is 4 bytes, a little-endian u32. Bits 31-30 give the kind
(`[trace]`):

| Kind | Bits | Fields |
|---|---|---|
| EDGE (0) | 15-0 | tick, low 16 bits, of the sample that saw the change |
| | 20-16 | bus lines after the change (`[lines]` bits, 1 = asserted) |
| | 25-21 | adapter outputs at that sample (1 = asserted) |
| | 29-26 | reserved, 0 |
| TIME (1) | 29-0 | overflow count since the trace began |
| DATA (2) | 7-0 | a byte the command moved |
| | 8 | direction: 1 = bus to adapter |
| | 9 | EOI on this byte |
| | 10 | byte sent under ATN |
| | 29-11 | reserved, 0 |
| END (3) | 7-0 | end code: 0 done, 1 overrun, 2 duration reached |

A trace starts with a TIME record (count 0) and an EDGE with the lines at
the start, and ends with END. With `trace` set, IN carries only records:
the command's data bytes appear as DATA records, and `in_len` bounds the
record bytes. The status block follows as usual. `count` is the number of
data bytes moved, and status flag `trace_overrun` is set if records were
lost.

## Resolution

| Mode | Sample period | Edge time t means | Back-to-back edges |
|---|---|---|---|
| sniff | `sniff_sample_max_clocks` (12, 0.75 µs), fixed ([timing](timing.md#sniff)) | the true edge lies in (t - 12 clocks, t] | after an EDGE record, the next sample is within `sniff_after_event_max_clocks` (40, 2.5 µs). Changes in that window show in the next record with the lines as sampled then |
| active | ≤ `active_sample_max_clocks` (16, 1 µs) while the command waits on a line; the adapter's own output changes are stamped at the write | (t - 16 clocks, t] | as sniff, bounded by the command's own path |

The cycle checker verifies the sniff loop's period, the post-event offset,
and that the timestamp read sits at a fixed offset from the sample. That
offset is subtracted before the record is written ([timing](timing.md)).

## Sniff

Count is bytes and detail is records, including END. The record limit is
the smaller of ⌊in_len / 4⌋ and 2²⁴ − 1. Duration rounds up to a 4096 µs
overflow period. An overflow occupies a sample slot, allowing 52 clocks
between samples across that boundary.

The sniff op (param duration_ms, 1 to `sniff_duration_max_ms`) asserts
nothing. It polls both input ports, masks them to the five line inputs, and
emits an EDGE on any change. It ends with END and one of:

- duration: the duration has passed (checked at each overflow);
- overrun: an EDGE or TIME record needed a new bank and both banks were
  still with USB. The END is written as soon as a bank frees;
- done: `in_len` is reached (the END record is counted inside in_len).

Sniff is a timed section that does not service control requests. It
always ends by one of the three rules, and the host ends it early by
ceasing to drain IN (overrun).

## Active trace

The IN budget covers all records. A traced read can receive at most
⌊in_len / 4⌋ bytes. The wait loop retains six edges per wait.
Additional changes set `trace_overrun`. Exhausting record space ends
the trace with END(overrun) while the command continues.

With the `trace` flag the command runs normally, and its wait loops also
sample the lines and emit EDGE records. The adapter's output changes and
the bytes it moves are recorded too. If both banks are still with USB when
a record is due, the command goes on without tracing, sets
`trace_overrun`, and writes an END(overrun) at the next free bank. The
command's bus timing takes precedence over the trace.

## Driver attribution (host side)

The host turns EDGE records into events with a `driver`:

| Case | driver |
|---|---|
| sniff | -1 (unknown) for every edge |
| active, the line changed to asserted while the adapter's output for it was asserted | 0 (adapter) |
| active, asserted with the adapter's output released, inside the data phase of a transaction addressed to one device | that device number (4-30), marked inferred |
| otherwise | -1 |

A release takes the driver of the assertion it ends.

Device numbers start at 4 on the IEC bus, so 0 cannot be a device.
