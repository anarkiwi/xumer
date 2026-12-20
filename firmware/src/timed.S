/* Timed sections (docs/spec/timing.md#cycle-checker): the sniff loop
 * (docs/spec/trace.md#sniff), release_time's poll
 * (docs/spec/iec.md#raw-line-access), the wait loop of the IEC ops
 * (docs/spec/iec.md#adapter-obligations), the byte send
 * (docs/spec/iec.md#jiffydos-detection) and the byte receive
 * (docs/spec/iec.md#byte-sequences). tools/cyclecheck.py checks them in
 * the linked ELF. */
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
  .global xc_iecwait_stamp_offset
  .set xc_iecwait_stamp_offset, XU_IECWAIT_STAMP_OFFSET
  .global xc_iecwait_act_clocks
  .set xc_iecwait_act_clocks, XU_IECWAIT_ACT_CLOCKS
  .global xc_iecwait_limit_max
  .set xc_iecwait_limit_max, XU_IECWAIT_LIMIT_MAX
  .global xc_iecsend_stamp_offset
  .set xc_iecsend_stamp_offset, XU_IECWAIT_STAMP_OFFSET
  .global xc_iecsend_act_clocks
  .set xc_iecsend_act_clocks, XU_IECSEND_ACT_CLOCKS
  .global xc_iecsend_hold_clocks
  .set xc_iecsend_hold_clocks, XU_IECSEND_HOLD_CLOCKS
  .global xc_iecsend_data_clocks
  .set xc_iecsend_data_clocks, XU_IECSEND_DATA_CLOCKS
  .global xc_iecsend_limit_max
  .set xc_iecsend_limit_max, XU_IECSEND_LIMIT_MAX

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

/* uint8_t xu_iec_wait_loop(xu_iecwait_t *w): r24:r25 = w. Samples the lines
 * until (sample & mask) == value, writing act to port D at once when it
 * does, or until limit clocks have passed since the start stamp. Each change
 * goes into the edge buffer while there is room. Returns 1 when matched.
 * Registers: r16 room, r17 previous sample, r18 sample, r19 act, r20 mask,
 * r21 value, r22:r23 limit, r24:r25 timer, r26:r27 edge buffer, r28:r29
 * start stamp, r30:r31 w. */
  .global xu_iec_wait_loop
  .global xt_iecwait_enter
xu_iec_wait_loop:
xt_iecwait_enter:
  cli
  push r16
  push r17
  push r28
  push r29
  movw r30, r24
  ldd r20, Z+XU_IECWAIT_MASK
  ldd r21, Z+XU_IECWAIT_VALUE
  ldd r19, Z+XU_IECWAIT_ACT
  ldd r16, Z+XU_IECWAIT_ROOM
  ldd r22, Z+XU_IECWAIT_LIMIT
  ldd r23, Z+XU_IECWAIT_LIMIT+1
  movw r26, r30
  adiw r26, XU_IECWAIT_EDGES
  ldi r17, XU_IECWAIT_NONE
  .global xt_iecwait_start
xt_iecwait_start:
  lds r28, MEM(TCNT1L)
  lds r29, MEM(TCNT1H)
  std Z+XU_IECWAIT_START, r28
  std Z+XU_IECWAIT_START+1, r29
  .global xt_iecwait_loop
  .global xt_iecwait_sample
xt_iecwait_loop:
xt_iecwait_sample:
  in r18, IO(PIND)
  andi r18, XU_IECWAIT_INPUTS
  sbic IO(PINC), XU_PINS_ATN_IN_BIT
  ori r18, XU_IECWAIT_ATN
  cp r18, r17
  brne .Liecwait_change
.Liecwait_time:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  sub r24, r28
  sbc r25, r29
  cp r24, r22
  cpc r25, r23
  brlo xt_iecwait_loop
  clr r24
  rjmp .Liecwait_leave
.Liecwait_change:
  .global xt_iecwait_stamp
xt_iecwait_stamp:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  mov r17, r18
  mov r0, r18
  and r0, r20
  cp r0, r21
  breq xt_iecwait_act
  tst r16
  breq .Liecwait_time
  st X+, r24
  st X+, r25
  st X+, r18
  dec r16
  rjmp .Liecwait_time
  .global xt_iecwait_act
