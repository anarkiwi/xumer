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

## Python clients

Install the host package from PyPI (`pip install xumer`), with libusb 1.0
on the host. Only hardware-tested builds receive release tags, and each
release tag is published to PyPI by `.github/workflows/publish.yml`. The
wheel includes the generated protocol constants. Build firmware
separately from the tagged checkout. Between releases a client may pin
`xumer @ git+https://github.com/anarkiwi/xumer.git@COMMIT` with a full
commit ID; such a pin carries no hardware qualification.
