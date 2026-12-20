# Notes

The numbered entries preserve the evidence and the original questions.
The topic specifications govern current behaviour. The disposition below
covers every entry, including decisions whose original wording is historical.

## Questions still open

- **10–11, 31, 34, 64** — What are the unloaded SRQ and RESET levels,
  visible LED polarity, measured rise times and crystal tolerances on
  the test hardware? Keep the specified acceptance limits.
- **15** — Which primary references confirm 1541 mirroring, the 1571
  and 1581 protect inputs and each DOS job queue extent? Retain the
  conservative address checks.
- **23** — Should arbitrary code execution require separate consent?
  The current API leaves responsibility with the caller.
- **33** — Can WDIDLE delay a 1581 end byte past the ATN quiet bound?
  Capture the abort path on hardware.
- **97** — Does nybulah use the same clock-switch sequence in all its
  own sessions? Stage 3 uses the clock program before saving port A.
- **118** — Which transfer hung device 10?
- **120** — How should the build verify the compiled C interval from
  CLK assertion to DATA write? The timer bounds the following delay.
  The assembly checker provides no proof for the C path.
- **129** — What stopped the drive in the 2 MHz sweep? Repeat with a
  session recording. The USB recovery rules are settled.

## Resolved decisions

| Entries | Decision and current reference |
|---|---|
| 128 | Count zero returned a page and CR on the three stock and three locally tested JiffyDOS ROMs. Keep the explicit 255-byte bound for compatibility with unidentified ROMs. |
| 1–9, 12–14, 16–22, 24–30, 32, 35–54 | [Clean-room sources](../cleanroom.md), [hardware](hardware.md), [timing](timing.md), [USB](usb.md) and [transports](transports.md). The Dockerfile pins LUFA and the AVR toolchain. requirements.txt pins the ROM table provider. The testing ID is for locally built firmware. |
| 55–58, 62–63, 69, 71–72 | [USB command handling](usb.md#bulk-framing), [abort](usb.md#abort) and [IEC roles](iec.md#held-lines-between-commands). The release timeout comes from the timer width. |
| 59–61, 73–75 | [Trace limits and timestamps](trace.md). |
| 65–68, 70, 83, 87–88, 92, 95, 98–100, 113–117, 121–127, 130 | [Verification](verification.md) and [tool](tool.md). Replay cannot establish a physical clock rate. |
| 76–78, 90–91, 93, 119 | [IEC](iec.md) and [ATN timing](timing.md#iec-constants). |
| 79–82, 84–86, 89, 94, 96, 105, 107, 110–111 | [Host API](host-api.md). Keep the wire frame error for a silent talker and consult DOS on an empty failed load. |
| 101–104, 106, 108–109 | [Transports](transports.md) and [loop tables](timing.md#loop-tables). Release and assertion polls have separate bounds. Grace requires a release sample. |
| 112 | [Drive code](drivecode.md) uses the manifest's **target_mhz** for each clock program. |
| 129 (recovery) | [USB](usb.md#bulk-framing) defines dropping unconsumed OUT packets after completion. |
| 131 | [Host API](host-api.md) specifies incremental recording, memory timeouts and talker recovery. |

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
7. **Handshake naming.** Withdrawn: the self-clocked transport (nybulah's
   `s1`) is no longer part of xumer ([item 51](#design-decisions)).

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
51. **Latest transport per drive only.** The user's rule: each drive needs
    only its latest protocol. The self-clocked handshake transport is
    dropped completely: its four ops, capability bit, sample budget, loop
    table, checker row, host class, FakeAdapter and verification steps,
    and the held-CLK session state with its `bus_busy` case. The 1541
    keeps XB; the 1571 and 1581 keep SRQ and the capture stream; IEC and
    raw access serve all three
    ([transports](transports.md#one-transport-per-drive)).
52. **XB at 1 MHz only.** XB serves only the 1541, which runs only at
    1 MHz, so the 2 MHz XB schedule (`xb2`, the f = 8 derived table, its
    timed code and checker rows) has no user and is removed. `clk2` on an
    XB op gets `not_supported`. The protocol stays drive-agnostic: no op
    names a drive model, and the f = 8 table can be derived again from the
    same formulas if a 2 MHz XB user ever appears.
53. **One SRQ capability bit.** `srq` covers SRQ at both clocks, since the
    1571 needs both; `srq2` is gone. Capability bits and ops are numbered
    densely again: caps 0-10; ops by group, 0x0_ general, 0x1_ raw,
    0x2_ IEC, 0x3_ open, close and XB, 0x4_ SRQ and stream, 0x5_ trace.
    Status codes did not change.
54. **One protocol version.** Negotiation only refuses a mismatch: major
    or minor, any difference gets `version` and the host refuses
    ([usb](usb.md#negotiation)). The version stays 0.1: no image with bus
    code exists yet, and the minimal image already conforms (its
    management requests and identify block are unchanged).

## Open from the review

31. **Rise R.** The 1 µs bound is an acceptance limit; the drives'
    pull-up values and the bus capacitance are not in the public sources
    checked, so R is confirmed only by the stage 1 and 2 measurements.
32. **Reset hold.** Resolved on hardware: 500 ms ([timing](timing.md#iec-constants)). A 100 ms hold intermittently left a 1541 holding CLK and DATA.
33. **ATN quiet and the 1581.** The quiet bound assumes the drive's tail
    after its ATN check is a few bytes 40 cycles apart. The 1581's abort
    path includes a WD177x force-interrupt wait (`drive/mfm.inc` WDIDLE)
    that was not traced here; if it can silence SRQ for longer than
    `atn_quiet_us` before the end byte, the quiet bound must grow.
34. **Crystal tolerance.** `ppm_design` assumes ±100 ppm for each crystal;
    neither board's crystal is specified in the sources checked.

## Implementer questions

Raised while implementing stage 0. Each states the ambiguity and the reading
implemented; the specification side decides. All are resolved; each ends
with the decision and where the answer now lives.

35. **Serial bytes.** Datasheet §23.8.10 calls the serial 10 bytes, while
    Table 23-6 gives addresses 0x000E to 0x0018, which is 11. The firmware
    reads the 10 bytes at 0x0E-0x17, high nibble first, as 20 digits.
    **Resolved: confirmed.** The text's 10 bytes decide; 0x0E-0x17,
    ascending, high nibble first ([usb](usb.md#serial-number)).
36. **Values used in code that are not in the toml.** The firmware version
    (0.1.0, so bcdDevice 0x0001) is set in the firmware Makefile, and the
    command timeout range 1 to 3 600 000 ms of the command header table is a
    code constant on both sides. Should both move into the toml?
    **Resolved: both move.** `firmware.version` and `usb.timeout_min_ms`,
    `usb.timeout_max_ms` are in the toml; the Makefile and both sides'
    code constants must take them from there ([usb](usb.md#command)).
37. **Minimal image status precedence.** Stage 0 says the minimal image
    answers every bulk command with not_supported; the negotiation rules say
    not_identified before identify and version on a major mismatch, and the
    framing rules say bad_request for a malformed header. Implemented, in
    order: not_identified, version, bad_request, not_supported. Out-of-range
    timeouts count as malformed; the OUT data is still discarded, with the
    timeout clamped into range.
    **Resolved: confirmed** ([usb](usb.md#response)).
38. **Minimal image and lines.** The lines request reads IEC pins, and the
    minimal image never touches one, so it answers lines with a STALL. Its
    status blocks carry 0 as the bus lines.
    **Resolved: confirmed** ([usb](usb.md#management-requests)).
39. **Management request lengths.** identify must have wLength 64, abort 8
    and lines 2, and abort and lines wValue 0; anything else is a STALL.
    wIndex is ignored.
    **Resolved: confirmed**, with reboot and enter_dfu requiring
    wLength 0 ([usb](usb.md#management-requests)).
40. **Empty IN data.** For in_len > 0 and no IN data, a zero-length packet
    precedes the status block (0 is a multiple of 32).
    **Resolved: confirmed** ([usb](usb.md#response)).
41. **Abort while idle.** The reply has state 0 and tag, op and count 0.
    **Resolved: confirmed** ([usb](usb.md#abort)).
42. **Atmel DFU details not stated in doc 7618.** Addresses in commands are
    sent high byte first. Each DNLOAD carries one 256-byte block (two flash
    pages), as the document gives no transfer size; the 16-byte suffix is
    zeros. Start uses the jump to address 0 followed by a zero-length DNLOAD;
    errors on that last request are ignored because the device leaves. The
    document's §5 says only a chip erase is allowed after connecting; the
    tool sends start without an erase for start-only, as hardware.md reports
    that this worked.
    **Resolved: confirmed by hardware.** Stage 0 flashed and started the
    image this way ([hardware](hardware.md#dfu-details-proven-on-hardware)).
43. **Enumeration guard.** Only SET_CONFIGURATION with a nonzero value
    disarms it; it stays disarmed for the rest of that run.
    **Resolved: confirmed** ([usb](usb.md#guarded-boot)).
44. **Boot-loop counter.** It lives in memory that start-up does not clear,
    with a magic byte and a check byte; an invalid record counts as 0. A
    requested reboot marks the record so its watchdog reset is not counted.
    When the counter reaches the limit it is reset to 0 before entering the
    bootloader, so a bootloader start that uses a watchdog reset does not
    loop.
    **Resolved: confirmed** ([usb](usb.md#boot-loop-guard)).
45. **Watchdog setting.** The 64 ms of usb.timing is WDP = 1 in Table 10-3
    (4K cycles; reset at the second time-out). reboot uses WDP = 0 (32 ms).
    **Resolved: confirmed.** On this part the reset comes at the second
    time-out, the reset column of Table 10-3 ([usb](usb.md#reboot)).
46. **enter_dfu status stage.** The firmware waits at most
    control_service_max_ms for the host to take the status stage, then goes
    on.
    **Resolved: confirmed** ([usb](usb.md#bootloader-entry), step 2).
47. **Session file.** Recording adds an open record (IDs, bus, address,
    product and serial strings) and a device field per exchange, so a
    session that moves between application and bootloader replays.
    Failed exchanges store the exception name under error.
    **Resolved: confirmed** ([host-api](host-api.md#record-and-replay)).
48. **Exceptions added.** AdapterNotFound, AccessDenied, Stalled (a STALL,
    a kind of ProtocolError) and DfuError.
    **Resolved: confirmed** ([host-api](host-api.md#errors)).
49. **Stage 0 inputs.** The tool takes the v14 hex, the v14 tools to
    inventory, a command that enters DFU from v14 and a command that exits 0
    when v14's tools see the adapter. When step 0.2 starts with the adapter
    not on v14, the tool restores v14 with dfu-programmer first, as in 0.5.
    0.4 requires 10 s or less for each direction. 0.6 measures from the
    reboot request to the bootloader's sysfs entry.
    **Resolved: confirmed.** Step 0.6 is now the port-disable method,
    measured to the bootloader's appearance after the port is enabled
    ([verification](verification.md#step-06-guarded-boot)).
50. **Device waits without udev (found at stage 0).** In a container
    without udev, a libusb context never adds devices that appear after it
    was created, so the tool's waits for 03eb:2ff0 and 1209:0001 timed out
    although both devices were back within about 20 ms. The host library
    now uses a new libusb context for every scan and every open, and does
    not rely on hotplug events. Should the spec say that discovery must not
    depend on udev or hotplug?
    **Resolved: yes, a requirement**
    ([usb](usb.md#discovery-without-udev), [host-api](host-api.md#adapter)).

### Raised at stage 1

Raised while implementing stage 1 (the full image). Each states the
ambiguity and the reading implemented. See the disposition above.

55. **Raw lines and rejected commands.** Held lines say every command other
    than lines_set starts by releasing raw assertions. Implemented: every
    command except an accepted lines_set releases them on receipt, including
    one answered with not_identified, version, bad_request or
    not_supported. A lines_set that is rejected releases them too.
56. **Abort while idle.** usb.md says an idle abort "changes nothing";
    errors.md guarantee 1 and step 1.1a(f) require lines_set assertions to
    end at abort. Implemented: abort always releases every output, also when
    idle; the reply is still state 0, tag, op and count 0.
57. **bad_request cases.** Beyond the header rules, implemented as
    bad_request: plen other than the op's parameter length; out_len > 0 on
    an op without OUT data; lines_set or lines_wait masks with bits 5-7 set;
    a release_time line above 4; a sniff duration of 0 or above
    `sniff_duration_max_ms`, or in_len below 12 bytes (TIME, EDGE and END).
    in_len > 0 on an op without IN data is accepted and answered with a
    zero-length packet before the status.
58. **release_time.** The line parameter is a `[lines]` bit number. The
    timeout after 4096 µs (65 536 clocks) is a code constant, not in the
    toml. detail is polls × `poll_clocks`, so its resolution is 6 clocks; a
    reading of 6 means released at the first poll after the release.
    Should this bound move into the toml?
59. **Sniff records and counts.** count is the bytes sent and detail the
    records sent, END included. The record budget is in_len / 4, at most
    2^24 - 1 records. Ending at the duration checks it at each overflow, so
    the trace covers ⌈duration_ms × 125 / 512⌉ overflow periods, up to
    4.096 ms more than asked.
60. **Sniff overflow slot.** The overflow iteration (TIME record, watchdog,
    duration) takes a sample slot: from the overflow check to the next
    sample is 40 clocks (`sniff_after_event_max_clocks`), so the samples
    either side of an overflow are 52 clocks apart. The cycle checker checks
    12 for the idle loop, and 40 after an event and after an overflow.
61. **Edge time base.** trace.md says an EDGE's wraps "counts the TIME
    records before it", but a trace starts with TIME(0), so counting records
    is one more than the overflows. The host uses the count field of the
    latest TIME record before the EDGE.
62. **Echo beyond the banks.** Echo moves data through two 32-byte banks
    each way, so an echo longer than the banks needs the host to read IN
    while it writes OUT. The host sends OUT in 64-byte pieces and reads each
    piece back before the next.
63. **USB reset and configuration.** A USB reset or SET_CONFIGURATION
    releases every output and resets the session (identify needed again).
64. **LED.** The board LED (PC2) is driven high while a command runs and
    low otherwise; its polarity on the board is not stated.
65. **Stage 1 prerequisite.** The stage needs a stage 0 record with the same
    build id. The minimal and full images built from one commit share it,
    so stage 0 is run with the minimal image of the same commit. The tool
    takes a record in which every step passed, 0.6 included.
66. **`xumer lines --watch`.** lines_wait waits for one pattern, and a
    change of any line is not one pattern. The tool waits for each line's
    other level in turn with 20 ms slices, and prints the lines on each
    change.
67. **Step 1.1a points.** (c) waits for every line at the level opposite to
    a lines read, with a 50 ms timeout. (e) asserts every line with
    lines_set, then sends a lines_set with plen 1, so the outputs byte shows
    whether bad_request released them. (f) asserts every line, then aborts.
68. **Step 1.7 timing.** The 25 ms is measured over the whole abort
    sequence: the abort request and the CLEAR_FEATURE on both bulk
    endpoints.
69. **close.** `Adapter.close` sends abort when the adapter sent any bulk
    command during the session, so a lines_set assertion does not outlive
    the session.
70. **Selftest clock check.** The host times the arrival of each IN read
    that ends with a TIME record and fits device time against host time;
    the error is the fitted rate less 1, in ppm.
71. **CLEAR_FEATURE after abort.** [usb.md#abort](usb.md#abort) says the
    CLEAR_FEATURE resets the data toggles on both sides. The host's side is
    the host controller's state, which a control transfer with the
    CLEAR_FEATURE fields does not touch: only the host stack's clear-halt
    call (libusb_clear_halt) sends the request and resets it. The host
    uses that call. A raw transfer leaves the IN toggle wrong after an odd
    number of IN packets, and the next status is lost.
72. **Held IEC role.** [iec.md](iec.md#held-lines-between-commands) says
    only lines_set leaves an output asserted, but
    [op semantics](iec.md#op-semantics) has iec_listen "stay talker (CLK
    asserted)" and iec_talk end as listener, and the next iec_write or
    iec_read continues that role. Releasing CLK after LISTEN lets the drive
    time out and take EOI. The firmware keeps CLK (talker) or DATA
    (listener) asserted after a successful iec op, and only the next iec op
    continues from it. Any other command, any error, abort, reboot and a
    watchdog reset release it.
    **Resolved: confirmed.** The IEC role is held only between iec ops;
    lines_set starts from released outputs too
    ([iec](iec.md#held-lines-between-commands), guarantee 1 in
    [errors](errors.md#guarantees)).
73. **Traced commands with OUT data.** usb.md refuses a command with both
    out_len and in_len (echo aside). A traced iec_write, iec_open or
    iec_atn needs both: the data out and the records in. The firmware
    accepts both when the trace flag is set.
74. **Traced iec_read length.** With the trace flag, in_len bounds the
    record bytes, so a traced read ends at EOI or at in_len / 4 data bytes,
    and EDGE records share that budget: a traced read can return fewer
    bytes than asked when the budget runs out (END overrun).
75. **Active trace budget.** When in_len has no room for another record
    the trace stops with END(overrun) and the flag `trace_overrun`, and the
    command goes on. The wait loop keeps 6 edges per wait; changes past
    that set `trace_overrun` too.
76. **IEC parameter ranges.** dev above 30, a secondary address above 31
    (0xFF = none) on listen and talk, a channel above 15 on open and close,
    and iec_atn `after` above 2 get `bad_request`. The host library takes
    dev 4-30 and sa 0-15 as host-api.md says.
77. **Line ops on fine time.** bus_reset, lines_set, lines_wait,
    release_time and the iec ops run Timer 1 at the CPU clock for their
    whole duration, and wait in slices of `bit_wait_max_us` with USB
    serviced between them; the coarse clock is advanced by the elapsed time
    at the end.
78. **bus_busy.** An iec op also gets `bus_busy` when RESET reads asserted
    at its start, not only ATN.
79. **FakeAdapter drives.** host-api.md asks for vagrant-moses drives at
    line level. Stage 2's fake bus is transaction level: a DOS-like
    responder (channels, `$`, files, `#` buffers, U1, M-R, M-W, M-E, the
    error channel) over a disk and ROM generated from a seed, and active
    traces synthesized from the [iec] values and typical drive timing. The
    line-level vagrant-moses bus is left for when its drive models are
    available here.
    **Resolved: transaction level.** Line-level drive models are
    registered by clients from their side
    ([host-api](host-api.md#fakeadapter)).
80. **vagrant-moses licence.** cleanroom.md lists vagrant-moses as
    Apache-2.0. Its 0.38.1 wheel's metadata says `License-Expression:
    GPL-2.0-or-later` (it bundles libresidfp). xumer imports only
    `vagrant_moses.roms.DRIVE_ROMS`, lazily. Which licence applies to the
    dependency needs a decision.
    **Resolved: no dependency.** The ROM digests are facts in
    [drive_roms] (since removed) of `spec/xumer.toml`, generated into
    `xumer/spec.py` ([host-api](host-api.md#dos-helpers), [cleanroom](../cleanroom.md)).
    Superseded: the user is not concerned by the licence. xumer takes the
    digests from `vagrant_moses.roms.DRIVE_ROMS` directly; no copy is kept.
81. **1541-II.** verification.md expects a 1541-II on device 10, but
    `DRIVE_ROMS` has no 1541-II ROM (only dos1541, dos1571, dos1581). A
    1541-II whose ROM differs fails step 2.2. Its model then comes from the
    73 status text.
    **Resolved: an unmatched ROM is not a failure.** Its SHA-256 is
    recorded and its model comes from the 73 text; only a drive with no
    model fails 2.2 ([verification](verification.md#stage-2-iec-with-drives),
    [host-api](host-api.md#dos-helpers)).
82. **Model without a ROM match.** `drives()` takes the model from the
    matched ROM's name (dos1541 → 1541), otherwise from "1541", "1571" or "1581" in
    the status text, otherwise None (the I/O rules then use the union).
    Without a match, the recorded SHA-256 is of the top bytes at the size
    of that model's `DRIVE_ROMS` entry, or at the largest size read when
    the model has none.
83. **1581 header sector.** Step 2.5 says `read_sector(18, 0)`. On a 1581
    the header is track 40 sector 0 (name at 0x04, id at 0x16), so the
    stage reads that there.
84. **Job queue.** host-api.md does not give the job queue's addresses per
    model. The host treats 0x0000-0x00FF as the job queue on every model:
    M-W into it (by command or write_memory) needs both flags.
85. **Refused reads.** host-api.md says read_memory "refuses" I/O ranges
    without naming the exception. It raises `SafetyRefused`.
86. **Safety in Iec.** `Iec.open`, `Iec.write`, `Iec.listen` and
    `Iec.atn` take the allow-disk-write and confirm flags. listen with
    secondary 1 and ATN bytes 0x61 or 0xF1 count as secondary address 1.
    A write to channel 15 is checked as a DOS command. A listen sent
    before a refused write has already gone to the bus; `Dos.command`
    checks before it sends anything.
87. **Step 2.6 and 2.7 RAM.** The round trip and the RTS upload use 16
    bytes at 0x0600, read first and restored after. The vectors are
    compared with the ROM's last page as read in step 2.2.
88. **Stage 2 prerequisite and identity.** Stage 2 does not flash. It needs
    a stage 1 record of the build with no failed step and 1.8 passed, and
    the running image must be that build.
89. **Status 73 after a command.** `Dos.command` raises `DriveError` for any
    status of 20 and up, so a UJ reset (73) raises too.
90. **Released lines read late.** iec.md: a line the adapter released does
    not read released before `rise_clocks`. The iec wait loop waits out the
    rest of that time before a wait on a line it just released (the frame
    handshake after a last bit of 0, the turnaround's CLK).
91. **Between bytes after ATN.** The firmware applies `between_bytes_us`
    only between bytes of one ATN or one data phase. After ATN is asserted
    or released the next byte starts after `frame_to_atn_release_us` and the
    handshake, and the timing check skips that pair.
92. **Replay and the clock check.** Replay does not reproduce timing, so a
    replayed stage 2 passes every step up to 2.10 and fails selftest's
    clock check in 2.11.
93. **No listener after an unaddressed primary.** Stage 2 on hardware
    (one 1571 at device 8, `drives()` probing 9) got `frame` from
    `iec_talk 9 15`, so 2.2 failed with TransferError. Every device acks
    the TALK or LISTEN byte under ATN, so the 1571 acks TALK 9 and then,
    not addressed, stops listening until ATN ends. When the secondary
    address goes out, nothing holds DATA: the adapter's release of CLK
    finds DATA already released, the bits go out and no frame handshake
    comes. iec.md and errors.md give `no_device` only for no DATA after ATN
    and no CLK after the turnaround, and `frame` for a missing handshake,
    so an absent device on a bus with another one is reported as `frame`.
    The firmware now checks, before it releases CLK as talker, that a
    listener holds DATA (step 2 of the byte), and gives `no_device` when DATA
    reads released. This covers the secondary under ATN and the first data
    byte to a listener that is gone. The question for the spec: add this
    check to the byte sequence and to `no_device` in errors.md.
94. **Memory-read reply.** The same recording shows the 1571 answering
    `M-R` with the bytes asked for, then a CR carrying EOI. Reading only the
    count leaves the CR, and the next status read gets `\r` alone.
    `read_memory` now reads each reply to EOI and keeps the first count
    bytes. The fake drive answers the same way.
95. **Header padding in step 2.5.** host-api.md#directory-listing takes the
    header name as its 16-byte field with trailing spaces removed, and keeps
    every other byte. If a drive prints the BAM's 0xA0 padding in the header
    line as received, the name keeps trailing 0xA0 bytes. Step 2.5 compares
    the header sector's name and the listing's header with trailing 0xA0
    removed from both; the parser itself follows the spec.
    **Resolved: as implemented.** Trailing 0xA0 is removed from both names
    for the comparison only
    ([verification](verification.md#stage-2-iec-with-drives), step 2.5).
96. **A talker that never sends.** Stage 2.4 on hardware (1571, JiffyDOS
    6.0 ROM) and three runs of `xumer trace --active -- dir 8` got `frame`,
    count 0, from the first iec_read after `iec_open 8 0 "$"` and
    `iec_talk 8 0`. The traces (`trace-dir8-1/2/3.session.jsonl`) agree to the
    microsecond:
    - The turnaround is normal. The adapter asserts DATA, releases CLK,
      then releases ATN, and the drive asserts CLK about 63 µs later.
    - By the time iec_read starts, the drive has released CLK (talker ready
      to send).
    - The adapter releases DATA. No CLK comes, so after `eoi_detect_us` it
      acknowledges EOI, holding DATA for about 180 µs, and releases it.
    - The drive never asserts CLK again, and no edge from it is seen before
      `bit_wait_max_us` ends the op.

    In the 2.4 run, iec_talk itself took 1.75 s: the drive did not release
    DATA for the first ATN byte until then, so it was busy (no bound applies
    there, and the talk ended `ok`). This is the C64's read-timeout case
    (ST bit 1 after EOI, which LOAD reports as FILE NOT FOUND): the drive
    has nothing to send on the channel. The adapter's lines and timing match
    iec.md. The cause is in the drive's state, which only its error channel
    shows, and none of the failing runs read it. The host now reads the
    error channel when a load-channel read fails before its first byte
    (directory, read_file) and raises the drive's DriveError, with the frame
    as its cause. The firmware keeps reporting `frame`.

    Questions for the spec:
    1. Should iec_read report "talker ready, EOI acknowledged, then silent"
       apart from a frame error inside a byte, for example as count 0 with
       a flag?
    2. Should host-api.md say that the error channel is read after such a
       read?

## Drive code

Raised while writing [drivecode](drivecode.md) from nybulah's source.

97. **1571 clock bit written by W.** nybulah's nibbler.py (`Nibbler.open`)
    clears VIA1 port A bit 5 with a W, and `close` writes back the port A
    it saved before that. When DOS left the 1571 at 2 MHz, the first W
    changes the clock inside a command. The drive then sends that W's
    response at 1 MHz while the host reads at 2 MHz, and the closing W does
    the reverse. [drivecode](drivecode.md#1571-stream) avoids this: it
    switches the clock with the clock switch first and saves port A after.
    Open on the nybulah side: whether its own sessions should switch the
    same way.
98. **INDEX count in step 3.3.** Step 3.3 said "INDEX count =
    revolutions". In drive/stream.s, revs counts rising index edges and
    each edge sends one INDEX. nybulah writes revolutions + 1 so that whole
    revolutions lie between the first and last INDEX. Step 3.3 now asks
    for revolutions + 1 INDEX bytes.
99. **Stage 3 block address.** nybulah's bench uses 0x8000. Whether
    0x8000-0xBFFF is ROM on a 1541 (a mirror of 0xC000-0xFFFF) is not in
    the sources checked, so [drivecode](drivecode.md#stage-3-transfers)
    names 0xC000-0xDFFF, which is ROM on all three models.
100. **Head placement for the 1571 stream.** nybulah places the head by
     homing on the track 00 sensor, or by DOS's track byte 0x22 checked
     against the sector headers under the head. Stage 3 relies on a DOS
     sector read to place it instead. That this read leaves the head on
     the track is DOS behaviour, not checked in nybulah. Step 3.3's
     comparison with `read_sector` confirms it on every run.

## Fast transports

Raised while implementing fast_open, fast_close and XB.

101. **Released-wait polls.** transports.md#go-sync-and-slices polls the
     SYNC line every `poll_clocks`, first for released, then for asserted.
     The firmware keeps every asserted-phase poll at exactly 6 clocks,
     slice end included (the slice count is an 8-bit inner and an outer
     counter, and each expiry path carries its own poll). In the released
     phase, one poll in 256 comes 8 clocks after the one before, when the
     inner counter wraps. Detection is the first asserted poll after a
     released one, and the first asserted poll stays 6 clocks after the
     released poll, so detection timing is unchanged. The checker requires
     = 6 for the asserted phase and the hand-over, and ≤ 2 × `poll_clocks`
     in the released phase. Should the loop tables state the released-phase
     period separately, or require it = `poll_clocks`?
102. **Slice end while SYNC is still asserted.** If the SYNC line never reads
     released within a slice, the adapter releases go and leaves without
     the grace polls: a drive that read go cannot make a detectable SYNC
     edge while the line is held. `retracted` is set as for any slice end.
     Should the grace polls run in this case too?
103. **XB write staging.** transports.md#usb-readiness states write readiness
     in terms of the OUT banks. The firmware takes the burst's bytes out of
     the banks into a 64-byte buffer before go, and starts the burst only
     when all of them are there, so a host's packet boundaries need not
     match the bursts. The timed loop then reads SRAM, not the endpoint.
104. **CLK asserted alone.** fast_open waits for CLK asserted with DATA
     released. ATN, SRQ and RESET are not part of the condition, since open
     and close use CLK and DATA only.
105. **FakeAdapter model status.** host-api.md#fakeadapter gives the model
     interface as `(in_data, status)`. A write needs a count apart from the
     IN data, and virtual time needs a duration, so status may also be an
     `Outcome` (code, count, detail, flags, seconds); a bare `Status` is
     still accepted. A timed-transport capability is reported only when
     every op it serves has a model, fast_open and fast_close included.
106. **SRQ read longest path.** Rule 6 bounds a timed section by
     `control_service_max_ms` (400 000 clocks). The checker bounds an SRQ
     read burst at 1 MHz with every next fall at its last allowed poll
     (`next_polls`): a full slice, the grace polls and 63 such bytes come
     to 398 545 clocks. The drive's own byte period (40 cycles) gives about
     361 000. The margin under the bound is small: a longer slice or more
     next-fall polls would break it.
107. **Stream ends on the host.** host-api.md gives `srq_stream` a
     `StreamResult` and lists `stream_end` under `TransferError` without
     saying which an end other than done produces. `srq_stream` returns the
     result for done and raises `TransferError` for the others, with the
     parsed `StreamResult` as `.partial` and the status block as `.status`.
108. **Stream lengths in the firmware.** The loop counts data units left in
     24 bits and metadata bytes in 32, so an `in_len` above 2^24 data units
     (about 1 GiB) is served as 2^24 - 1 data units: the stream ends
     truncated there rather than at `in_len`.
109. **Overrun point and the tail order.** The loop checks the IN bank
     (UEINTX RWAL) for every byte after its framing check, so overrun is
     the first byte with no room, which is lost. At an end other than done
     ATN is asserted first, and the rest of the data unit and the terminal
     unit go out while it is held; the status block follows both.
110. **Queued IN reads.** `stream_inflight` queued transfers are kept by
     the libusb backend only. FakeAdapter, record and replay read the same
     transfer sizes one at a time. A session recorded during a stream
     therefore runs the stream without the queue.
111. **Drive end names and an early stop.** `StreamResult.drive_end` names
     0x40, 0x44 and 0x48 "done", "no_index_or_timeout" and "atn". The host
     API has no early stop (ceasing to drain IN); a client that needs one
     limits the stream's length, which ends it truncated.
112. **Which clock program is which.** Resolved by the manifest's
     **target_mhz**. File names have no protocol meaning.
113. **Stage 3 transfer and stream choices.** verification.md does not say
     these, so the tool makes these choices:
     - Blocks go to 0xC000, as W then R. The first R block is confirmed
       against a memory-read of the same range after the session.
     - "Every length 1-4096 once" runs each length once at an offset of
       7 × length mod 64 from 0xC000: R for odd lengths (compared with
       that block) and W for even ones.
     - Rates are bytes over the whole R or W command times, against
       0.8 × the drive-bound rate at the monitor's clock.
     - The 1571 stream reads track 18, side 0. DOS places the head there
       with read_sector(18, 0), and the stream must decode every sector of
       the track, each equal to read_sector.
     - The prep always waits 0.5 s for the motor.
     - The 1581 list reads 10 IDs, with tmo = 20.
     - Step 3.5 stops draining for 0.1 s after the first 4096-byte
       transfer of a five-revolution 1571 stream (or a 1581 ID stream).
       With no second adapter, its ATN hold is recorded as not observed.
114. **"Not run".** A step with no drive code model behind it on FakeAdapter
     is recorded as `not run` (MonitorHub answers `not_supported` for a
     drive it does not model). Firmware never answers `not_supported` to
     an advertised transport, so on hardware the result does not occur.
115. **Monitor transfer timeout.** Each monitor transfer has a command
     timeout of 2 s. That is above the drive's 1 s command window, so the
     drive's watchdog ends a stalled command first.
116. **What "1 edge" in the 2.1 sniff means.** trace.md starts every trace
     with an EDGE that holds the lines at the start. So `edges: 1` with
     `first_lines: CLK|DATA` (stage 2 record 20261219T225359Z) means CLK
     and DATA stayed held for the whole 10 s sniff: no drive released. It
     is not a single wired-OR release. A single release shows as 2 edges.
     Step 2.1 now passes when the first EDGE holds CLK or DATA and the last
     holds neither, so that run still fails, now naming the held lines.
     Device 10 was found hung after the runs, which agrees.
117. **Reset timeout.** The host's USB timeout for `bus_reset` is hold +
     settle + 1 s (`RESET_MARGIN_S`), so with the 30 s settle the firmware
     reports first. "op 0x02: timeout" is the firmware's settle expiry; the
     host's own timeout reads "no status in time". The status block's byte 7
     already carries the lines at completion. The host now raises
     `XumerTimeout` with `.lines` and names the CLK and DATA lines still
     held ("op 0x02: timeout: DATA held"). No firmware change.
118. **Memory-read on a 1541, and what 2.2 sends.** The assumption: stock
     1541 DOS 2.6 and the JiffyDOS drives honour the M-R count byte up to
     255 and answer as note 94 saw on the 1571 (the bytes, then CR with
     EOI). A drive that ignores the count and answers fewer bytes only
     slows `read_memory`, which advances by what it got. The host reads
     each reply to EOI, at most count + 256 bytes, then sends UNTALK.
     Two changes make 2.2 more conservative:
     - `drives()` takes as ROM candidates only the model the 73 text names
       (or the model found before). A 1541 with an unmatched ROM is now
       read from 0xC000 only. Before, the 32 KiB candidates also read
       0x8000-0xBFFF of the 1541, an area outside its ROM's documented
       range.
     - After any failed transfer on a talk or listen, the host sends UNTALK
       or UNLISTEN (best effort), so no drive is left talking or listening.
     Which command left device 10 hung is not known. The next hardware run
     records the held lines at 2.1 and 2.3.
119. **JiffyDOS detection.** A JiffyDOS drive switches protocol when the
     host delays inside an ATN byte, before the last bit. The firmware
     sends each bit with fixed delays and services USB by polling, so no
     such gap is expected. The question for the spec: should timing.md
     bound the longest gap between bits of an ATN byte, so a JiffyDOS
     drive never takes the adapter for a JiffyDOS host?
     **Resolved: bounded.** A row in
     [timing](timing.md#iec-constants) gives the bound.
120. **What the ATN bit-gap bound covers.** Between two bits the adapter
     holds CLK for `talker_bit_setup_us`, timed from the DATA write. The
     time from the previous CLK assertion to that DATA write is not in the
     bound: a few instructions of C (the output write, the timer read, the
     trace record), with no wait, poll, USB service or interrupt. The cycle
     checker works on the assembly sections only, so the bound holds by
     construction rather than by the checker. A checker rule for it would
     mean reading compiled C, which the checker does not do.
121. **Recovery records.** Stages 2 and 3 recover hung drives as follows:
     - The runner calls the stage's recovery before its first bus step
       (2.1, 3.0c) and after any failed step. It aborts any running
       command, releases the adapter's own outputs with `lines_set` if
       any are asserted, and reads the lines.
     - With CLK, DATA or ATN held on a powered bus, it resets with the
       default hold and settle and adds a line
       `recovery before|after <step>`:
       - `recovered` with the held lines and the reset's settle time and
         lines;
       - `held` with the reset's error when the lines stay held;
       - `error` when the adapter cannot be reached.
     - `recovered` counts as passing when a later stage looks for this
       stage's record; `held` and `error` do not.
122. **Step 2.4 on a blank disk.** A listing with no PRG entry is
     recorded with its header, id and entry count, and with `file` as "not
     run: no PRG entry listed". If PRG entries are listed but every one is
     skipped by the name rules, the step still fails, because none reads.
     A blank disk passes 2.5, which reads the header sector, and 2.12,
     which reads all 683 sectors of a formatted 1541 or 1571 disk.
123. **dfu-programmer after the bootloader enumerates.** Stage 0 runs each
     dfu-programmer command only once 03eb:2ff0 is listed (within
     `dfu_wait_ms`). While the command answers "no device present", it is
     run again every `claim_retry_poll_ms` until `dfu_wait_ms` after that
     wait began; another service may be holding the device just after it
     enumerates. Any other failure is not retried. The exit status of
     `start` is still recorded, not checked.
124. **Reopening after a reboot.** For a short time after a reboot, the
     host can still list the old device at its old address, and opening it
     then gives `Disconnected`. Step 1.8:
     - notes the old DeviceInfo before rebooting and never takes a device
       at that address for the new one;
     - finds the application by VID:PID and serial;
     - retries `Disconnected` and "not found" every 0.1 s until
       `app_wait_ms`.
125. **Reset by state: where the constants live, and what is recorded.**
     The spec digest in the identify block is SHA-256 over the whole
     `spec/xumer.toml`, so any change to that file changes the firmware
     image. The reset constants therefore live in `xumer/adapter.py`, not in
     the toml: `RESET_BOOT_CLK_MS` = 500 and `RESET_ATTEMPTS` = 10. The
     firmware is unchanged; the host issues `bus_reset` with `settle_ms` 0
     and then two `lines_wait`.
     - **Bounds and milestones** come from the adapter's own waits (the
       `lines_wait` detail). Host latency between the commands is left out,
       so a replayed session asks for the same bounds. The boot-done bound
       is the settle bound less the boot-started time.
     - **No powered drive:** if the `bus_reset` status shows the unpowered
       pattern, there is no boot to follow. The reset counts as done at once
       (settle 0, one attempt).
     - **Records:** each attempt whose boot did not start becomes its own
       line, `<step>: reset attempt N`, with result `retried` and its held
       lines. `retried` counts as passing when a later stage reads the
       record. A boot that starts but does not finish within the bound
       fails with the held lines and is not retried.
     - **Users:** stages 2 and 3 use the same reset for 2.1, 2.3, the stage
       recovery and stage 3's recovery after a failed monitor session
       (`Monitor.recover` is gone), and so does `xumer reset`.
     - **2.1's sniff:** the sniff follows a no-settle reset. When it ends
       with CLK or DATA held, the attempt is recorded and a reset by state
       recovers the drives before the no-settle reset and sniff run again,
       up to `RESET_ATTEMPTS` times.
     - **Docs:** host-api.md's `reset_bus` signature now shows the 500 ms
       default and no `timeout` argument.
126. **How step 2.12 tells a weak sector from a bus fault.** dos.py had no
     buffer re-read, so `Dos.buffer_transfers` adds one, using the
     block-read path `read_sector` already uses:
     - open a `#` buffer on secondary 2, then `U1:2 0 t s` and the status;
     - read the buffer channel (256 bytes);
     - `B-P:2 0` on the command channel, then read the buffer channel
       again.
     The disk is read once, and both transfers come from the same buffer.
     B-P was chosen over a memory-read of the buffer page because DOS
     chooses the buffer, so its page is not known. B-P is not a disk-write
     command under the safety rules.
     For each error-free sector that differed between the two image reads,
     2.12 records it under unstable_sectors with track, sector, the re-read's
     status and the positions that differed, when the two transfers match.
     The status is recorded even when the re-read gives an error (20-29),
     since the buffer still holds what the drive read. When the transfers
     differ, the step fails.
127. **Stage 3 drive detection, and the 2.12 error codes.**
     - **Step 3.0c** makes a reset by state, recorded like 2.1's attempts,
       and then runs 2.2's drive detection. Every drive then answers with
       its 73 power-up message, so a drive whose ROM matches no
       `DRIVE_ROMS` entry still gets its model from that text.
     - **Step 2.12 codes:** the D64 error-info byte is the DOS code less
       18, and 1 means no error. The record turned that byte back into a
       code by adding 18, so a clean read came out as 19. Each read's
       entry is now its DOS status code: 20-29 for an error sector, and 0
       for a read that had no error.
128. **Memory-read and memory-write within a page.** `read_memory` and
     `write_memory` cut each chunk at the next 256-byte page boundary, with
     at most 255 bytes per memory-read and 32 per memory-write. The fake
     drive's M-R and M-W wrap within the page, as the 1541 did on hardware,
     so the old chunking fails the tests.
     Every user goes through these two functions and so is fixed with
     them:
     - 2.2's ROM reads, so the ROM digests recorded before this change
       were wrong for unmatched ROMs;
     - 2.6's vector and RAM probes;
     - the write-protect sense;
     - the monitor and program uploads (`Monitor.load`);
     - the 1571 clock sense;
     - 3.1/3.2's memory-read check.
     A full page now takes two memory-reads (255 + 1 bytes). The question
     for the spec: does a count byte of 0 ask for 256 bytes on every DOS?
     If so, a page would take one command.
129. **A stage 3 run that hung in the 2 MHz length sweep, and its three
     fixes.** On hardware, 3.2 on a 1571 hung for over 20 minutes partway
     through the 2 MHz length sweep. The next session's first command got
     the status of an earlier srq_write.
     - **Adapter (OUT data of an ended command).** srq_write ends within
       its timeout. Its go and SYNC wait is bounded by the slice and the
       grace polls (cycle checker), and the engine checks the timeout
       between bursts. A new fake_hw test stops the drive after one burst
       at both clocks and for XB, and checks the timeout status within the
       command's ticks with every line released. When a write ended before
       it took all its OUT data, the engine used to decode each packet the
       host still sent as a command header. Each such packet got a
       bad_request status, and its random out_len and timeout_ms (clamped
       to an hour) could start a discard that swallowed later commands.
       Both leave statuses that no command waits for. Now an ended command
       leaves the rest of its out_len to be dropped. Any OUT packet that
       does not decode as a command header is dropped, up to those bytes,
       with no status. The first well-formed header ends the dropping, and
       so do abort and a USB reset.
       Question for the spec: usb.md describes discarding only for
       bad_request, before its status. Should this drop after the status
       be written there?
     - **Host (bounded waits).** Every bulk transfer is now an async libusb
       transfer whose end the host waits for on its own clock. Should
       libusb not end it by its timeout, the host cancels it, waits
       RETURN_WAIT_S more, then raises XumerTimeout and keeps the
       transfer. Before this, a blocking libusb call, and the queued reads'
       wait for a cancelled transfer, had no bound but libusb's. A command's
       status deadline is now one time for the whole command (its timeout
       plus control_timeout_s), not a fresh deadline for each transfer.
       The process was asleep with the adapter idle and an srq_write
       status unread. That fits a host blocked inside a libusb transfer.
       The cause is not proven, because the run left no session record.
     - **Host (stale IN data).** Adapter.open aborts and then reads and
       drops IN packets left by an earlier session. It reads up to
       STALE_PACKETS packets, each with a STALE_WAIT_S timeout. abort
       resets the banks only when a command is running, so a status already
       in the banks outlives it. The same resync follows a status timeout,
       a status for another command, and a fast write that ended before it
       took all its data.
     - **Why the drive stopped** is not settled. The sweep ran at about 28
       transfers per second, so each gap between bursts was a few
       milliseconds. That is far inside the 0.5 s command window and the
       5 s idle window of a 1571 at 2 MHz, so the watchdog would need a
       host stall of half a second. The length reached (about 1340) has no
       bank or page boundary of its own, and the log's last progress line
       was cut by output buffering. One candidate is the f = 8 SRQ write's
       0.31 us set-up and hold slack. A byte the drive's CIA does not
       complete is not a check mismatch, which the monitor would retry.
       The drive waits for the byte, leaves after recv_empty_polls, and the
       next srq_write gets no SYNC. A run recorded with a session file would
       tell these apart.
130. **The drives' answer to RESET in the selftest loopback.** With drives
     present (they answered ATN), a CLK or DATA change seen while the
     adapter asserts RESET is recorded as the drives' answer and is not
     cross-talk. An ATN or SRQ change still fails the RESET loopback. After
     the RESET loopback, a reset by state (`reset_bus`, settle 30 s)
     replaces the plain wait for CLK and DATA released. Its settle time,
     attempts and lines are recorded, and a reset that does not settle
     fails the loopback. The fake bus models the answer as its reset answer lines.
131. **A 2.2 ROM read that stalled with no output, on hardware.** On
     build 5cf1e97, 2.2 stopped at 79.1 kB of the drive ROMs. Nothing was
     printed for 180 s before the run was killed, and afterwards a drive
     held CLK alone. The session file was never written.
     - **Session files** are written as the session runs. The header goes
       first, and each exchange is one JSON line, flushed at once. close
       rewrites the header with the identify block. A killed run leaves
       every exchange up to the kill, with identify null in its header;
       such a file still replays.
     - **Output.** Step records were printed to stdout without a flush.
       When stdout is a file or a pipe, finished records could therefore
       sit in the buffer while only the progress bar, on stderr, showed.
       Every printed result is now flushed.
     - **Silent waits.** The memory-read and memory-write helpers used
       dos_command_timeout_s (30 s) for each IEC op. One memory-read is
       several ops (LISTEN, the command, UNLISTEN, TALK, reads, UNTALK). A
       drive that stopped mid-talk could therefore keep the host silent
       for a minute or more: 30 s for the read, then 30 s for the UNTALK
       after it. The recovery's reset by state came on top of that. These
       helpers now use command_timeout_s (5 s) per op. A memory-read of at
       most 255 bytes takes well under a second at standard IEC speed. DOS
       commands that move the disk keep the 30 s.
     - **Events.** Every timeout status, every status not received in
       time, and every talker recovery is passed to Adapter.on_event.
       Stages 2 and 3 record them at once under the running step, as
       "STEP: timeout" (result "noted") and "STEP: talker recovered"
       (result "recovered"). passed_record accepts "noted".
       The longest silent wait is now one op's timeout. That is 5 s for
       memory reads, 30 s for DOS commands that move the disk, and a reset
       by state's settle wait.
     - **Talker left holding CLK.** After each memory-read (on an adapter
       opened raw, whose image has the raw capability), the host reads the
       lines. If CLK is asserted, it sends UNTALK and waits for CLK
       released. If CLK stays held, it makes a reset by state. A
       memory-read that failed and left CLK held is cleared this way and
       tried once more.
     - **How much 2.2 reads.** Once the 73 text names the model, only that
       model's ROMs are candidates. So each drive gives exactly its ROM:
       16 KiB for the 1541, 32 KiB each for the 1571 and the 1581. That is
       80 KiB for the three drives, the full set and nothing more. The
       progress counts 81 152 bytes, because each drive's last page is read
       before the meter starts. The match is a SHA-256 over the whole ROM,
       so no digest comes from fewer bytes. Two ways to read less: a
       per-run cache keyed by the last page's digest (as Dos already keeps
       within one adapter), or an on-disk cache of it. Either would also
       spare 3.0c its second read of the same 80 KiB. Not done here.

132. **A second 2.2 stall: an iec_read that got neither data nor a
     status.** On build 5cf1e97 with the host of note 131, 2.2 stopped
     again at 79.1 kB, this time with a session file. The last exchange
     sends the iec_read header (count 0x1FF, timeout 5000 ms) after
     M-R $F900 255 to device 10, a 1541. No bulk_in record follows: no
     data, no zero-length packet, no status, no error. The run was killed
     180 s later, and the drive held CLK alone.
     - **Firmware.** iec_read waits for the talker's ready to send in
       slices of bit_wait_max_us. After each slice it returns to the main
       loop, which checks the command timeout on every poll. Every wait
       inside a byte is bounded by bit_wait_max_us or eoi_detect_us. A
       fake_hw test now runs this case with the hardware's numbers: a
       talker that holds CLK and never becomes ready, a 0x1FF read and a
       5000 ms timeout, with the poll time taken from the fine clock. Each
       poll returns within one slice, and the read ends with timeout at
       its limit, all lines released. No unbounded wait was found, and the
       firmware is unchanged.
     - **Host.** Iec.read goes through Adapter.command: one bulk_in for
       the data, then one for the status, both bounded by the host clock
       (note 129). A test now runs this read through the real
       LibusbHandle code, with a libusb stand-in where the device sends
       nothing. It covers a libusb that times the transfer out and one that
       never ends it and ignores the cancel. Both raise XumerTimeout
       within timeout + control_timeout_s, plus return_wait for each
       transfer given up, and pass a "timeout" event on. So the Python
       waits are bounded whenever libusb's calls return.
     - **What the record rules out.** Had the firmware ended the read,
       with any status, its zero-length packet would have ended the host's
       bulk_in. That would have left a record, data or error. Had libusb
       timed the transfer out, an error record would follow. Neither
       happened, so the process did not come back from one call inside
       bulk_in: the submit, the event handling with its short timeout, or
       the cancel. All three are libusb calls, and which one hung, and why,
       is not known. The next open's stale-packet drain tells whether the
       firmware ended the read: a status left in the IN endpoint is
       dropped there and shows as a bulk_in record with data.
     - **Stall stacks.** To catch the place next time, a recorded session
       now writes every thread's stack to SESSION.stacks when no exchange
       ends for 60 s, and every 60 s after that (Python's faulthandler,
       which works even while a C call holds the interpreter). The 60 s is
       above the longest single wait (a 30 s DOS command or a reset by
       state's settle wait), and below the 180 s the stage watchdog allows.
       close removes an empty stacks file.
     - **Why the 1541 stopped.** The read was the 117th memory-read to
       device 10 since the bus reset. Both stalled runs stopped at the
       same byte count, and every earlier 1541 read returned 256 bytes
       (the 255 asked for, then a CR) with all lines released afterwards.
       So the stop repeats, and the CLK held alone afterwards fits a drive
       that turned the bus around as talker and never became ready to
       send. The session has no line trace to tell more. The two likely
       causes differ in what they depend on: the address (something the
       1541 does on a memory-read of that page), or the history (some state
       built up by the earlier commands). `xumer trace --active -- mr 10
       0xF900 255` right after a bus reset repeats only that read, with
       the trace on. If it stops, the cause is the address, and smaller
       counts at $F900 narrow it down. If it does not, the cause is the
       history.
133. **The sent byte as one timed section, and talker recovery.**
     Implements `talker_bit_hold_max_us` and
     [JiffyDOS detection](iec.md#jiffydos-detection).
     - **Section.** xu_iec_send_byte (timed.S) is the wait loop for
       DATA released, whose act is the first bit's CLK assertion with its
       DATA, then the eight bits, the data bits taken from the byte with
       `sbrs`. Every byte the adapter sends, under ATN or not, goes
       through it. The C code writes the byte's EDGE records after it
       from the schedule in timed.h.
     - **Cycle checker.** DATA write to CLK release 1120 clocks, CLK
       release to assertion 960, assertion to the next DATA write 10. CLK
       held per bit, minimum and maximum: 1130 and 1130 clocks (70.625 µs
       on every bit, the first from the act write), against 1120 to 1440
       (70 to 90 µs). Wait and byte together take at most 29086 clocks,
       under half a wrap of fine time. 15 timed sections, 0 failures.
     - **Build.** Commit 9b143d09e8771a7d0b08c735130a628e1ea9b250 (the
       build id), not dirty: full.hex sha256
       0d97bca0f402ef438b3774687db0045ee3088f110dd3042898c193223f65e2fd,
       minimal.hex sha256
       aabb2dfd62c7e51369179b4d53eb0152c8613951138500578865ce8c7ad7d511.
       The commit adding this note changes only the build id.
     - **Host.** A memory-read or a channel read that fails with CLK held
       sends ATN and UNTALK, waits `TALKER_RELEASE_S` for CLK and DATA
       released, and resets by state only if one stays held. Stage 2
       recovery tries ATN and UNTALK first when CLK is held. The active
       trace analysis checks the hold per bit.
     - **Tests.** Firmware unit tests: 1860 checks, 0 failures, 98 % line
       coverage. A fake_hw listener times CLK held on every bit of every
       byte it receives, under ATN or not. pytest: 371 passed, 97.55 %
       coverage.
     - **Read as ambiguous.** (1) The first bit's CLK assertion is also the
       talker's answer to the listener's ready, so the section starts with
       that wait, bounded at 0x3000 clocks per call. For an EOI byte the
       ready wait stays in C, and the section waits for DATA released
       after the EOI acknowledgement, called again until
       `bit_wait_max_us`. (2) The first bit has no DATA set-up of its own.
       Its DATA goes out with its CLK assertion, so its set-up is the hold.
       (3) "A line stays held" is read as CLK or DATA after a failed read,
       and as CLK, DATA or ATN in stage recovery, as before. (4) Sent bytes'
       EDGE times come from the schedule, so the hold check of an
       active trace checks the schedule, not the bus. A sniff trace or a
       scope measures the bus.
134. **DATA released through the start of every sent bit.** Implements
     `talker_data_setup_us` and corrects note 133's point (2), which put
     a bit's DATA out with its CLK assertion: every drive then gave
     `frame` on its first command.
     - **Section.** Each bit of xu_iec_send_byte: CLK asserted with DATA
       released (the wait's act for the first bit), DATA written to the
       bit's value 80 clocks before the CLK release, CLK released for 960
       clocks, then CLK asserted with DATA released, which starts the next
       bit or ends the byte.
     - **Cycle checker.** CLK assertion to DATA write, DATA released:
       1050 clocks on every bit, bit 0 included, against hold − set-up
       (1130 − 80). DATA write to CLK release: 80 (5 µs). CLK held per
       bit, minimum and maximum: 1130 and 1130 clocks (70.625 µs), against
       1120 to 1440. Wait and byte: at most 29086 clocks. 15 timed
       sections, 0 failures.
     - **Build.** Commit dbdbb5619d867f8ac255d76c3e2f1d2464cc9b6c (the
       build id), not dirty: full.hex sha256
       5a38905a48384e1fb4c7b6db4d15570f23604a97a456fa2e84539c23b74cd986,
       minimal.hex sha256
       284c5adaa302e8f0dd3ee406e2c755199eb3225ff7793071004ba204016f1d0c.
       The commit adding this note changes only the build id.
     - **Tests.** The fake_hw listener can see DATA released (every
       listener ready) only 50 µs after releasing it. With the schedule of
       note 133 it lost the LISTEN byte; with this one it gets every byte.
       The traced write's edges show DATA released at each CLK assertion
       and written 1050 clocks after it. The active trace analysis checks
       `talker_data_setup_us` both ways, and the hold against
       `talker_bit_setup_us` and `talker_bit_hold_max_us`.
     - **Read as ambiguous.** The `talker_bit_setup_us` row in iec.md
       still says "DATA set to CLK release". The section and the trace
       analysis read it as the least CLK hold, as JiffyDOS detection
       says, and `talker_data_setup_us` as the DATA set-up.

135. **Standard IEC follows the reference firmware.** The values derived
     from the public table by rule (typical for own actions, twice the
     minimum, table maxima for waits) gave a bit loop the drives did not
     follow reliably on a bus of three: frame errors on different ops and
     drives from run to run, and a JiffyDOS host detection when the hold
     ran long. The adapter now copies the proven ZoomFloppy sequences and
     timings ([iec](iec.md#byte-sequences)): 75 µs set-up with DATA
     released, DATA 2 µs before the CLK release, 20 µs valid, 100 µs
     between bytes, 40 µs after the first ATN acknowledge, EOI detected at
     400 µs and acknowledged for 70 µs, 2 ms bounds on every edge wait,
     and a listener that keeps its frame ack asserted until the next
     byte's ready.

136. **The step list in firmware, and on emulated drives.** Implements
     note 135.
     - **Section.** Each bit of xu_iec_send_byte: CLK asserted with DATA
       released for 1200 clocks (75 µs), DATA written 32 clocks (2 µs)
       before the CLK release, CLK released for 320 clocks (20 µs). The
       hold is 1232 clocks (77 µs).
     - **C paths.** Talker start, for every op but iec_read, waits up to
       2 ms (polled every 10 µs) for ATN and RESET not both asserted,
       asserts CLK (and ATN) with DATA released, waits for DATA, then
       `talker_ready_delay_us`; iec_write as talker does the same without
       ATN. Each byte waits `between_bytes_us` after its frame ack, so the
       end of an ATN phase follows that gap. The turnaround writes CLK and
       DATA with ATN released, then DATA alone. An error in an IEC op
       waits `frame_to_atn_release_us` before releasing the lines. The
       listener fails `timeout` after `talker_ready_wait_max_ms` with CLK
       held, keeps its frame ack until the next byte's ready and waits
       `listener_ack_gap_us` after it. A wait longer than one wait section
       (0x7000 clocks) runs as several; USB is still serviced every 1 ms
       between the slices of an unbounded wait.
     - **Cycle checker.** CLK assertion to DATA write, DATA released:
       1200 clocks on every bit. DATA write to CLK release: 32. CLK
       release to assertion: 320. CLK held per bit: 1232, against 1200 to
       1440. Wait and byte: at most 24782 clocks; longest path 24816. 15
       timed sections, 0 failures.
     - **Build.** Commit ddb5ced80548196b4a8516658ee4dd2943c156e2 (the
       build id), not dirty: full.hex sha256
       b14285be2826153c4956ef8823408acce7f24f72b4fa2653d2e22932f617a63b,
       minimal.hex sha256
       1aa9613849dfd89d01109b67d0f333651ecb132b974c0218c0a7178ea79e9f31.
       The commit adding this note changes only the build id.
     - **Emulated drives.** xumer.emubus runs the step list, timed from
       the toml, against vagrant-moses drives on one bus: a 1541 at 10, a
       1571 at 8 and a 1581 at 9. Each wait acts 17 clocks after the
       sample that sees its edge; ops are at least 1 ms apart, as USB
       commands. After a bus reset, 102 rounds of LISTEN 15, M-R, UNLISTEN,
       TALK 15, read to EOI, UNTALK on each unit (306 reads), then M-W with
       EOI on each, read back. Every byte arrives and no line stays held,
       with the stock DOS ROMs and with the bench's JiffyDOS ROMs. M-R
       answers up to the end of its address's page, then CR (note 94),
       and a count of 13 gave one byte (read as the command's CR, it
       seems), so the test avoids it.
     - **The earlier schedule fails there.** With the values before note
       135 (65.6 µs with DATA released, 5 µs data set-up, 60 µs valid, no
       ready delay, ATN released before DATA in the turnaround), the same
       run fails on every transaction, not now and then as on the bench:
       stock ROMs, frame or no_device on the 1541 and 1571 at the
       secondary address byte and no_device on the 1581; JiffyDOS ROMs,
       the first ATN byte's ready never comes and DATA stays held. Two
       values each break it alone: the first bit's CLK hold, and the
       ready delay. The stock 1541 and 1571 and the JiffyDOS 1571 first
       look for CLK asserted some 70 µs after releasing DATA for a byte;
       with a shorter first hold they miss bit 0 and take bit 1 for it.
       They need a CLK hold of 76 µs or more here (a 74 µs set-up with the
       2 µs data set-up; 72 fails), so 75 leaves about 1 µs. The 1581 and the JiffyDOS 1541 take any
       set-up from 60 to 90 µs.
     - **Read as ambiguous or in conflict.** "ATN and RESET not both
       asserted" is read literally: one of them alone is not busy, where
       the firmware before refused either. The 2 ms bus-free wait has no
       toml key. iec_read has no bus-free check, as talker start is not
       one of its steps. The listener's byte is not one timed section: it
       is the C path of note 133 with a wait section per edge, and an
       active trace writes records between the edges. Holding a byte's
       records (up to about 40) until the byte ends took the full image's
       RAM to about 90 bytes of stack. Its worst case, 400 + 70 + 2000 +
       16 × 2000 µs, is 34.5 ms without USB service, over
       `control_service_max_ms`.

137. **The set-up window, the listener byte bound and the ATN gap.**
     Implements the spec changes after note 136.
     - **Section.** CLK asserted with DATA released for 1280 clocks
       (80 µs), DATA written 32 clocks before the release, 320 clocks
       released; hold 1312 clocks (82 µs), against 1280 to 1440. Wait and
       byte: at most 25422 clocks; longest path 25456. 15 timed sections,
       0 failures.
     - **Listener byte.** From step 4, every edge wait is cut to what is
       left of `listener_byte_max_us`; past it, `frame`. A static assert in
       iec.c holds one listener poll (a 1 ms slice for the ready, the EOI
       detect and acknowledge, the byte, the ack gap and a failure's
       release: 11.54 ms) under 21 ms, `control_service_max_ms` less
       `service_pass_max_ms`. A fake_hw talker holding CLK about
       1.9 ms per bit gets `frame`, the longest poll at least 10 ms and at
       most 21 ms; without the bound it read the byte.
     - **ATN gap.** The engine keeps the coarse time each op ends; an op
       whose first segment is an ATN phase waits until
       `atn_gap_min_us` has passed (a whole 4 µs tick more) before talker
       start. The first ATN phase after power-up does not wait.
     - **Count 13.** read_memory and write_memory split a 13-byte chunk
       into 12 + 1; the fake drive reads a count byte of 13 as none.
     - **Build.** Commit d8b86be8765fffe58cdfcf85180ec95523b2436e (the
       build id), not dirty: full.hex sha256
       d100fef3f868929ff78ccc7f40f6217b3b7e50ee8c8abcdda7d6ff615751b7e2,
       minimal.hex sha256
       6c67e13aafdd19660c6436e8ba7c44b85955b1a11d62134d86a59610e690256c.
       The commits adding this note change only the build id.
     - **Emulated drives.** The shared-bus run, with no host gap between
       ops, now reads in Dos.read_memory's chunks: 321 TALK transactions
       per ROM set (306 reads, 12 more where a count of 13 split, 3 M-W
       read-backs), every byte right and no line held, stock and
       JiffyDOS. Set-up sweep, each drive alone, 66 to 98 µs: the stock
       1541 needs 74, the stock and JiffyDOS 1571 need 76 (74 fails
       there), the 1581s and the JiffyDOS 1541 pass from 66. So 80 leaves
       4 µs at the 1571, not the 6 of iec.md's floor of 74. With no ATN
       gap and no host gap, every drive alone fails the TALK after a
       command's UNLISTEN: the stock 1541, 1571 and 1581 and the JiffyDOS
       1571 never get ready (`timeout`, on its TALK byte; the JiffyDOS
       1581 on its secondary address), and the JiffyDOS 1541 answers with
       a reply that does not end in CR.

138. **The listener's byte as one timed section.** Implements iec.md's
     receive section (spec-listener-section 43e6369).
     - **Cause, confirmed offline.** simavr 1.6 ran the firmware's own
       recv_bits (iec.c and timed.S, built as for the full image, with a
       USB bank that is always free) against a scripted talker. With the
       receive in C, each wait cost the C between one asm wait and the
       next (wait_load, wait_store, the 32-bit time sums, trace_edge):
       untraced up to about 112 µs per edge, traced up to about 225 µs
       (records written into the IN bank between edges). Two waits a
       bit, so the listener falls behind once a bit period is shorter
       than about 160 µs untraced and 215 µs traced; a level-triggered
       wait then catches the next phase and the byte is lost (the
       talker sees no frame ack and keeps CLK). The emulated drives'
       shortest bit periods are about 184 µs (1581), 188 µs (JiffyDOS
       1541) and 191 µs (1541, 1571): untraced reads passed with little
       margin, traced reads failed on every drive.
     - **Talker data valid.** In emulation the shortest CLK release of a
       talker bit is 75 µs on the 1541 and 1571 at 1 MHz, stock and
       JiffyDOS, and 46.5 µs on the 1581 (status read). The checker
       bounds against the public `t_v_min`, which is under all of them;
       test_emubus checks that each drive's release is longer.
     - **Section.** xu_iec_recv_byte releases DATA, waits for the first
       CLK assertion (`eoi_detect_us`, or `bit_wait_max_us` after an EOI
       ack), then each release and assertion within `bit_wait_max_us` of
       the edge before and the byte within `listener_byte_max_us` of the
       first assertion; each sample reads CLK and DATA together and the
       eighth assertion writes the frame ack. Stamps of the 16 bit edges
       go to a fixed buffer on the caller's stack (no RAM added to bss);
       the C unwraps them, puts fine time back across the wraps a slow
       byte spans and writes the trace records after the section. An EOI
       byte runs the section twice, around the EOI ack, which stays in C.
       Trace edges of a received byte are now the CLK edges with DATA as
       sampled at each; the talker's DATA changes between them are no
       longer separate edges.
     - **Bounds.** Longest sample to sample, through an edge included,
       55 clocks (3.4 µs) against 320 for `t_v_min`; sample period 15;
       sample to frame ack 12 clocks; each stamp within 32822 clocks of
       the one before; longest path 193888 clocks. In simavr every byte
       arrives with talker phases down to 5 µs, traced and untraced, a
       byte of 8.9 ms (two wraps) arrives with fine time right after it,
       and one past `listener_byte_max_us` gives frame.
     - **Build.** Commit 8473498aa4711272b1a47675c7c0731824c472a4 (the build id), not dirty: full.hex sha256
       5719796093b2ea0a55bc4f226f244df6120286d1b238a0dda7b45efb78e7cd17,
       minimal.hex sha256
       cd9a90b6c1a4decf3e07507b26c5c79ea07c055ed2def854867f079fdcd6fed8.
       The commit adding this note changes only the build id.

139. **The 2.3 stall, and line-op waits past the fine clock's span.**
     - **What the record shows.** The session's last record is the
       lines_wait's bulk_out (t = 203.340 s, tag 0x0f14, mask CLK|DATA,
       29917 ms). The stacks file shows the host in bulk_in with a
       deadline (until) 2266879.614 and 30.215 s left of its 30.417 s:
       it was taken 0.2 s after the status read was submitted, not 180 s
       on. The host was waiting within its bound when it was stopped. The
       newline before the stall came at the end of 2.2, whose 189 s ROM
       progress line is rewritten in place, so a watchdog on new lines
       would see more than 180 s with nothing new.
     - **Host.** The same wait from a silent adapter on the test clock
       raises the timeout at 29.917 s plus the command margin, whether
       libusb ends the transfer or not; it passes before and after this
       change.
     - **Firmware, the 2.3 wait.** In fake_hw the 29917 ms wait for CLK
       and DATA released, released 1.03 s on, ends ok with 1030000 µs;
       it passes before and after this change.
     - **Firmware, long timeouts.** During a command the tick time came
       from the 32-bit fine time over 64, which wraps after 2^32 clocks
       (268.4 s): from there the ticks step back by 2^26, so a
       lines_wait (or any line op) with a timeout above 268435 ms never
       timed out. Reproduced in fake_hw with timeout 268436 ms (no poll
       ended); fixed by xu_fine_ticks, which counts the 16-bit wraps, for
       the command clock and at fine time's end. lines_wait's detail
       places the fine time's wraps from the ticks since the command
       began. The sweep, 1 ms to `timeout_max_ms`, ends every wait at the
       timeout with detail equal to it, and every wait released at half
       its timeout at the release.
     - **Build.** Commit b6a43a83534712ecfc617ef45a24dd0d9ad87b70 (the
       build id), not dirty: full.hex sha256
       25d154daa1680b2edeb0f090878565d61f21a7facb75584ba50732d6c4a7c015,
       minimal.hex sha256
       acf948c3cbfae0c78aeaf343e62c97f6f95af8cc397019d24e4096230d298f36.
       The commit adding this note changes only the build id.
140. **Stage 3 on ed59299: lost command-channel strings on the 1541.**
     - **The ROM digest in 3.0c.** Of the 128 memory-reads of the 1541's
       ROM, 12 were answered with the status 00, OK,00,00 and a CR
       (13 bytes) instead of the bytes asked for. read_memory kept the
       first count bytes of whatever came: one status byte for a count
       of 1, and all 13 bytes for a count of 255, after which the next
       chunk started 13 bytes on. Two later replies were the bytes of the
       command lost before them (0xEDFF and 0xF900): the drive ran a lost
       memory-read after the talk that should have read it. Every lost
       read is one whose UNLISTEN ended with DATA still held; 52 others
       like it were fine, and none of the 64 that ended with DATA
       released was lost. The host's timing is the same in both groups,
       and stage 2.2 of runs before had no lost reads. The 1571 and 1581
       lost none.
     - **The XB timeout in 3.1.** The record has the xb_write: the monitor
       went in as 19 memory-writes at 0x0500 (585 bytes, sha256
       251e4a7003390b660bc7c0c5936de7ef019d2a1a71e264a35ff1d1ffe013a3fd),
       memory-execute at 0x0500, CLK asserted alone, fast_open ok with
       the bus idle, then xb_write of the 5-byte command with go asserted
       and no SYNC in 2000 ms: timeout, retracted, count 0, lines
       released. The adapter followed transports.md; no burst began, so
       the schedule never ran. Seven of the memory-writes ended their
       UNLISTEN with DATA held, and nothing read the monitor back, so a
       memory-write lost the same way is the likely cause. The record
       cannot show it.
     - **Emulation.** The 1541 on the JiffyDOS image in vagrant-moses
       (EmuBus) answered every memory-read of the ROM, with ATN gaps from
       1000 µs down to 50 µs, alone and with the 1571 and 1581 on the bus.
       The drive's side of a lost string is not reproduced.
     - **Host change.** read_memory sends a memory-read again while its
       reply is not count bytes and a CR, and never sends a count of 12,
       so the shortest status cannot pass as a reply. write_verified
       reads the range back and writes a chunk that differs again;
       upload_and_run and the monitor's upload use it. Each repeat is a
       command lost event. sessiondump --memory lists a session's
       memory-reads and marks the lost ones.
     - **Build.** Commit 38b35bee00375ca1cf89b29a7608d1fb6e30632a (the
       build id), not dirty: full.hex sha256
       f9f2d863d8f4d74a262f6b5abd368f87b7f78d4588f381ea0b0ed660e3d28c9f,
       minimal.hex sha256
       e902f05706548ec1aa8de89f2bec75fe5ace11ae2dca823c75c432d84f7ed582.
       The commit adding this note changes only the build id.

141. **CLK stays asserted after every ATN phase that does not turn around.**
     The adapter released ATN, CLK and DATA together at the end of
     UNLISTEN, UNTALK, OPEN and CLOSE; the reference firmware releases ATN
     only and holds CLK until its next op. With that difference a 1541 lost
     about one command in thirteen on hardware (the next TALK served the
     previous status), while the reference firmware loses none on the same
     bench. The adapter now does as the reference.
142. **CLK held after ATN phases, implemented.** As note 141 and iec.md's
     end of an ATN phase. fake_hw checks that lines_wait, lines_set,
     release_time, fast_open, fast_close, XB, SRQ, sniff and echo each
     start with CLK and DATA released after an UNLISTEN left the adapter
     talker, and that a lines_wait for CLK asserted is met only by a
     drive. In EmuBus a drive program's CLK after M-E meets lines_wait and
     one that only returns does not, with the stock and JiffyDOS ROMs.
     EmuBus's talker now waits for listeners to release DATA up to the
     command's timeout, as the step list says: a TALK after I0 on a disk
     the drive cannot read gets the status where a 1 s bound timed out.
     The host's held-CLK check counts only lines the adapter does not
     drive.
     - **Build.** Commit 892e1d6930595dafc0fac4764b845a1ca7ecbaaa (the
       build id), not dirty: full.hex sha256
       146fec7a7f75d7869a87127048352cce720df33c8995a738499522d53d41390a,
       minimal.hex sha256
       1709ba974cfef0aac134bdcc60d9b0431937f2ff17294fbb0e6a0e3546cab30a.
       The commit adding this note changes only the build id.
143. **Stage 3 on 67a1ee6: an IN packet lost in 3.2 SRQ.** On the 110th
     8128-byte R of the 1571 monitor at 2 MHz, the second 32-byte packet
     of the host's second read never reached the host. The firmware
     finished the op: its status, ok with count 8128 and 127 bursts,
     ended the second read in place of the last 16 data bytes, where no
     later read would find it, so the host waited out the command's bound
     and the step failed. The drive sent every byte and the bus ops around
     it are as before, so neither the drive code nor CLK held after ATN
     phases is involved; the session alone does not say whether the
     packet was lost on the device or the host side, and no other session
     shows one. The host now raises `InDataLost` when IN data ends short
     in its own command's status or a status counts IN bytes that never
     came ([host-api](host-api.md#transports)); the monitor client reads
     the rest of the block and its response and sends the R again.
     FakeBoard's lose_in_after drops one IN packet by slipping the
     host's toggle.
     - **Build.** Commit 065900992bafdef5b22f6a3dac151643e8409738 (the
       build id), not dirty: full.hex sha256
       805b742a67ed77564420a240f5c77bd24ed280cb9d23898e8c14b500b8bf2d5a,
       minimal.hex sha256
       2ca2e9401592129794d0edcb2ef2a70555ae18fc21794ccae10d2fe7ca0b60bb.
       The commit adding this note changes only the build id.
144. **Lost IN packets: the bank hand-over set KILLBK.** Stage 3 on host
     238580a with firmware 67a1ee6 lost 28 of 67 SRQ R blocks at 2 MHz and
     none of 100 at 1 MHz. Every loss was the same packet: bytes 4128 to
     4159, the second bank of the first burst after the host's first
     4096-byte read. The fourth loss in a row of one block exhausted the
     monitor's repeats, which is the check failure that ended the step. The
     timed sections handed a bank to USB by writing 0x7E to UEINTX,
     meaning to clear FIFOCON and TXINI and leave the rest. On an IN
     endpoint bit 2 is KILLBK (datasheet §21.18.15), and 1 kills the last
     loaded bank. Between host reads no IN transfer is pending, so the
     first bank of the next burst is still loaded when the second is
     handed over, and the second is killed. At 1 MHz a burst takes long
     enough that the host's next read has taken the first bank by then.
     The value is now 0x7A, built from the bit names
     ([usb](usb.md#in-banks)), and tools/portcheck.py rejects a UEINTX
     store that may write bit 2 as 1 unless it writes back what UEINTX
     read. On the previous firmware's ELF it flags the seven hand-overs
     (sniff, XB read, both SRQ reads and the capture stream).
     - **Build.** Commit ba26c4a7ff03e6a96a98b7197148d1736acc8164 (the
       build id), not dirty: full.hex sha256
       f9de6aab01f1748d0bdce93067162eceb99cc952afcae62580e31a9c60da4552,
       minimal.hex sha256
       29a85277c79ccef9d35fc18785e67fa9eb0b5ff0fa83c4fb3b20bd650a921e02.
       The commit adding this note changes only the build id.
145. **Stage 3 on 72813e5: 3.3's stream overran because the recorded
     session read it serially.** The 1571 stream of track 18 started
     with START and ended overrun after 65
     data units: the first 4096-byte read took 64 units, and the recording
     handle did not queue the next read, so both banks filled while no IN
     transfer was pending. The status was stream_end, detail 1 (overrun),
     with DATA held. The adapter's ATN stop ran (the status came about
     10 ms after the last unit). The J response then read 00 00 00 with
     DATA held, and the next W (the clock program) timed out with go
     retracted and DATA held, so the step failed on that srq_write. Every
     byte of the response sampled DATA asserted, and ATN was released by
     then, so the drive held DATA after its ATN end. The stop rule
     ([transports](transports.md#stop)) has the drive leave DATA released
     once ATN is released. The drive code's ATN end has not run on
     hardware before (3.5 exercises it), so this is reported against the
     drive code. The recording handle now passes queued reads to the live
     handle and records each transfer as the serial read a replay makes.
     Separately, a failed selftest's step record keeps every check's
     result in its values, and its error names the failed checks, where
     the error was JSON cut at 400 characters; 2.4 and 2.10 keep theirs
     the same way.
     - **Build.** Commit 48c81b65048381acbfe4733dbfdfe0290f151fd7 (the
       build id), not dirty: full.hex sha256
       7db79703bf63accb2fcc9978b363b92e504f57f628cf03ea13a05a1b4a1b0747,
       minimal.hex sha256
       eb7b1665243cb7b11d652121f00ad01994fcd803340036c2f124e8c3b8fa7777.
       The commit adding this note changes only the build id.
146. **Stage 3 on host 9906f3b: 3.3's track decode, not its stream.** The
     one-revolution stream of track 18 ended done/done with 2 INDEX, and
     every unit framed, but 15 of its 19 data blocks did not decode. Two
     causes, both in the host decoder. In 40 of its 74 syncs (128 of 212
     in the five-revolution stream) the drive sent the block's first GCR
     byte, 0x52 or 0x55, and then the sync's end mark; the decoder began
     the block at the end mark and lost that byte. Sync start and continue
     marks always share a position, so no byte arrives while a sync lasts:
     a block now starts at its sync's start mark. Sectors 0 and 1, which
     DOS rewrites, end every revolution in GCR that is not valid after the
     checksum; the decoder required all 325 GCR bytes valid, and now
     requires the ID, data and checksum only, as DOS does. Both streams of
     the session now decode 19 sectors with nothing unparsed (sessiondump
     --streams). The order of the end mark is the drive's, and the spec
     did not fix it; [drivecode](drivecode.md#1571-stream) now does.
     - **Build.** Commit e3f7f0f872327e7fc687e5077911ee61aa136daf (the
       build id), not dirty: full.hex sha256
       b837ef1fd1b384dbb6696d617884d549d86f436a05eb3afcd203edb1fc7ab2af,
       minimal.hex sha256
       6559ade8305420c31193cdcc4481ee6318e3a10f7afc9ebbbc92e7d4115ee086.
       The commit adding this note changes only the build id.
147. **Stage 3 on host 17da3a8: DOS could not read track 18
     after the streams.** Both streams decoded all 19 sectors, so the disk
     read well in the same session. The close then ran as the spec said:
     1 MHz, prep with pbset 0 (motor, LED and density bits all 0), the
     saved zero page, PCR and port A written back, DOS's 2 MHz clock
     restored by the monitor's exit, Q, fast_close and UNLISTEN, each with
     a good status, and no bus reset. The first DOS read after it, U1 of
     18/0, answered 21, READ ERROR,18,00 after 1.5 s. This note first
     blamed the density bits, which was wrong: DOS sets them itself before
     every job, head moved or not, so keeping them is harmless but was not
     the cause, and 3.3 failed the same way on host 22347e8. The cause is
     the motor (note 148).
     - **Build.** Commit 56387930062e5f622f04700d23f01d7b85458d53 (the
       build id), not dirty: full.hex sha256
       c8dcc98b3d14e56cfbb70e20653c1379c490702f9515dc98207920613a5b4fd2,
       minimal.hex sha256
       63b6ce2689a97486966b5bb157fdbd6b892e7d9ab323d27392d8c890e882f5db.
       The commit adding this note changes only the build id.
148. **Stage 3: the 1571 stream's close stopped the motor behind DOS.**
     DOS keeps the spindle motor's state in RAM: 0x3E holds the drive
     whose motor runs (0xFF for none), and 0x20 its running and
     motor-off-countdown bits. Its job loop (native mode 0x92EE-0x92F5,
     1541 mode 0xF2D8-0xF2DF in the JiffyDOS 1571 ROM, the same in stock
     DOS) starts the motor only when 0x3E names another drive; only its
     own motor-off path clears VIA2 port B bit 2 together with setting
     0x3E to 0xFF. Step 3.3 reads 18/0 just before the monitor starts, so
     0x3E is 0 there. The close's prep cleared bit 2 and left 0x3E and
     0x20, which lie below the saved 0x60-0xFF, so DOS's next read ran
     with the motor stopped, found no sync, and answered 21. The registers
     the close writes back match what DOS had: PCR 0xEC (CA2 low, byte
     ready off) is DOS's idle value, and both job loops set CA2 high
     before a job; ACR was 0x40 at open and is written 0x40; port A goes
     back with only the clock bit cleared, which the monitor's exit
     restores. The close now saves VIA2 port B at open and passes its
     motor, LED and density bits as pbset
     ([drivecode](drivecode.md#1571-stream)). FakeDrive models DOS's motor
     state from the ROM, and with the old close the fake stage 3 fails
     3.3 with 21. 3.3 also records VIA1, VIA2, the CIA, zero page
     0x00-0x5F and 0x02AC before the streams and after each close, also
     when it fails, so the next hardware run gives the diff either way.
     - **Build.** Commit a3a92b0684852073b528dd20ab0c81fa9fdae4f7 (the
       build id), not dirty: full.hex sha256
       44034f344ce3c33c98260d117420dae0bb3a9f6e9cd2e381e7cc63a4b255aafb,
       minimal.hex sha256
       e24aed00d24f5dbed7a2150bdf34a328b458d79bc894f906033b496679ff3a9c.
       The commit adding this note changes only the build id.
149. **Stage 2 on host c995361: 2.11 saw no drives, then DATA as RESET
     cross-talk.** Three drives were on the bus and had passed 2.1-2.10.
     The ATN loopback asserted ATN alone: the lines_set status already read
     ATN and DATA, but the read 1.35 ms later read ATN only, so
     drives_present stayed false. After ATN was released DATA was still
     held, the RESET loopback started with it, and RESET's release of it
     counted as cross-talk because the answer to RESET is excused only with
     drives present. DOS's ATN service (JiffyDOS 1541 0xE85B: 0x1800 = 0x12,
     DATA and ATN acknowledge) goes straight to byte receive (0xE9C9), which
     waits only while CLK is held (0xE9CD) and releases DATA as soon as CLK
     reads released (0xE9D2). With CLK released, every drive drops DATA
     within its ATN service time, so the 1 ms read was a race. Emulated
     1541, 1571 and 1581 drives, stock and JiffyDOS, drop it between 0.3 and
     1 ms. With ATN and CLK held together they hold DATA as long as CLK is
     held, and release it within 0.5 ms of ATN's release. The adapter
     holding CLK after ATN phases (PR 61) is not involved:
     selftest drives the lines itself. Presence is now a probe of ATN with
     CLK, each loopback line starts on a bus read released (lines_wait),
     and FakeIec models DOS's answer by line state: DATA while ATN and CLK
     are held, for atn_free_s under ATN alone, and for atn_release_s after
     ATN's release. The stage 1 1.3 loopback failure on 72813e5 is likely
     the same race; its record is cut short, so that is not shown.
     - **Build.** Commit ae68a114fc80a4720c298f155514a5ac6c8d7fe6 (the
       build id), not dirty: full.hex sha256
       e9999f556a946d448ce1ea1c503706b9aa72210d6d2fdf1e5585c5815eedfa5a,
       minimal.hex sha256
       24bdb2fae28efcaa0ff1ea0f3888ac4e66a3857ad50fed1832755fe81dee4ecb.
       The commit adding this note changes only the build id.