xt_iecwait_act:
  out IO(PORTD), r19
  std Z+XU_IECWAIT_STAMP, r24
  std Z+XU_IECWAIT_STAMP+1, r25
  tst r16
  breq .Liecwait_met
  st X+, r24
  st X+, r25
  st X+, r18
  dec r16
.Liecwait_met:
  ldi r24, 1
.Liecwait_leave:
  std Z+XU_IECWAIT_SAMPLE, r17
  std Z+XU_IECWAIT_MET, r24
  std Z+XU_IECWAIT_ROOM, r16
  pop r29
  pop r28
  pop r17
  pop r16
  clr r25
  .global xt_iecwait_exit
xt_iecwait_exit:
  ret

/* Exactly n clocks (n >= 0) of counted waits and nops, using r18. */
.macro DELAY n
  .if (\n) >= 768
  ldi r18, 0
1:
  dec r18
  brne 1b
  DELAY (\n) - 768
  .elseif (\n) >= 3
  ldi r18, (\n) / 3
1:
  dec r18
  brne 1b
  DELAY (\n) % 3
  .elseif (\n) >= 1
  nop
  DELAY (\n) - 1
  .endif
.endm

#define SEND_DATA (1 << XU_PINS_DATA_OUT_BIT)
#define SEND_CLK (1 << XU_PINS_CLK_OUT_BIT)
/* Clocks from the act write, and from a later CLK assertion, to the end of
 * the code before the delay to the bit's DATA write; and of the jump back
 * from the release to the next assertion. */
#define SEND_FIRST_FIXED 25
#define SEND_BIT_FIXED 9
#define SEND_BACK 3
  .set xs_iecsend_first_delay, XU_IECSEND_FREE_CLOCKS - SEND_FIRST_FIXED
  .set xs_iecsend_free_delay, XU_IECSEND_FREE_CLOCKS - SEND_BIT_FIXED
  .set xs_iecsend_data_delay, XU_IECSEND_DATA_CLOCKS - 1
  .set xs_iecsend_valid_delay, XU_IECSEND_VALID_CLOCKS - SEND_BACK

/* uint8_t xu_iec_send_byte(xu_iecsend_t *s): r24:r25 = s. The wait loop of
 * xu_iec_wait_loop until DATA is released, whose act asserts CLK with DATA
 * released. Each bit, low bit first: DATA written (asserted for a 0) the
 * data set-up before the CLK release, CLK released for data valid, then CLK
 * asserted with DATA released, which starts the next bit or ends the byte.
 * Returns 1 when sent. Registers as the wait loop's, and r2 byte, r3 CLK
 * asserted alone, r25 CLK assertions left after the act. */
  .global xu_iec_send_byte
  .global xt_iecsend_enter
xu_iec_send_byte:
xt_iecsend_enter:
  cli
  push r2
  push r3
  push r16
  push r17
  push r28
  push r29
  movw r30, r24
  ldd r20, Z+XU_IECWAIT_MASK
  ldd r21, Z+XU_IECWAIT_VALUE
  ldd r16, Z+XU_IECWAIT_ROOM
  ldd r22, Z+XU_IECWAIT_LIMIT
  ldd r23, Z+XU_IECWAIT_LIMIT+1
  ldd r2, Z+XU_IECSEND_BYTE
  ldd r3, Z+XU_IECSEND_CLK
  mov r19, r3
  movw r26, r30
  adiw r26, XU_IECWAIT_EDGES
  ldi r17, XU_IECWAIT_NONE
  .global xt_iecsend_start
xt_iecsend_start:
  lds r28, MEM(TCNT1L)
  lds r29, MEM(TCNT1H)
  std Z+XU_IECWAIT_START, r28
  std Z+XU_IECWAIT_START+1, r29
  .global xt_iecsend_loop
  .global xt_iecsend_sample
xt_iecsend_loop:
xt_iecsend_sample:
  in r18, IO(PIND)
  andi r18, XU_IECWAIT_INPUTS
  sbic IO(PINC), XU_PINS_ATN_IN_BIT
  ori r18, XU_IECWAIT_ATN
  cp r18, r17
  brne .Liecsend_change
.Liecsend_time:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  sub r24, r28
  sbc r25, r29
  cp r24, r22
  cpc r25, r23
  brlo xt_iecsend_loop
  clr r24
  rjmp .Liecsend_leave
