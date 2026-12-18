# Notes

Open questions, and places where it is not settled whether something is a
fact (free to restate) or someone's expression (to be designed fresh). Each
item names what is uncertain and what this spec does for now.

## Fact or expression

1. **Stream framing.** The capture stream's USB framing is newly designed
   for xumer: 64-byte units with a metadata bitmap and tag, and a terminal
   unit ([transports](transports.md#framing-on-usb), `[stream]`). It
   replaces an escape encoding taken from nybulah's `stream.py`, which had
   been written to match the forked upstream firmware's stream. What the
   drive sends, and CLK marking metadata, are unchanged: they come from
   nybulah's drive code. nybulah's parser (`stream.py`) and its adapter
   model (`simsrq.py`) change to match. The earlier framing is restorable
   by reverting the commit that introduced this one.
2. **Adapter offset formulas.** The centring formulas (sample in the middle
   of each drive window, less rise and poll) come from nybulah's `simx.py`
   and `simsrq.py`. They follow from the drive schedules and stated budgets,
   and are treated here as facts. nybulah's docstrings name the upstream
   constants they mirror. The implementer reads those files for numbers
   only ([cleanroom](../cleanroom.md)).
3. **Budget values that coincide with upstream.** Rise 1 µs, poll 6, found
   4, slice about 20 ms, grace 32, the 20 ms stream gap, the ATN stop and
   the 100 ms reset hold equal values in nybulah's model, which match the
   upstream firmware. Each has its own derivation in
   [timing](timing.md#budgets). Whether equal numbers with independent
   derivations raise a concern is for the spec side to decide.
4. **Endpoint numbers.** Bulk IN 0x83 and OUT 0x04 follow from the
   datasheet: only endpoints 3 and 4 offer two banks. If upstream uses the
   same numbers, the hardware forces it.
5. **DFU entry sequence.** Detach, interrupts off, jump to 0x7000 follows
   from the datasheet and the decision record. The request number, request
   type (vendor), magic value and detach hold are xumer's own. No delay or
   step ordering was taken from the bootloader report's account of
   upstream.
6. **IEC timing table.** The values in [iec](iec.md#public-timing),
   footnotes included, are restated from memory of the public Commodore
   serial bus timing table. Check them against a public copy before
   implementing.
7. **Handshake naming.** nybulah calls the self-clocked transport `s1`;
   xumer calls it handshake. Its line behaviour is described from
   `drive/proto_s1.inc` alone.

## Discrepancies found in the sources

8. **X block send release.** The comment in `drive/proto_x.inc` puts
   `sendblk`'s release at t = 69. Counting the code (the second check byte
   `xsum2` is stored with absolute addressing) gives 71, which is what
   nybulah's `docs/protocol.md` says. The adapter does not depend on it,
   because it samples P3 before 57. nybulah should fix the comment.
9. **ATN hold minimum.** nybulah's docs state 8622 µs. The formula
   (256 × 8 × 4 × 300 / 285) gives 8623.2 µs. xumer uses 8624.

## Unverified facts

10. **Bus pull-ups with no drive attached.** It is not known whether the
    ZoomFloppy pulls the IEC lines up by itself. If it does not, a released
    line floats with no drive powered, and selftest's release checks cannot
    pass. Stage 1 will show which; selftest then expects "released" only
    when a drive is powered, or always.
11. **LED polarity** through its inverter: to be observed at stage 1.
12. **03eb:2ff0** for the ATmega32U2 bootloader is not in the 2008 Atmel
    DFU document (it predates the part). It comes from the proven hardware
    round trip and the bootloader report.
13. **Pin access cycles.** Within an IN, SBIS or SBIC, and an OUT, SBI or
    CBI, the exact clock at which the pin is sampled or driven is fixed
    only up to the synchroniser's ½-1½ clock. The checker fixes one
    convention and the 1-clock `sync` budget absorbs the rest. Stage 3
    margins confirm it.
14. **USB control deadlines.** The 50 ms limit for requests without data
    is recalled from USB 2.0 §9.2.6.4. Confirm it before relying on the
    25 ms bound.
15. **Drive address facts** in [host-api](host-api.md): the I/O ranges, the
    RAM sizes, the job queue location, and the write-protect bits
    (especially the 1581's) are recalled public facts to be checked against
    the drive ROM listings.
16. **`DRIVE_ROMS`.** The vagrant-moses release found on the spec side's
    machine does not have `roms.DRIVE_ROMS`. The contract assumed here is
    a mapping of ROM name to size and SHA-256. Pin the vagrant-moses version
    that provides it.
17. **LUFA release.** "Current release" is pinned when implementation
    starts. Its polled (non-interrupt) device mode is assumed.
18. **avr-libc and avr-gcc versions**: chosen and pinned at implementation.

## Additions beyond the recorded decisions

19. **Boot-loop guard** ([usb](usb.md#boot-loop-guard)): added so that a
    hanging image cannot lock out software DFU entry. It can be dropped
    without touching anything else.
20. **Guarded boot false triggers.** The 20 s enumeration guard runs on
    every start. A host that powers the adapter long before configuring it
    (some boot sequences) leaves it in the bootloader. `xumer` then reports
    `InBootloader` and `flash --start-only` recovers. A longer bound trades
    recovery time for fewer false triggers.
21. **Abort during stream and sniff** works only by the host ceasing to
    drain. These loops do not poll endpoint 0, which keeps them simple and
    avoids relying on endpoint interrupt flags with interrupts disabled.
22. **ROM hashing speed.** Full-ROM SHA-256 over standard IEC is slow
    (tens of seconds per drive). A faster path, an uploaded reader over a
    fast transport, would put drive code into xumer. This spec keeps xumer
    free of drive code and caches instead.
23. **execute and upload_and_run** have no safety gate: uploaded code can
    do anything, including writing the disk. Whether to require an extra
    flag is open.
24. **Local USB ID.** xumer uses pid.codes' testing ID 1209:0001 and is
    not distributed ([usb](usb.md#the-id-is-not-allocated)). Distributing
    it would first need an allocated ID.
