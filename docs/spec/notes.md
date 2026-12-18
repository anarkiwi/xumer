# Notes

Open questions, and places where it is not settled whether something is a
fact (free to restate) or someone's expression (to be designed fresh). Each
item names what is uncertain and what this spec does for now.

## Fact or expression

1. **Stream framing.** The capture stream's USB framing is designed on
   its merits for xumer ([transports](transports.md#design)). An earlier
   draft used an escape encoding from nybulah's `stream.py`, written to
   match the forked upstream firmware; nothing of it remains. What the
   drive sends, and CLK marking metadata, come from nybulah's drive code
   and are unchanged. nybulah's parser (`stream.py`) and adapter model
   (`simsrq.py`) change to match.
2. **Adapter offset formulas.** The centring formulas (sample in the middle
   of each drive window, less rise and poll) come from nybulah's `simx.py`
   and `simsrq.py`. They follow from the drive schedules and stated budgets,
   and are treated here as facts. nybulah's docstrings name the upstream
   constants they mirror. The implementer reads those files for numbers
   only ([cleanroom](../cleanroom.md)).
3. **Budget values.** Every budget is derived in
   [timing](timing.md#budgets) from the drive schedules, the datasheet or
   USB 2.0, and takes the value its derivation gives. Some equal values in
   nybulah's model (poll 6, slice 20 ms, stream gap 20 ms, the ATN hold
   minimum); they do so because the derivation gives them. Others changed
   ([design decisions](#design-decisions)).
4. **Endpoint numbers.** Bulk IN 0x83 and OUT 0x04 follow from the
   datasheet: only endpoints 3 and 4 offer two banks. If upstream uses the
   same numbers, the hardware forces it.
5. **DFU entry sequence.** Detach, interrupts off, jump to 0x7000 follows
   from the datasheet and the decision record. The request number, request
   type (vendor), magic value and detach hold are xumer's own. No delay or
   step ordering was taken from the bootloader report's account of
   upstream.
6. **IEC timing table.** Verified: every value and note in
   [iec](iec.md#public-timing) was checked against the serial bus timing
   table of the C64 Programmer's Reference Guide (chapter 6, page 365, in a
   public transcription). The draft had all values right; it lacked T_H
   and T_DC, and described note 4 loosely. Both are fixed.
7. **Handshake naming.** nybulah calls the self-clocked transport `s1`;
   xumer calls it handshake. Its line behaviour is described from
   `drive/proto_s1.inc` alone.

## Discrepancies found in the sources

8. **X block send release.** The comment in `drive/proto_x.inc` puts
   `sendblk`'s release at t = 69; counting the code gives 71 (the second
   check byte is stored with absolute addressing). xumer has no X
   transport, so nothing depends on it. nybulah should fix the comment.
9. **ATN hold minimum.** nybulah's docs state 8622 µs. The formula
   (256 × 8 × 4 × 300 / 285) gives 8623.2 µs. xumer uses 8624.

## Facts: checked and open

10. **Bus pull-ups.** Observed on the user's ZoomFloppy with its current
    firmware and no drive attached: ATN, CLK and DATA read asserted whether
    or not the adapter drives them. The board supplies no pull-ups
    ([hardware](hardware.md#no-pull-ups-on-the-board)); selftest and stage 1
    follow from it. Open: SRQ and RESET were not part of that observation,
    and stage 1 records them. If RESET also reads low with no drive, the
    HWB condition below (PD7 low at the reset rising edge) does not start
    the bootloader at power-up, since the adapter was seen to start its
    application; either RESET differs or the condition needs an external
    reset.
11. **LED polarity** through its inverter: to be observed at stage 1.
12. **03eb:2ff0** for the ATmega32U2 bootloader is not in the 2008 Atmel
    DFU document (it predates the part). It comes from the proven hardware
    round trip and the bootloader report.
13. **Pin access cycles.** Within an IN, SBIS or SBIC, and an OUT, SBI or
    CBI, the exact clock at which the pin is sampled or driven is fixed
    only up to the synchroniser's ½-1½ clock. The checker fixes one
    convention and the 1-clock `sync` budget absorbs the rest. Stage 3
    margins confirm it.
14. **USB control deadlines.** Verified against the USB 2.0 specification
    text, §9.2.6.1-9.2.6.4: 50 ms for a standard request without a data
    stage, and for SetAddress; 500 ms to the first IN data packet; 5 s in
    general. The 50 ms applies to standard requests, not vendor requests.
    [usb](usb.md#endpoints) now says so; the 25 ms bound is unchanged.
15. **Drive address facts** in [host-api](host-api.md#dos-helpers):
    - 1541 VIA1 0x1800, VIA2 0x1C00, VIA2 PB4 = 0 when protected:
      verified (1541 memory map at sta.c64.org; 1541 service manual).
      The 1541's mirror extent: unverified; the refusal rule does not
      depend on it.
    - 1571 selects: verified against the 1571 service manual's decode map
      (CIA select runs to 0x7FFF). The draft's 0x0800-0x5FFF was too
      short and is now 0x0800-0x7FFF. 1571 write protect on VIA2 PB4:
      from nybulah's `drive/track.s`, not from a public document.
    - 1581 RAM to 0x1FFF, CIA at 0x4000, WD1770 at 0x6000-0x6003, ROM
      from 0x8000: verified (1581 service manual). CIA PB6 as /WPRT:
      from nybulah's `drive/mfm.inc` only; unverified against public text.
    - The DOS job queue location: unverified; it is in the drive ROM
      listings, which this pass did not consult.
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

## Design decisions

Each item replaces something that an earlier draft carried over from the
older protocol, with its reason.

25. **No X transport.** XB runs on every drive and clock that X does, moves
    any length from 1 byte, and needs one go and SYNC per 64 bytes instead
    of per byte. Dropping X removes two capability bits, two ops, a
    derived table and its timed code. nybulah's X monitor (`monitor_s3`)
    has no adapter side in xumer.
26. **fast_open, fast_close.** The open and close shared by XB and SRQ are
    named for what they serve, not for X.
27. **One first-write offset.** Detection to the first output write is
    `found_clocks` (2) for every timed transport: the go release in reads,
    the first pair or bit in writes. An earlier draft used 2, 4 and 6 for
    the same instruction sequence, and 7 for the first SRQ write bit,
    whose port value can be built before go.
28. **Status, ops, caps.** `aborted` is gone: the abort reply has its own
    state field and no status block. Ops and capability bits are numbered
    densely after X's removal. The status block, command header and
    vendor requests are kept: each field has a use for both clients, and
    16 and 20 bytes fit one packet.
29. **Timing values that changed by derivation**: grace 21 cycles, ATN
    hold max 29 624 µs, watchdog 64 ms, detach hold 1 ms, boot-loop limit
    2, talk turnaround wait 100 µs, host control timeout 0.5 s
    ([timing](timing.md#budgets)).
30. **Stream framing**: 64-byte units with bitmap, sequence and count, and
    a terminal unit ([transports](transports.md#design)).

## Open from the review

31. **Rise R.** The 1 µs bound is an acceptance limit; the drives'
    pull-up values and the bus capacitance are not in the public sources
    checked, so R is confirmed only by the stage 1 and 2 measurements.
32. **Reset hold.** `reset_hold_ms` = 100 is not derived from a drive's
    reset circuit, whose values are not in the sources checked.
33. **ATN quiet and the 1581.** The quiet bound assumes the drive's tail
    after its ATN check is a few bytes 40 cycles apart. The 1581's abort
    path includes a WD177x force-interrupt wait (`drive/mfm.inc` WDIDLE)
    that was not traced here; if it can silence SRQ for longer than
    `atn_quiet_us` before the end byte, the quiet bound must grow.
34. **Crystal tolerance.** `ppm_design` assumes ±100 ppm for each crystal;
    neither board's crystal is specified in the sources checked.
