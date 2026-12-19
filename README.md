# xumer

Clean-room firmware for the ZoomFloppy (ATmega32U2) and a Python host library
and CLI (`xumer`) for Commodore 1541, 1571 and 1581 drives on the IEC bus.

Implemented: stage 0, the minimal image (USB identity, identify, DFU entry,
start-up guards; every bulk command answers `not_supported`), and stage 1,
the full image (echo, bus reset, raw lines, release time, sniff trace) with
the host tool's identify, flash, selftest, lines, reset, sniff and stage 0
and 1 verification.

- Build, test and flash: [docs/build.md](docs/build.md)
- Specification: [docs/spec/overview.md](docs/spec/overview.md)
- Machine-readable constants (single source of truth): [spec/xumer.toml](spec/xumer.toml)
- Clean-room process and allowed sources: [docs/cleanroom.md](docs/cleanroom.md)
- Open questions: [docs/spec/notes.md](docs/spec/notes.md)

License: Apache-2.0.
