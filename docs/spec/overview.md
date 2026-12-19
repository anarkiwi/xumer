# Overview

xumer is firmware for the ZoomFloppy (ATmega32U2, 16 MHz) and a Python host
library and tool (`xumer`) that drive Commodore IEC disk drives (1541, 1571,
1581) over USB. It is a clean-room design ([cleanroom](../cleanroom.md)):
its USB protocol, firmware structure and host API are new.

## Sources of truth

| What | Where |
|---|---|
| versions, identifiers, capability bits, op and request codes, every timing constant | [`spec/xumer.toml`](../../spec/xumer.toml) |
| meaning and derivation of each value | this directory |
| drive-side schedules (XB, SRQ, stream) | nybulah's drive code, carried into `spec/xumer.toml` with the source file named |

Firmware headers and host constants are generated from `spec/xumer.toml`
or checked against it at build time. A value in code that is not in the
toml, or that disagrees with it, is a build failure.

## Clients

- **nybulah**: drive-side code, disk capture and analysis. It uploads its
  own drive code and uses xumer's transports.
- **jennings-handler**: uses the IEC and DOS-level API.

## Scope

| Area | Contents | Spec |
|---|---|---|
| USB | identity, endpoints, framing, status, negotiation, management, bootloader entry | [usb](usb.md) |
| IEC | standard serial bus as controller: LISTEN, TALK, UNLISTEN, UNTALK, OPEN, CLOSE, byte I/O with EOI, bus reset | [iec](iec.md) |
| Raw lines | set, release, poll, wait with timeout, release-time measurement | [iec](iec.md#raw-line-access) |
| Transports | XB (1541), SRQ read and write and the SRQ capture stream (1571, 1581); one transport per drive | [transports](transports.md#one-transport-per-drive) |
| Drive code | nybulah's programs that stage 3 runs: manifest, monitor start, commands, clock switch, streams | [drivecode](drivecode.md) |
| Trace | active trace of the adapter's own transactions; passive sniff | [trace](trace.md) |
| Timing | budgets, derivations, the cycle checker | [timing](timing.md) |
| Errors | timeouts, abort, watchdog, recovery | [errors](errors.md) |
| Hardware | pins, fuses, bootloader, restore | [hardware](hardware.md) |
| Host | Python API, safety rules, record and replay, FakeAdapter | [host-api](host-api.md) |
| Tool | CLI | [tool](tool.md) |
| Verification | checks without hardware; staged hardware checklist | [verification](verification.md) |
| Notes | fact-versus-expression questions and open items | [notes](notes.md) |

## One protocol, latest transports only

There is one protocol version. Host and device either match exactly or the
host refuses ([usb](usb.md#negotiation)); there are no compatibility
layers. Each drive gets only the latest transport its client uses, on top
of standard IEC and raw line access, which serve all three:

| Drive | Transport |
|---|---|
| 1541 | XB |
| 1571 | SRQ and the SRQ capture stream |
| 1581 | SRQ and the SRQ capture stream |

What was dropped and why: [transports](transports.md#one-transport-per-drive).

## Out of scope

- Any OpenCBM compatibility: no OpenCBM plugin, no OpenCBM USB layout,
  request numbers or capability values.
- Parallel cables, nibbler transfers, tape, IEEE-488, the ATN-strobed
  two-wire drive protocol (nybulah's `s2`), the self-clocked handshake
  transport (nybulah's `s1`) and the per-byte X transport.
- Non-Linux hosts and Python below 3.12.
- Boards other than the ZoomFloppy. The `board` field of identify leaves
  room for more.

## Terms

| Term | Meaning |
|---|---|
| asserted / released | an IEC line pulled low / left to its pull-ups. All xumer line masks use 1 = asserted |
| clock | one ATmega32U2 clock, 62.5 ns |
| cycle | one drive CPU cycle: 1 µs at 1 MHz, 0.5 µs at 2 MHz |
| f | adapter clocks per drive cycle: 16 (1 MHz) or 8 (2 MHz) |
| go | the host's line assertion that lets the drive start a timed transfer |
| SYNC | the drive's line assertion that starts a timed schedule (t = 0) |
| detection | the adapter poll that first sees SYNC; adapter offsets count from it |
| timed section | code whose cycle counts carry a protocol meaning ([timing](timing.md)) |
