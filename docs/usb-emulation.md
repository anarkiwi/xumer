# Emulated SRQ stream IN endpoint

Pass a `xumer.emubanks.Drain` to `StreamSession(..., drain=...)`. Each capture
starts with two empty banks. All timestamps are integer adapter clocks from
the start of the native host program. After a capture, `session.endpoint`
exposes the FIFO bank handoffs in `commits`, packet completion times in
`acks`, and the failed bank check in `overrun` (otherwise `None`).

| Schedule | Host behaviour |
|---|---|
| `True` or `Drain()` | Continuously request packets |
| `False` or `Drain(pause_after=0)` | Hold all reads until capture stops |
| `Drain(pause_after=1)` | Read one packet, then pause until capture stops |
| `Drain(pause_after=128, pause_clocks=160000)` | Drain 4096 bytes, then pause for 10 ms |

A packet starts when both its bank and the host are ready. The default
duration is the full-speed token, 32-byte DATA packet, handshake and
turnarounds in nybulah's simsrq model, rounded up to an adapter clock.
Set `packet_clocks` to model a different service rate. A finite pause starts
at the specified ACK, or at go for zero packets. The model excludes bit
stuffing, competing devices and OS scheduling jitter.

## Capture timing

The firmware checks framing at detection + 256 clocks. The table below
counts clocks from that instruction in `firmware/src/fast.S`. Each access
takes effect at the completion of its instruction.

| Event | Path | Clocks |
|---|---|---|
| RWAL read | SBIS and SBRC skip, then LDS | 6 |
| First bank commit | RWAL read, SBRS skip, STS, INC, CPI, taken BREQ, STS | 16 |
| Second bank commit | First branch falls through, extra CPI and taken BREQ, nine trailer writes, STS | 36 |

An ACK at the RWAL check frees the bank in time. When both banks are
occupied, the native capture runs only through the next byte. Its actual
detection mark decides whether that byte fits. Otherwise the capture
can run through the next handoff, at payload position 32 or 55.
The unit budget check precedes RWAL. A rejected byte contributes neither
payload nor metadata.

The tail can wait for free banks while the drive responds to ATN. Its
partial data and terminal banks are scheduled as soon as space permits,
without estimating untimed C instruction costs. The schedule covers
stream units through the terminal unit. ZLP and command status transactions
are outside this model.

Run the endpoint and mixed-bus tests with `pytest tests/test_emubanks.py
tests/test_emustream.py -o addopts=`. The latter use the drive code exports
selected by `XUMER_DRIVE_CODE` and `XUMER_LEGACY_DRIVE_CODE`.
