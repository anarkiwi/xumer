# xumer

Clean-room firmware for the ZoomFloppy (ATmega32U2) and a Python host library
and CLI (`xumer`) for Commodore 1541, 1571 and 1581 drives on the IEC bus.

Implemented: stage 0, the minimal image (USB identity, identify, DFU entry,
start-up guards; every bulk command answers `not_supported`); stage 1, the
full image (echo, bus reset, raw lines, release time, sniff trace) with the
host tool's identify, flash, selftest, lines, reset and sniff; and stage 2,
standard IEC (listen, talk, open, close, read, write, ATN, active trace) with
the `Iec` and `Dos` host layers, the safety rules and `trace --active`; stage
3, the fast transports (XB, SRQ, the SRQ capture stream) with the host
transports and stream decoder; and verification of stages 0 to 3.

- Build, test and flash: [docs/build.md](docs/build.md)
- Specification: [docs/spec/overview.md](docs/spec/overview.md)
- Machine-readable constants (single source of truth): [spec/xumer.toml](spec/xumer.toml)
- Clean-room process and allowed sources: [docs/cleanroom.md](docs/cleanroom.md)
- Open questions: [docs/spec/notes.md](docs/spec/notes.md)

License: Apache-2.0.
