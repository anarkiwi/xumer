/* Timed sections of the fast transports (docs/spec/transports.md): the go and
 * SYNC wait with its slice, and the XB bursts. tools/cyclecheck.py checks
 * them against docs/spec/timing.md#loop-tables in the linked ELF. */
#include <avr/io.h>

#include "fast.h"

#define IO(reg) _SFR_IO_ADDR(reg)
#define MEM(reg) _SFR_MEM_ADDR(reg)

#define UEINTX_SEND 0x7E
#define POLL XU_BUDGETS_POLL_CLOCKS
#define BANK XU_USB_BANK_BYTES
#define CLK_IN XU_PINS_CLK_IN_BIT
#define DATA_IN XU_PINS_DATA_IN_BIT
#define CLK_OUT XU_PINS_CLK_OUT_BIT
#define DATA_OUT XU_PINS_DATA_OUT_BIT
#define GO_DATA (1 << DATA_OUT)
#define FOUND 5

#define XB_S(k) XU_DERIVED_XB_F16_SAMPLE_CLOCKS_##k
#define XB_C(k) XU_DERIVED_XB_F16_CHANGE_CLOCKS_##k
#define XB_SEND XU_DERIVED_XB_F16_SEND_PERIOD_CLOCKS
#define XB_RECV XU_DERIVED_XB_F16_RECV_PERIOD_CLOCKS
#define XB_LEAD 30
#define XB_SP(k, j) XU_DRIVE_XB_SEND_PAIRS_##k##_##j
#define XB_RP(k, j) XU_DRIVE_XB_RECV_PAIRS_##k##_##j

  .global xc_fast_slice_polls
  .set xc_fast_slice_polls, XU_FAST_SLICE_POLLS
  .global xc_fast_grace_polls_f16
  .set xc_fast_grace_polls_f16, XU_FAST_GRACE_POLLS_F16
  .set slice_outer, (XU_FAST_SLICE_POLLS - 2) / 257 + 1
  .set slice_inner, XU_FAST_SLICE_POLLS - 1 - (slice_outer - 1) * 257
  .if slice_inner > 256 || slice_outer > 255
  .error "the slice does not fit the counters"
  .endif

/* Exactly n clocks: counted waits of 3 clocks a turn in r27, then 0-2. */
.macro DELAY n
  .if (\n) < 0
  .error "negative delay"
  .elseif (\n) >= 3
  .if (\n) / 3 > 256
  ldi r27, 0
1:
  dec r27
  brne 1b
  DELAY ((\n)-768)
  .else
  ldi r27, ((\n) / 3) & 0xFF
1:
  dec r27
  brne 1b
  DELAY ((\n)%3)
  .endif
  .elseif (\n) == 2
  rjmp .+0
  .elseif (\n) == 1
  nop
  .endif
.endm

/* Go and SYNC (docs/spec/transports.md#go-sync-and-slices): assert go, poll
 * the SYNC pin every poll_clocks, first for released, then for asserted. The
 * slice counts polls in r24 (inner) and r25 (outer); at its end go is
 * released and grace more polls run. On detection, found is written to port
 * D at found_clocks and execution goes on FOUND clocks after detection;
 * otherwise port D is released and execution goes to miss. */
.macro SYNC_WAIT sec, pin, go, found, grace, miss
  ldi r24, slice_inner & 0xFF
  ldi r25, slice_outer
  .global xt_\sec\()_go
xt_\sec\()_go:
  out IO(PORTD), \go
  .global xt_\sec\()_wait
xt_\sec\()_wait:
  sbis IO(PIND), \pin
  rjmp .Lcount\@
  nop
.Lnext\@:
  dec r24
  brne xt_\sec\()_detect
  dec r25
  .global xt_\sec\()_detect1
xt_\sec\()_detect1:
  sbic IO(PIND), \pin
  rjmp .Lround\@
  .global xt_\sec\()_found1
xt_\sec\()_found1:
  out IO(PORTD), \found
  rjmp .Lfound\@
.Lround\@:
  brne .Lturn\@
  ldi r24, \grace
  .global xt_\sec\()_retract
xt_\sec\()_retract:
  out IO(PORTD), r1
  .global xt_\sec\()_detect2
xt_\sec\()_detect2:
  sbic IO(PIND), \pin
  rjmp .Lgrace\@
  .global xt_\sec\()_found2
xt_\sec\()_found2:
  out IO(PORTD), \found
  rjmp .Lfound\@
.Lgrace\@:
  dec r24
  brne xt_\sec\()_detect2
  rjmp .Lmiss\@
.Lturn\@:
  nop
  .global xt_\sec\()_detect
xt_\sec\()_detect:
  sbic IO(PIND), \pin
  rjmp .Lnext\@
  .global xt_\sec\()_found
xt_\sec\()_found:
  out IO(PORTD), \found
  rjmp .Lfound\@
.Lcount\@:
  dec r24
  brne xt_\sec\()_wait
  dec r25
  brne xt_\sec\()_wait
.Lmiss\@:
  out IO(PORTD), r1
  rjmp \miss
