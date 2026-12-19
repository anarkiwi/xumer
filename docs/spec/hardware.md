# Hardware

## MCU

ATmega32U2: 32 KiB flash, 1 KiB SRAM, 176 bytes of USB endpoint DPRAM,
16 MHz crystal. The factory low fuse (0x5E) programs CKDIV8, so the clock
starts divided by 8. The firmware sets the clock prescaler to 1 before
anything else, including USB start (the PLL needs the 16 MHz input set up
by the build for an external crystal).

## Pins

The ZoomFloppy connects each IEC line to two MCU pins. Each output drives
an open-collector inverter, and a pull-down on the inverter input holds the
line released while the pin is an input or low. Each input reads the bus
line through a 4.7 kΩ series resistor.

| Line | Output (high = assert) | Input (low = asserted) |
|---|---|---|
| CLK | PD0 | PD1 |
| DATA | PD3 | PD2 |
| SRQ | PD4 | PD5 |
| RESET | PD6 | PD7 (also HWB) |
| ATN | PC7 | PC6 |

| Pin | Use in xumer |
|---|---|
| PC2 | LED, through an inverter. Lit while a bulk command runs (polarity to be confirmed at stage 1) |
| PB0-PB7, PC4, PC5 | not used: other cable and bus functions of the board. Kept as inputs without pull-ups |
| PC0, PC1 | crystal and RESET, not GPIO |

Facts the firmware relies on:

- At reset every pin is an input, so all IEC lines are released until the
  firmware runs, and again in the DFU bootloader. The bootloader does not
  drive these pins.
- An output pin set high asserts the line even when another device has
  released it. Reading the matching input is how the adapter sees the bus.
- Input pin pairs that matter together (CLK, DATA, SRQ, RESET) are all on
  port D, so one read samples them together. ATN is on port C, a second
  read one clock later.

## No pull-ups on the board

Observed on the user's ZoomFloppy, running its current firmware with no
drive attached: ATN, CLK and DATA all read asserted (input pin low),
whether or not the adapter drives them. The board has no pull-up resistors
on the bus lines. A released line reads released only when a powered drive
is connected, because the pull-ups are the drive's.

Consequences:

- With no powered drive, the adapter cannot tell a released line from an
  asserted one. Loopback, release times, stuck-line checks and every IEC
  op need a powered drive on the bus.
- ATN, CLK and DATA all reading asserted while the adapter asserts none of
  them means "bus unpowered: no pull-ups". A powered drive never holds
  ATN, and a second controller asserting ATN is not a supported setup, so
  the pattern is reported as unpowered.
- SRQ and RESET were not part of the observation. Stage 1 records them
  ([verification](verification.md#stage-1-identify-selftest-lines-full-image)).

## USB identity

A ZoomFloppy running xumer enumerates as 1209:0001, pid.codes' testing ID.
The ID is not allocated to xumer and must be changed before any
distribution ([usb](usb.md#the-id-is-not-allocated)). The upstream
firmware's 16d0:0504 and the bootloader's 03eb:2ff0 are both different, so
the three states of the board are told apart by ID, and xumer itself by ID,
product string and identify together
([usb](usb.md#identifying-the-device)).

## Fuses

Factory values (datasheet Tables 25-3 to 25-5):

| Fuse byte | Value | Meaning here |
|---|---|---|
| extended | 0xF4 | HWBE programmed: PD7/HWB is sampled at the reset rising edge (§23.6.3) |
| high | 0xD9 | BOOTRST unprogrammed: reset starts the application at 0x0000. BOOTSZ = 00: largest boot section, 4 KiB |
| low | 0x5E | CKDIV8 programmed; external crystal |

xumer never changes fuses. They cannot be changed from the application or
over DFU.

## Bootloader

- The factory USB DFU bootloader occupies the 4 KiB boot section,
  0x7000-0x7FFF (word 0x3800). The application area is 0x0000-0x6FFF:
  `board.app_max_bytes` = 28 672. The build fails if an image does not
  fit.
- BOOTRST is not active in the factory configuration (Atmel DFU
  bootloader document, §3), so reset always runs the application. The
  bootloader is entered by a software jump ([usb](usb.md#bootloader-entry))
  or by the HWB condition.
- HWB condition: with HWBE programmed, PD7/HWB low at the rising edge of
  reset starts the bootloader (§23.6.3).
- The bootloader enumerates as 03eb:2ff0. Erase, program, read back and
  "start application" are its DFU class requests (Atmel DFU document §4).
- Proven on the user's adapter: software entry to 03eb:2ff0 and return to
  the application with "start application".

### DFU details proven on hardware

The Atmel DFU document (doc 7618) leaves some details open. xumer's flash
uses the following, and each is proven by stage 0 on the user's adapter:
a full erase, write, read-back compare and start of the minimal image
(step 0.3), three enter and start round trips (0.4), and the restore
rehearsal (0.5) ([results](verification.md#stage-0-results)).

- Addresses in DFU commands are sent high byte first.
- Each DNLOAD of program data carries one 256-byte block (two 128-byte
  flash pages), followed by the 16-byte suffix, all zeros. The document
  gives no transfer size; 256 bytes is what was proven.
- Start is the "start application" command with a jump to address 0,
  followed by a zero-length DNLOAD. The device leaves the bus while that
  last request completes, so the host ignores an error on it.
- Start is accepted without an erase first. The document's §5 says that
  only a chip erase is allowed after connecting; the bootloader on this
  board nevertheless starts the application without one, and
  `xumer flash --start-only` relies on that.

### Derived, untested (documentation only)

On the ZoomFloppy, PD7/HWB is the IEC RESET input. IEC RESET held low at
power-up should therefore start the DFU bootloader. This is derived from
the facts above, has not been tried, and is not a step in any checklist.
It sits uneasily with the missing pull-ups: if RESET read low with no
drive, the adapter would start the bootloader at every power-up without a
drive, which was not seen ([notes](notes.md#facts-checked-and-open)).

## Restore to the previous firmware

The previous firmware hex (v14) and its tools stay on the hardware host
until xumer passes its hardware checks ([verification](verification.md)).
To restore, from a running xumer image:

```sh
xumer flash --enter-only          # to 03eb:2ff0
dfu-programmer atmega32u2 erase
dfu-programmer atmega32u2 flash <v14.hex>
dfu-programmer atmega32u2 start
```

If xumer does not enumerate at all, the guarded boot brings up 03eb:2ff0
within `enumeration_guard_ms` (20 s) after power-up, and the last three
commands apply. dfu-programmer is deliberately independent of xumer's own
DFU code, so a fault in xumer cannot block a restore.

A command that makes the device leave the bus cannot report its own
success: the device is gone before the command's last request completes.
dfu-programmer 0.6.1's `start` and the v14 tool's bootloader entry
(`xum1541cfg bootloader`) both exit 1 when they work. For every such
command (`start`, and the `--v14-enter` command of stage 0) the exit status
is recorded but is not a result: it passes when the expected device
enumerates in time (the application within `app_wait_ms`, the bootloader
within `dfu_wait_ms`). Commands that leave the device on the bus (`erase`,
`flash`, `--v14-check`) keep their exit status as their result.
