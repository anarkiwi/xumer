# Clean-room process

xumer is Apache-2.0. OpenCBM and the xum1541 firmware are GPL. To keep their
expression out of xumer, the work is split between two sides that share
only this repository's specification.

## Roles

| Side | Reads | Writes |
|---|---|---|
| specification | anything, including OpenCBM, xum1541 and the fork | facts and requirements in its own words, under `docs/spec/` and `spec/xumer.toml`. Never code |
| implementation | only the allowed sources below | firmware, host package, tools, tests |

Rules:

1. The specification states behaviour, interfaces and numbers with their
   derivations. It does not copy upstream code, comments, identifiers, file
   layout, command numbering or USB request layout. xumer's wire protocol is
   newly designed.
2. Where the specification side is unsure whether something is a fact or
   upstream expression, it records the question in
   [notes](spec/notes.md) instead of deciding silently.
3. The implementer asks questions through issues or PR comments on this
   repository. Answers go into the specification, not into private
   messages.
4. Each side keeps a reading record (below). A source added later is
   recorded before it is read.
5. Code review of implementation PRs checks against the specification
   only.

## Specification side: reading record

The specification side as a whole has read OpenCBM, the xum1541 firmware and
the anarkiwi/OpenCBM fork.

The agent that drafted this version read only:

- nybulah (Apache-2.0, the user's own), branch `stack-drives`:
  `drive/*.s` and `drive/*.inc` (in particular `proto_s1.inc`,
  `proto_x.inc`, `proto_xb.inc`, `proto_srq.inc`, `burst.inc`,
  `monitor.s`, `stream.s`, `mfmstream.s`), `nybulah/simx.py`,
  `nybulah/simsrq.py`, `nybulah/stream.py`, `docs/protocol.md`,
  `docs/hardware.md`, and `scratch/bootloader/report.md` (a report that
  cites OpenCBM; only its datasheet-level facts, the board pin map and the
  hardware round-trip result were used);
- the ATmega32U2 datasheet (Atmel doc 7799) and the Atmel USB DFU
  bootloader document (doc 7618);
- Commodore IEC bus behaviour and timing as public facts;
- vagrant-moses `roms.py` (structure of its ROM table only).

It did not read OpenCBM, xum1541, the fork (`scratch/opencbm-ro`,
`scratch/fork-files`) or `nybulah/opencbm.py`.

## Implementation side

### Allowed sources

- this specification (`docs/spec/`, `spec/xumer.toml`, this file);
- the ATmega32U2 datasheet (Atmel doc 7799), including its instruction set
  summary;
- the Atmel USB DFU bootloader document (doc 7618);
- the ZoomFloppy pin facts as stated in [hardware](spec/hardware.md);
- LUFA's own documentation and source (MIT);
- nybulah's drive code (`drive/*.s`, `drive/*.inc`) and
  `nybulah/simx.py`, `nybulah/simsrq.py`, `nybulah/stream.py`.
  These files mention upstream constant and file names in comments. Treat
  those as pointers you do not follow, and take only the numbers and
  behaviour stated in the files themselves. `nybulah/stream.py` is allowed
  for the meaning of the drive's metadata bytes only. Its USB framing is
  superseded by [transports](spec/transports.md#framing-on-usb);
- vagrant-moses (Apache-2.0) for the FakeAdapter and ROM digests;
- the USB 2.0 specification, the Commodore IEC bus as public facts,
  python-libusb1 and libusb documentation.

### Forbidden sources

- OpenCBM, in any version, including its xum1541 firmware, plugins,
  `xum1541cfg` and bundled dfu-programmer sources;
- the anarkiwi/OpenCBM fork, including `x.c`, `x_timing.h`, `xb_ready.h`,
  `misc/x_timing.py` and `misc/srq_timing_test.c`;
- `nybulah/opencbm.py`, nybulah's `docs/protocol.md` (it describes the
  upstream adapter side), and `scratch/bootloader/report.md`;
- any other xum1541-derived firmware.

Running dfu-programmer as a separate tool for restores is allowed. Reading
its source is not needed.

### Implementer reading record

| Date | Source | Version or commit | Purpose |
|---|---|---|---|
| | | | |
