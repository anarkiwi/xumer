# IEC drive interfaces and loopback evidence

A DATA low during ATN can come from a gate before the drive CPU handles
attention. A DATA low after ATN can come from a port latch or a gate that
has yet to be disarmed. Check for an existing assertion before attributing
a transition to RESET.

## Scope

The ROM SHA-256 values from replaying the identification reads in
`sessionA/baseline.jsonl` (adapter build c995361) match the three private
JiffyDOS images used below. The table gives digest prefixes. ROM identity
does not establish the physical board revision. The component references
are for these Commodore drawings.

| Unit | ROM | Reference interface |
|---|---|---|
| 8 | 1571 4c0277542ec3 | [310420](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1571/310420-full.gif), [service manual, gate array](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1571/1571_Service_Manual_Preliminary_314002-04_(1986_Oct).pdf#page=12) |
| 9 | 1581 ed5fd5b75b20 | [250471, drawing 252380 rev 4, sheet 3](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1581/1581-17.gif) |
| 10 | 1541 d4e5033a856f | [251748 rev E, VIA](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1541/short-251748-rev.E-left.gif), [serial interface](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1541/short-251748-rev.E-right.gif), [1541-II 340503 variant](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1541/1541-II.340503.gif) |

## Attention and ownership

With the serial port configured for standard IEC, PB0 and PB2 sense
asserted DATA and CLK. PB1 and PB3 drive them through open-collector
inverters. PB7 senses asserted ATN. A second path can sink DATA regardless
of PB1. Let A be 1 for asserted ATN and B the PB4 output bit.

- On the 1541, UD3 (74LS86) and UB1 (7406) sink DATA for A XOR B.
  ATN also reaches CA1 of the 6522. B is normally zero at idle.
- On the 1571, U9 is the IEC VIA. The acknowledge path runs through the
  64H156 gate array and U16. The drawing identifies the gate pins.
  The XOR truth table here is from the native drive model. The fast
  serial path also involves the 6526 and its direction control.
- On the 1581, the 8520 uses FLAG for attention. U7 and U11 sink DATA
  for A AND B. B is normally one at idle. The 8520 also supports fast
  serial through the direction-controlled buffers.

The 1541 drawings show no fast serial engine. The 1571 and 1581 can
drive SRQ and DATA in fast mode. Include only enabled outputs in the
wired OR. With the CPU stopped after boot, changing PB4 while PB1 is
clear and toggling ATN gives the gate truth tables above in vagrant-moses
0.45.0. A second host-side acknowledgement would duplicate that behavior.
See the [native gate tests](https://github.com/anarkiwi/vagrant-moses/blob/v0.45.0/tests/test_drive_timed.py).

## ROM paths

These are instruction addresses in the identified ROMs. In isolated
native traces after three seconds of emulated boot, assert ATN with
CLK low for 2 ms, release ATN, then release CLK 2 ms later. DATA goes
low on the initial edge, before the port writes below.

| Drive | Port B | Attention handler | Return to idle |
|---|---|---|---|
| 1541 | $1800 | $E876 writes $12 | $EA50 writes $00 |
| 1571 | $1800 | $B01B writes $12 | $EA50 writes $00 |
| 1581 | $4001 | $ABEF writes $02 | $AEE1 writes $10 |

All three handlers take over DATA with PB1 while disabling the ATN
acknowledgement. The receiver tests CLK through PB2 (1541 $EA17,
1571 $B16B, 1581 $ABF7). Releasing CLK while ATN is active lets the
receiver advance into byte reception. Holding CLK through ATN release
keeps the probe out of that path. The recorded host timestamps do not
resolve the precise ordering of pin changes within a firmware command.

At startup the 1541 ($FF15) and 1571 ($A65C) load $02 into port B.
Both enable outputs with $1A at $FF1A, holding DATA low, then clear
port B at $EBDC. The 1581 writes $D5 at $AF32 and $3A to the direction
register at $AF37. PB1 and PB3 are clear and PB4 enables attention.
These initializations explain a possible DATA hold during boot. They
do not account for the full startup signature. In isolated boot traces
up to 1.5 s the native models showed DATA holds on the 1541 and 1571
and no corresponding CLK hold on any of the three. A bare native reset starts the ROM immediately. It skips the
interval during which the board holds the CPU in reset.

## Electrical and timing constraints

The reference boards each show 1 kΩ pull-ups on ATN, CLK and DATA.
Three such powered boards give about 333 Ω in parallel on each line.
The SRQ load depends on the board variant. The 251748 drawing passes
pin 1 between connectors, while 340503 shows an additional pull-up.
Input buffers and filters differ between boards. The adapter sees its
own input threshold. Do not infer a drive threshold or cable capacitance
from an adapter poll alone.

The connector RESET line and each board's internal reset are different
nodes. The 1571 uses R32 (4.7 kΩ), C28 (47 µF) and Schmitt logic.
The 1581 uses RP2-2 (2.7 kΩ), C20 (47 µF) and Schmitt logic. The
251748 routes serial reset through R57 to R25 and C46
([1541 reset circuit](https://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1541/service/Page_06.html)).
The separate 555 is outside that path. The nominal RC products on the 1571 and
1581 are about 221 and 127 ms. Neither is a specified reset duration.
Keep the reset circuitry, port state before initialization and DOS boot
separate from the wire rise time.

## Recorded checks and proposed regressions

Use the six private sessionA files matching `loop*.jsonl`. Match command
headers to status by operation and tag. Use firmware detail clocks for
release measurements and detail microseconds for line waits.

- All 160 release commands (32 per line) saw high on poll one, six
  clocks at 16 MHz. This bounds the first observed high to 0.375 µs.
  A zero hold parameter on some ATN commands requests no minimum hold.
  It does not establish the actual pulse width.
- In loop-single, loop-double-pulse, loop-free-clk and loop-coincident,
  one all-lines wait per file timed out with DATA low. The next two
  control reads gave bus/outputs $04/$00 then $14/$10. DATA was low
  before RESET in all four cases. Neither the owner nor continuous
  assertion between samples can be recovered from these reads.
- In loop-guarded and loop, all 22 RESET-only samples gave $10/$10.
  Preserve the guarded sequence and test the pre-existing DATA case
  independently of startup.
- All 40 bus resets with a 500 ms hold and zero settle reported $06
  at completion. In 38 cases the CLK wait took 82.308–83.323 ms with
  DATA still low. The following wait for both lines took another
  944.835–945.559 ms. In loop-coincident and loop one CLK wait each
  timed out at 500.582 ms with both lines low. The following retry
  succeeded. The failed attempt's eventual release time is unknown.

## Offline RESET model

The shared bus starts with charged capacitors and booted drives.
Connector RESET changes the target voltage of each board's timing node.
For elapsed time t in microseconds, resistance R in ohms and capacitance
C in microfarads, the voltage is

    V(t) = Vfinal + (Vinitial - Vfinal) exp(-t / (R C))

On release, Vfinal is 5 V and R is the pull-up. The model solves for
the next threshold crossing directly. Reversing RESET cancels pending
crossings and starts from the current voltage. Short pulses can therefore
accumulate. A bus snapshot includes that state.

| Reference board | Pull-up | Capacitance | Discharge path | Falling / rising assumptions |
|---|---:|---:|---|---|
| 1541-II 340503 | 4.7 kΩ | 10 µF | 220 Ω to ground | 1.4 / 1.4 V |
| 1571 310420 | 4.7 kΩ | 47 µF | direct sink | 0.8 / 1.6 V |
| 1581 250471 | 2.7 kΩ | 47 µF | direct sink | 0.8 / 1.6 V |

The 1541 profile assumes the 1541-II drawing. Discharge uses the
parallel resistance and divider voltage. For a direct sink the model
subtracts the sink current times the pull-up resistance from 5 V and
clamps the result of the exponential at ground. The assumed 40 mA
comes from the [7406 rating](https://www.ti.com/lit/ds/symlink/sn7406.pdf).
It approximates the discharge and does not describe the transistor's
current curve. Neither the thresholds nor the installed components
were measured. See the [LS14 characteristics](https://www.ti.com/lit/ds/symlink/sn74ls14.pdf).

At the falling threshold the native reset clears the direction registers
and the CPU stays halted. The native VIA and CIA models already resolve
the input pins high, making the inverters sink CLK and DATA. On the
rising threshold that CPU resumes at its reset vector. Each ROM controls
when its own outputs release. The shared bus resolves overlapping holds.

With these profiles and the three identified ROMs, the 1571 releases CLK
last and the 1541 releases DATA last. The simulated raw adapter CLK wait
was 85.217 ms and the following wait 944.350 ms. The respective medians
of the 38 successful recordings were 82.704 ms and 945.153 ms.
This comparison checks the sequence and quantifies the timing error.
The measurements do not identify the physical owners. The nominal model
does not reproduce the two exceptional timeouts. An explicit slow circuit
tests that timeout path without assigning a cause or failure probability.