.Liecsend_change:
  .global xt_iecsend_stamp
xt_iecsend_stamp:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  mov r17, r18
  mov r0, r18
  and r0, r20
  cp r0, r21
  breq xt_iecsend_act
  tst r16
  breq .Liecsend_time
  st X+, r24
  st X+, r25
  st X+, r18
  dec r16
  rjmp .Liecsend_time
  .global xt_iecsend_act
xt_iecsend_act:
  out IO(PORTD), r19
  std Z+XU_IECWAIT_STAMP, r24
  std Z+XU_IECWAIT_STAMP+1, r25
  tst r16
  breq .Liecsend_full
  st X+, r24
  st X+, r25
  st X+, r18
  dec r16
  rjmp .Liecsend_first
.Liecsend_full:
  DELAY 8
.Liecsend_first:
  mov r20, r3
  mov r19, r3
  sbrs r2, 0
  ori r19, SEND_DATA
  mov r23, r19
  cbr r23, SEND_CLK
  ldi r25, 8
  DELAY xs_iecsend_first_delay
  rjmp xt_iecsend_data
  .global xt_iecsend_assert
xt_iecsend_assert:
  out IO(PORTD), r20
  dec r25
  breq .Liecsend_sent
  lsr r2
  mov r19, r20
  sbrs r2, 0
  ori r19, SEND_DATA
  mov r23, r19
  cbr r23, SEND_CLK
  DELAY xs_iecsend_free_delay
  .global xt_iecsend_data
xt_iecsend_data:
  out IO(PORTD), r19
  DELAY xs_iecsend_data_delay
  .global xt_iecsend_release
xt_iecsend_release:
  out IO(PORTD), r23
  DELAY xs_iecsend_valid_delay
  rjmp xt_iecsend_assert
.Liecsend_sent:
  ldi r24, 1
.Liecsend_leave:
  std Z+XU_IECWAIT_SAMPLE, r17
  std Z+XU_IECWAIT_MET, r24
  std Z+XU_IECWAIT_ROOM, r16
  pop r29
  pop r28
  pop r17
  pop r16
  pop r3
  pop r2
  clr r25
  .global xt_iecsend_exit
xt_iecsend_exit:
  ret

#define RECV_CLK (1 << XU_PINS_CLK_IN_BIT)

  .global xc_iecrecv_release_offset
  .set xc_iecrecv_release_offset, XU_IECRECV_RELEASE_OFFSET
  .global xc_iecrecv_stamp_offset
  .set xc_iecrecv_stamp_offset, XU_IECRECV_STAMP_OFFSET
  .global xc_iecrecv_act_clocks
  .set xc_iecrecv_act_clocks, XU_IECRECV_ACT_CLOCKS
  .global xc_iecrecv_limit_max
  .set xc_iecrecv_limit_max, XU_IECRECV_LIMIT_MAX
  .global xc_iecrecv_edges
  .set xc_iecrecv_edges, XU_IECRECV_EDGES

/* uint8_t xu_iec_recv_byte(xu_iecrecv_t *r): r24:r25 = r. Writes release to
 * port D, then waits for each CLK edge in turn: the first assertion within
 * first_limit clocks of the start, every later edge within limit clocks of
 * the edge before and the left clocks counted from the first assertion.
 * Each sample reads CLK and DATA together; a release's sample gives the
 * bit (DATA released is 1, low bit first). The last assertion writes ack at
 * once. Stamps of the edges after the first go to stamps. Returns 1 when
 * every edge came. Registers: r2 byte, r4:r5 DATA at each edge after the
 * first (1 asserted, the latest in bit 15), r6:r7 limit, r10:r12 left, r17
 * sample, r18 scratch, r19 ack, r20 the CLK input bits awaited, r21 edges
 * pending, r22:r23 this wait's limit, r24:r25 timer, r26:r27 stamps,
 * r28:r29 the last edge's stamp (the start's before the first), r30:r31 r. */
  .global xu_iec_recv_byte
  .global xt_iecrecv_enter
