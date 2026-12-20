# Errors and recovery

## Status codes

| Code | Name | Meaning |
|---|---|---|
| 0x00 | ok | |
| 0x01 | timeout | the command's timeout_ms passed (no SYNC, a line never reached the awaited state, settle not reached) |
| 0x02 | no_device | no DATA after ATN, no listener holding DATA before the talker releases CLK for a byte, or no CLK after a talk turnaround |
| 0x03 | frame | IEC: no frame handshake, or a bit edge missing for longer than `bit_wait_max_us` |
| 0x04 | bad_request | malformed header or params |
| 0x05 | not_supported | capability bit clear, `trace` on an untraceable op, `clk2` missing on srq_stream, `clk2` on an XB op |
| 0x06 | bus_busy | ATN or RESET held by someone else when the op starts |
| 0x07 | out_underrun | OUT data for a burst did not arrive within the timeout |
| 0x08 | sync_lost | SRQ read: the next byte's fall was not seen within its polls |
| 0x09 | not_identified | bulk command before identify |
| 0x0A | version | host protocol version (major or minor) differs from the device's |
| 0x0B | stream_end | the stream's terminal status is other than done (detail) |

Every error status carries `count` (bytes moved) and the bus lines. IN data
moved before the error is delivered first.

## Timeouts

Every command carries `timeout_ms`. It covers the whole command, including
waits on the host for OUT data. Inside it, the fixed bus maxima of
[iec](iec.md#adapter-obligations) and the transport windows end a command
earlier with their own codes. When a command times out, the adapter
releases every output it asserted (except the
[held lines](iec.md#held-lines-between-commands)) and sends the status.

The host library adds its own deadline, the command timeout plus
`control_timeout_s`, for receiving the status block. If that runs out, it
sends abort and raises `XumerTimeout`.

## Abort

The management request abort ([usb](usb.md#abort)) is served at the next
point where USB is serviced:

| The adapter is | Abort takes effect |
|---|---|
| between commands | at once; state 0, nothing changes |
| in a wait that services USB (IEC hold-offs, fast_open and fast_close waits, lines_wait, settle, the ATN stop hold) | at once |
| inside a timed section | at its end, ≤ 25 ms |
| in a stream or sniff | when it ends; the host ends it by ceasing to drain IN (overrun) |

After abort: all outputs released, both bulk
endpoints reset, and no status block for the aborted command. A stream
aborted this way still runs its ATN stop before the abort reply.

## Adapter reset without USB reset

abort is the adapter reset. It returns the firmware to idle without a USB
bus reset or re-enumeration. reboot is the stronger step: a watchdog reset
and re-enumeration.

## Watchdog

The AVR watchdog runs at `usb.timing.watchdog_ms` (64 ms) whenever the
application runs. The main loop, every wait that services USB, the stream
loop (per byte) and the sniff loop (per overflow) restart it. A reset by
the watchdog restarts the application with all lines released (pins return
to inputs, and the pull-downs release the inverters). The host sees a
disconnect and raises `Disconnected`. Consecutive watchdog resets before a
command completes lead to the bootloader ([usb](usb.md#boot-loop-guard)).

## Drive side

Drive code ends itself: nybulah's monitors return to DOS after 1 s without
progress inside a command or 10 s waiting for one (half at 2 MHz), and they
release their lines. The SRQ receive loop leaves after 255 empty polls. So
the adapter never needs to rescue a drive. After a failed transfer the
client recovers its drive (re-upload, or bus_reset).

## Guarantees

1. After any status, abort reply, timeout or watchdog reset, every adapter
   output is released, except lines_set assertions and the IEC role after
   a successful iec op ([iec](iec.md#held-lines-between-commands)). Those
   end at the next command that does not continue them, abort, reboot,
   enter_dfu or a watchdog reset; an error status releases the IEC role.
2. The next command after any error works without a USB reset, provided
   the host completed the abort sequence when it used abort.
3. The adapter never retries a bus transaction or a transfer by itself. A
   state change on the bus happens only as a direct result of a host
   command.
4. A command never blocks the control path for longer than 25 ms, except
   during a stream or sniff, which end by their own rules.
5. enter_dfu is served before any other control request and needs nothing
   from the bus side.
6. From reset, every bus output is released before USB is initialised or
   any other work is done, and stays released until a host command asks
   for a line. The adapter's own outputs (the second byte of the `lines`
   request) read 0 at every point listed in guarantee 1.
7. The ATN stop is the only time the adapter asserts ATN outside an IEC
   op. It lasts at most `atn_hold_max_us` (29 624 µs).
