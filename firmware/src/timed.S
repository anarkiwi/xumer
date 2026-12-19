/* Timed sections (docs/spec/timing.md#cycle-checker): the sniff loop
 * (docs/spec/trace.md#sniff) and release_time's poll
 * (docs/spec/iec.md#raw-line-access). tools/cyclecheck.py checks both in the
 * linked ELF. */
#include <avr/io.h>

#include "timed.h"

#define IO(reg) _SFR_IO_ADDR(reg)
#define MEM(reg) _SFR_MEM_ADDR(reg)

/* UEINTX with FIFOCON and TXINI written 0 and every other flag 1: hands the
 * current IN bank to USB and leaves the other flags as they are. */
#define UEINTX_SEND 0x7E
#define SNIFF_PREV_NONE 0x01
#define SNIFF_STAMP_OFFSET 7
#define SNIFF_SYNC_CLOCKS 8
#define SNIFF_SYNC_TARGET ((1 - SNIFF_SYNC_CLOCKS) & 3)
#define SNIFF_BANK_STEP 0x20
#define TIME_KIND_BYTE (XU_TRACE_KIND_TIME << 6)

  .global xc_sniff_stamp_offset
  .set xc_sniff_stamp_offset, SNIFF_STAMP_OFFSET
  .global xc_sniff_sync_clocks
  .set xc_sniff_sync_clocks, SNIFF_SYNC_CLOCKS
  .global xc_sniff_sync_target
  .set xc_sniff_sync_target, SNIFF_SYNC_TARGET
  .global xc_release_polls
  .set xc_release_polls, XU_RELEASE_POLLS

  .section .text.timed, "ax", @progbits

/* void xu_sniff_loop(xu_sniff_t *s): r24:r25 = s. Registers in the loop:
 *   r1 zero, r2 UEINTX_SEND, r3 one, r4 TIME byte 3, r5-r7 TIME count,
 *   r8-r10 duration, r12:r13 s, r16 end code, r17 scratch, r18 sample,
 *   r22 bank position, r23 lines, r24:r25 stamp, r26-r28 budget,
 *   r30 previous sample, r31 table page. */
  .global xu_sniff_loop
  .global xt_sniff_enter
xu_sniff_loop:
xt_sniff_enter:
  cli
  push r2
  push r3
  push r4
  push r5
  push r6
  push r7
  push r8
  push r9
  push r10
  push r12
  push r13
  push r16
  push r17
  push r28
  push r29
  movw r12, r24
  movw r30, r24
  ldd r26, Z+0
  ldd r27, Z+1
  ldd r28, Z+2
  ldd r8, Z+3
  ldd r9, Z+4
  ldd r10, Z+5
  ldd r22, Z+6
  ldi r16, UEINTX_SEND
  mov r2, r16
  ldi r16, 1
  mov r3, r16
  ldi r16, TIME_KIND_BYTE
  mov r4, r16
  clr r5
  clr r6
  clr r7
  ldi r31, hi8(xu_sniff_table)
  ldi r30, SNIFF_PREV_NONE
  .global xt_sniff_sync
xt_sniff_sync:
  lds r24, MEM(TCNT1L)
  ldi r25, SNIFF_SYNC_TARGET
  sub r25, r24
  andi r25, 3
  sbrc r25, 1
  lpm
  sbrc r25, 0
  rjmp .+0
  .global xt_sniff_loop
xt_sniff_loop:
  sbic IO(TIFR1), TOV1
  rjmp sniff_overflow
  .global xt_sniff_sample
xt_sniff_sample:
  in r18, IO(PIND)
  sbic IO(PINC), XU_PINS_ATN_IN_BIT
  ori r18, (1 << XU_PINS_ATN_IN_BIT)
  cp r18, r30
  brne sniff_change
  nop
  nop
  nop
  rjmp xt_sniff_loop
sniff_change:
  .global xt_sniff_stamp
xt_sniff_stamp:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  sbiw r24, SNIFF_STAMP_OFFSET
  mov r30, r18
  ld r23, Z
  subi r26, 1
  sbci r27, 0
  sbci r28, 0
  breq sniff_done
  subi r22, SNIFF_BANK_STEP
  brcs sniff_edge_bank
  nop
  nop
  nop
  nop
  nop
  rjmp sniff_edge_write
sniff_edge_bank:
  .global xt_sniff_bank