.Lfound\@:
.endm

  .section .text.timed, "ax", @progbits

/* uint8_t xu_xb_read_loop(uint8_t n): one XB read burst of n bytes into the
 * IN banks, both free. Returns 1 when it ran, 0 when no SYNC came. Registers:
 * r1 zero, r18 sample, r20 byte, r21 go, r22 bytes left, r23 bank room,
 * r24:r25 slice, r26 UEINTX_SEND, r27 delay. */
  .global xu_xb_read_loop
  .global xt_xb_read_enter
xu_xb_read_loop:
xt_xb_read_enter:
  cli
  mov r22, r24
  ldi r23, BANK
  ldi r26, UEINTX_SEND
  ldi r21, GO_DATA
  SYNC_WAIT xb_read, CLK_IN, r21, r1, XU_FAST_GRACE_POLLS_F16, .Lxbr_miss
  DELAY (XB_S(0)-XB_LEAD-FOUND)
  .global xt_xb_read_loop
xt_xb_read_loop:
  DELAY XB_LEAD
.macro XB_SAMPLE k, data, clk
  .global xt_xb_read_sample\k
xt_xb_read_sample\k:
  in r18, IO(PIND)
  bst r18, DATA_IN
  bld r20, \data
  bst r18, CLK_IN
  bld r20, \clk
.endm
  XB_SAMPLE 0, XB_SP(0, 0), XB_SP(0, 1)
  DELAY (XB_S(1)-XB_S(0)-5)
  XB_SAMPLE 1, XB_SP(1, 0), XB_SP(1, 1)
  DELAY (XB_S(2)-XB_S(1)-5)
  XB_SAMPLE 2, XB_SP(2, 0), XB_SP(2, 1)
  DELAY (XB_S(3)-XB_S(2)-5)
  XB_SAMPLE 3, XB_SP(3, 0), XB_SP(3, 1)
  com r20
  sts MEM(UEDATX), r20
  dec r23
  brne 1f
  .global xt_xb_read_bank
xt_xb_read_bank:
  sts MEM(UEINTX), r26
  ldi r23, BANK
  rjmp 2f
1:
  rjmp .+0
  nop
  nop
2:
  dec r22
  breq .Lxbr_done
  DELAY (XB_SEND-XB_LEAD-(XB_S(3)-XB_S(0))-19)
  rjmp xt_xb_read_loop
.Lxbr_done:
  ldi r24, 1
  rjmp .Lxbr_leave
.Lxbr_miss:
  clr r24
.Lxbr_leave:
  .global xt_xb_read_exit
xt_xb_read_exit:
  ret

/* uint8_t xu_xb_write_loop(const uint8_t *buf, uint8_t n): one XB write burst
 * of n bytes from buf. Returns 1 when it ran, 0 when no SYNC came.
 * Registers: r1 zero, r19 pair, r20 byte, r21 go, r22 bytes left, r24:r25
 * slice, r27 delay, Z buf. */
.macro XB_PAIR data, clk
  clr r19
  bst r20, \data
  bld r19, DATA_OUT
  bst r20, \clk
  bld r19, CLK_OUT
.endm

  .global xu_xb_write_loop
  .global xt_xb_write_enter
xu_xb_write_loop:
xt_xb_write_enter:
  cli
  movw r30, r24
  ld r20, Z+
  XB_PAIR XB_RP(0, 0), XB_RP(0, 1)
  ldi r21, GO_DATA
  SYNC_WAIT xb_write, CLK_IN, r21, r19, XU_FAST_GRACE_POLLS_F16, .Lxbw_miss
  .global xt_xb_write_loop
xt_xb_write_loop:
  XB_PAIR XB_RP(1, 0), XB_RP(1, 1)
  DELAY (XB_C(1)-FOUND-5)
  .global xt_xb_write_change1
xt_xb_write_change1:
  out IO(PORTD), r19
  XB_PAIR XB_RP(2, 0), XB_RP(2, 1)
  DELAY (XB_C(2)-XB_C(1)-6)
  .global xt_xb_write_change2
xt_xb_write_change2:
  out IO(PORTD), r19
  XB_PAIR XB_RP(3, 0), XB_RP(3, 1)
  DELAY (XB_C(3)-XB_C(2)-6)
  .global xt_xb_write_change3
xt_xb_write_change3:
  out IO(PORTD), r19
  dec r22
  breq .Lxbw_last
  ld r20, Z+
  XB_PAIR XB_RP(0, 0), XB_RP(0, 1)
  DELAY (XB_C(4)-XB_C(3)-10)
  .global xt_xb_write_change4
xt_xb_write_change4:
  out IO(PORTD), r19
  DELAY (XB_RECV+FOUND-XB_C(4)-3)
  rjmp xt_xb_write_loop
.Lxbw_last:
  DELAY (XB_C(5)-XB_C(3)-4)
  .global xt_xb_write_release
xt_xb_write_release:
  out IO(PORTD), r1
  ldi r24, 1
  rjmp .Lxbw_leave
.Lxbw_miss:
  clr r24
.Lxbw_leave:
  .global xt_xb_write_exit
xt_xb_write_exit:
  ret
