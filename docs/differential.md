# Offline SRQ capture comparison

Run from the repository root with the project dependencies installed. Keep
the recorded USB JSONL files, JiffyDOS ROMs (`jd1541.bin`, `jd1571.bin`,
`jd1581.bin`) and the matching nybulah drive-code export outside version
control. The tool opens no USB devices.

```sh
export XUMER_SESSION_A=artifacts/sessionA
export XUMER_JD_ROMS=artifacts/sessionA
export XUMER_DRIVE_CODE=artifacts/drivecode
python -m tools.sessiondiff "$XUMER_SESSION_A/streams.jsonl" gcr1 gcr5 \
  --roms "$XUMER_JD_ROMS" --drive-code "$XUMER_DRIVE_CODE"
pytest -o addopts= -v tests/test_sessiondiff.py
```

Give one case per recorded stream in order. Each case boots a shared
1571 (8), 1581 (9) and 1541 (10) bus, clears power-up statuses, and runs
the stream monitor with synthetic write-protected media.

| Cases | Checks |
|---|---|
| `gcr1`, `gcr5` | One or five revolutions on track 18, INDEX count, all 19 checksum-valid sector addresses, no undecoded complete blocks |
| `ids10` | Ten 1581 Read Address records at cylinder 39, INDEX count, WD status and flags, all six bytes per ID including CRC |
| `stop1571`, `stop1581` | Host overrun, monitor ATN response, DOS status 00 from all three drives before reset or the next stream |

The optional integration tests use `streams.jsonl` for both GCR cases,
`recovery.jsonl` for `ids10 stop1571`, and `stop81.jsonl` for `stop1581`.
The recorded stop cases request five revolutions and 32 IDs respectively.
The emulator pauses after 4096 bytes on the 1571 and 64 bytes on the 1581.
Payload lengths at overrun must agree. Absolute timing,
rotational phase, KEEP counts, sector contents, USB timing and electrical
behavior are outside this comparison. A match covers the selected streams
and recovery exchanges only. Other session commands can be inspected with
`python -m tools.sessiondump SESSION.jsonl`.
