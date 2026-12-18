# xumer

Clean-room firmware for the ZoomFloppy (ATmega32U2) and a Python host library
and CLI (`xumer`) for Commodore 1541, 1571 and 1581 drives on the IEC bus:
standard IEC, raw line access, a handshake transport, the timed XB
transport, SRQ fast serial and capture streams, and bus tracing.

Status: specification draft. No code yet.

- Specification: [docs/spec/overview.md](docs/spec/overview.md)
- Machine-readable constants (single source of truth): [spec/xumer.toml](spec/xumer.toml)
- Clean-room process and allowed sources: [docs/cleanroom.md](docs/cleanroom.md)
- Open questions: [docs/spec/notes.md](docs/spec/notes.md)
- Spec check: `python tools/speccheck.py`; CI runs it with its tests in
  Docker (`docker build --target check .`)

License: Apache-2.0.