xu_iec_recv_byte:
xt_iecrecv_enter:
  cli
  push r2
  push r4
  push r5
  push r6
  push r7
  push r10
  push r11
  push r12
  push r17
  push r28
  push r29
  movw r30, r24
  ldd r19, Z+XU_IECRECV_ACK
  ldd r6, Z+XU_IECRECV_LIMIT
  ldd r7, Z+XU_IECRECV_LIMIT+1
  ldd r10, Z+XU_IECRECV_LEFT
  ldd r11, Z+XU_IECRECV_LEFT+1
  ldd r12, Z+XU_IECRECV_LEFT+2
  ldd r22, Z+XU_IECRECV_FIRST_LIMIT
  ldd r23, Z+XU_IECRECV_FIRST_LIMIT+1
  ldd r26, Z+XU_IECRECV_STAMPS
  ldd r27, Z+XU_IECRECV_STAMPS+1
  clr r2
  clr r4
  clr r5
  clr r20
  ldi r21, XU_IECRECV_EDGES
  ldd r18, Z+XU_IECRECV_RELEASE
  .global xt_iecrecv_release
xt_iecrecv_release:
  out IO(PORTD), r18
  .global xt_iecrecv_start
xt_iecrecv_start:
  lds r28, MEM(TCNT1L)
  lds r29, MEM(TCNT1H)
  std Z+XU_IECRECV_START, r28
  std Z+XU_IECRECV_START+1, r29
  rjmp xt_iecrecv_loop
  .global xt_iecrecv_next
xt_iecrecv_next:
  movw r22, r6
  tst r12
  brne xt_iecrecv_loop
  cp r10, r22
  cpc r11, r23
  brsh xt_iecrecv_loop
  movw r22, r10
  .global xt_iecrecv_loop
  .global xt_iecrecv_sample
xt_iecrecv_loop:
xt_iecrecv_sample:
  in r17, IO(PIND)
  mov r18, r17
  andi r18, RECV_CLK
  cp r18, r20
  breq xt_iecrecv_stamp
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  sub r24, r28
  sbc r25, r29
  cp r24, r22
  cpc r25, r23
  brlo xt_iecrecv_loop
  add r24, r28
  adc r25, r29
  clr r18
  rjmp .Liecrecv_leave
  .global xt_iecrecv_stamp
xt_iecrecv_stamp:
  lds r24, MEM(TCNT1L)
  lds r25, MEM(TCNT1H)
  dec r21
  brne .Liecrecv_kept
  .global xt_iecrecv_ack
xt_iecrecv_ack:
  out IO(PORTD), r19
.Liecrecv_kept:
  cpi r21, XU_IECRECV_EDGES - 1
  brne .Liecrecv_bit
  std Z+XU_IECRECV_FIRST, r24
  std Z+XU_IECRECV_FIRST+1, r25
  rjmp .Liecrecv_turn
.Liecrecv_bit:
  movw r22, r24
  sub r22, r28
  sbc r23, r29
  sub r10, r22
  sbc r11, r23
  sbc r12, r1
  brcc .Liecrecv_room
  clr r10
  clr r11
  clr r12
.Liecrecv_room:
  st X+, r24
  st X+, r25
  sec
  sbrc r17, XU_PINS_DATA_IN_BIT
  clc
  ror r5
  ror r4
  tst r20
  breq .Liecrecv_turn
  clc
  sbrc r17, XU_PINS_DATA_IN_BIT
  sec
  ror r2
.Liecrecv_turn:
  movw r28, r24
  ldi r18, RECV_CLK
  eor r20, r18
  tst r21
  breq .Liecrecv_done
  rjmp xt_iecrecv_next
.Liecrecv_done:
  ldi r18, 1
.Liecrecv_leave:
  std Z+XU_IECRECV_EXIT, r24
  std Z+XU_IECRECV_EXIT+1, r25
  std Z+XU_IECRECV_PENDING, r21
  std Z+XU_IECRECV_BYTE, r2
  std Z+XU_IECRECV_SAMPLE, r17
  std Z+XU_IECRECV_DATA, r4
  std Z+XU_IECRECV_DATA+1, r5
  mov r24, r18
  pop r29
  pop r28
  pop r17
  pop r12
  pop r11
  pop r10
  pop r7
  pop r6
  pop r5
  pop r4
  pop r2
  clr r25
  .global xt_iecrecv_exit
xt_iecrecv_exit:
  ret

  .section .sniff_table, "aw", @nobits
  .global xu_sniff_table
xu_sniff_table:
  .skip 256