xt_sniff_bank:
  sts MEM(UEINTX), r2
  lds r17, MEM(UEINTX)
  sbrs r17, RWAL
  rjmp sniff_overrun
sniff_edge_write:
  sts MEM(UEDATX), r24
  sts MEM(UEDATX), r25
  sts MEM(UEDATX), r23
  sts MEM(UEDATX), r1
  rjmp xt_sniff_loop
sniff_overflow:
  sbi IO(TIFR1), TOV1
  wdr
  add r5, r3
  adc r6, r1
  adc r7, r1
  sub r8, r3
  sbc r9, r1
  sbc r10, r1
  breq sniff_duration
  subi r26, 1
  sbci r27, 0
  sbci r28, 0
  breq sniff_done
  subi r22, SNIFF_BANK_STEP
  brcs sniff_time_bank
  nop
  nop
  nop
  nop
  nop
  rjmp sniff_time_write
sniff_time_bank:
  sts MEM(UEINTX), r2
  lds r17, MEM(UEINTX)
  sbrs r17, RWAL
  rjmp sniff_overrun
sniff_time_write:
  sts MEM(UEDATX), r5
  sts MEM(UEDATX), r6
  sts MEM(UEDATX), r7
  sts MEM(UEDATX), r4
  nop
  nop
  nop
  nop
  rjmp xt_sniff_loop
sniff_done:
  ldi r16, XU_TRACE_END_DONE
  rjmp sniff_leave
sniff_duration:
  ldi r16, XU_TRACE_END_DURATION
  rjmp sniff_leave
sniff_overrun:
  ldi r16, XU_TRACE_END_OVERRUN
sniff_leave:
  movw r30, r12
  std Z+0, r26
  std Z+1, r27
  std Z+2, r28
  std Z+3, r8
  std Z+4, r9
  std Z+5, r10
  std Z+6, r22
  std Z+7, r16
  pop r29
  pop r28
  pop r17
  pop r16
  pop r13
  pop r12
  pop r10
  pop r9
  pop r8
  pop r7
  pop r6
  pop r5
  pop r4
  pop r3
  pop r2
  .global xt_sniff_exit
xt_sniff_exit:
  ret

/* uint16_t xu_release_<line>(void): release the line's output, then poll its
 * input every poll_clocks. Returns the polls up to the one that read it
 * released, 0 when none did. */
.macro RELEASE_LINE name, outreg, outbit, inreg, inbit
  .global xu_release_\name
  .global xt_release_\name\()_enter
xu_release_\name:
xt_release_\name\()_enter:
  cli
  ldi r26, lo8(XU_RELEASE_POLLS + 1)
  ldi r27, hi8(XU_RELEASE_POLLS + 1)
  .global xt_release_\name\()_release
xt_release_\name\()_release:
  cbi IO(\outreg), \outbit
  nop
  nop
  .global xt_release_\name\()_loop
xt_release_\name\()_loop:
  sbiw r26, 1
  breq 1f
  .global xt_release_\name\()_sample
xt_release_\name\()_sample:
  sbis IO(\inreg), \inbit
  rjmp xt_release_\name\()_loop
  ldi r24, lo8(XU_RELEASE_POLLS + 1)
  ldi r25, hi8(XU_RELEASE_POLLS + 1)
  sub r24, r26
  sbc r25, r27
  rjmp 2f
1:
  clr r24
  clr r25
2:
  .global xt_release_\name\()_exit
xt_release_\name\()_exit:
  ret
.endm

  RELEASE_LINE atn, PORTC, XU_PINS_ATN_OUT_BIT, PINC, XU_PINS_ATN_IN_BIT
  RELEASE_LINE clk, PORTD, XU_PINS_CLK_OUT_BIT, PIND, XU_PINS_CLK_IN_BIT
  RELEASE_LINE data, PORTD, XU_PINS_DATA_OUT_BIT, PIND, XU_PINS_DATA_IN_BIT
  RELEASE_LINE srq, PORTD, XU_PINS_SRQ_OUT_BIT, PIND, XU_PINS_SRQ_IN_BIT
  RELEASE_LINE reset, PORTD, XU_PINS_RESET_OUT_BIT, PIND, XU_PINS_RESET_IN_BIT

  .section .sniff_table, "aw", @nobits
  .global xu_sniff_table
xu_sniff_table:
  .skip 256
