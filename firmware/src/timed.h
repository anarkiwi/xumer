/* Constants shared by the timed sections (timed.S) and the C code. */
#ifndef XU_TIMED_H
#define XU_TIMED_H

#include "xumer_spec.h"

/* release_time's bound is one 16-bit span of clocks (docs/spec/iec.md). */
#define XU_RELEASE_MAX_CLOCKS 65536
#define XU_RELEASE_POLLS                                                       \
  ((XU_RELEASE_MAX_CLOCKS + XU_BUDGETS_POLL_CLOCKS - 1) /                      \
   XU_BUDGETS_POLL_CLOCKS)

/* The IEC wait loop's state (timed.S), byte offsets. */
#define XU_IECWAIT_MASK 0
#define XU_IECWAIT_VALUE 1
#define XU_IECWAIT_ACT 2
#define XU_IECWAIT_ROOM 3
#define XU_IECWAIT_LIMIT 4
#define XU_IECWAIT_START 6
#define XU_IECWAIT_SAMPLE 8
#define XU_IECWAIT_MET 9
#define XU_IECWAIT_STAMP 10
#define XU_IECWAIT_EDGES 12
#define XU_IECWAIT_EDGE_BYTES 3
/* A sample is port D's input bits with the ATN input added at its port C bit
 * position, which is a port D output bit. */
#define XU_IECWAIT_INPUTS                                                      \
  ((1 << XU_PINS_CLK_IN_BIT) | (1 << XU_PINS_DATA_IN_BIT) |                    \
   (1 << XU_PINS_SRQ_IN_BIT) | (1 << XU_PINS_RESET_IN_BIT))
#define XU_IECWAIT_ATN (1 << XU_PINS_ATN_IN_BIT)
/* A port D output bit: never set in a sample. */
#define XU_IECWAIT_NONE (1 << XU_PINS_CLK_OUT_BIT)
/* A wait stays under half a wrap of fine time, so the wrap it may span is
 * placed by its start stamp alone. */
#define XU_IECWAIT_LIMIT_MAX 0x7000
/* Clocks from a sample to its stamp read, and from a sample to the act write;
 * tools/cyclecheck.py checks both in the linked ELF. */
#define XU_IECWAIT_STAMP_OFFSET 8
#define XU_IECWAIT_ACT_CLOCKS 17

/* The byte send (timed.S): the wait loop's state, then the byte and port D
 * with CLK asserted and DATA released. */
#define XU_IECSEND_BYTE 30
#define XU_IECSEND_CLK 31
/* Clocks of the byte's fixed schedule: the sample that saw DATA released to
 * the first CLK assertion; each CLK assertion to the bit's DATA write, DATA
 * released (the bit set-up); that write to the CLK release (the data
 * set-up), the two together the hold; each release to the next assertion,
 * which releases DATA too.
 * tools/cyclecheck.py checks them in the linked ELF. */
#define XU_IECSEND_ACT_CLOCKS 17
#define XU_IECSEND_PER_US (XU_BOARD_CPU_HZ / 1000000)
#define XU_IECSEND_FREE_CLOCKS (XU_IEC_TALKER_BIT_SETUP_US * XU_IECSEND_PER_US)
#define XU_IECSEND_DATA_CLOCKS (XU_IEC_TALKER_DATA_SETUP_US * XU_IECSEND_PER_US)
#define XU_IECSEND_HOLD_CLOCKS (XU_IECSEND_FREE_CLOCKS + XU_IECSEND_DATA_CLOCKS)
#define XU_IECSEND_VALID_CLOCKS                                                \
  (XU_IEC_TALKER_DATA_VALID_US * XU_IECSEND_PER_US)
#define XU_IECSEND_PERIOD_CLOCKS                                               \
  (XU_IECSEND_HOLD_CLOCKS + XU_IECSEND_VALID_CLOCKS)
/* The wait before the byte stays short enough that wait and byte together
 * stay under half a wrap of fine time. */
#define XU_IECSEND_LIMIT_MAX 0x3000

/* The byte receive (timed.S): DATA released, then the CLK edges of the
 * talker's byte, each within a wait limit and the byte within its clocks
 * left, and the frame ack at the eighth bit's CLK assertion. Byte offsets of
 * its state. */
#define XU_IECRECV_RELEASE 0
#define XU_IECRECV_ACK 1
#define XU_IECRECV_FIRST_LIMIT 2
#define XU_IECRECV_LIMIT 4
#define XU_IECRECV_LEFT 6
#define XU_IECRECV_PENDING 9
#define XU_IECRECV_BYTE 10
#define XU_IECRECV_SAMPLE 11
#define XU_IECRECV_START 12
#define XU_IECRECV_FIRST 14
#define XU_IECRECV_DATA 16
#define XU_IECRECV_EXIT 18
#define XU_IECRECV_STAMPS 20
/* The first CLK assertion, then a release and an assertion per bit. */
#define XU_IECRECV_BITS 8
#define XU_IECRECV_EDGE_MAX (2 * XU_IECRECV_BITS)
#define XU_IECRECV_EDGES (XU_IECRECV_EDGE_MAX + 1)
/* Clocks from the release write to the start stamp's read, from a sample to
 * its stamp read and from a sample to the frame ack write; a wait limit
 * keeps each stamp within one wrap of the one before.
 * tools/cyclecheck.py checks them in the linked ELF. */
#define XU_IECRECV_RELEASE_OFFSET 2
#define XU_IECRECV_STAMP_OFFSET 7
#define XU_IECRECV_ACT_CLOCKS 12
#define XU_IECRECV_LIMIT_MAX 0x7FFF

#ifndef __ASSEMBLER__
#include <stdint.h>

#define XU_IECWAIT_EDGE_MAX 6

typedef struct {
  uint8_t mask;
  uint8_t value;
  uint8_t act;
  uint8_t room;
  uint16_t limit;
  uint16_t start;
  uint8_t sample;
  uint8_t met;
  uint16_t stamp;
  uint8_t edges[XU_IECWAIT_EDGE_MAX][XU_IECWAIT_EDGE_BYTES];
} xu_iecwait_t;

uint8_t xu_iec_wait_loop(xu_iecwait_t *w);

typedef struct {
  xu_iecwait_t wait;
  uint8_t byte;
  uint8_t clk;
} xu_iecsend_t;

/* The IEC wait loop until DATA is released, then the byte's eight bits on the
 * fixed schedule from that sample; returns 1 when it was sent. */
uint8_t xu_iec_send_byte(xu_iecsend_t *s);

typedef struct {
  uint8_t release;
  uint8_t ack;
  uint16_t first_limit;
  uint16_t limit;
  uint8_t left[3];
  uint8_t pending;
  uint8_t byte;
  uint8_t sample;
  uint16_t start;
  uint16_t first;
  uint16_t data;
  uint16_t exit;
  uint16_t *stamps;
} xu_iecrecv_t;

/* Port D to release at entry, then the byte's CLK edges; returns 1 when all
 * came and the frame ack went out. */
uint8_t xu_iec_recv_byte(xu_iecrecv_t *r);

uint16_t xu_release_atn(void);
uint16_t xu_release_clk(void);
uint16_t xu_release_data(void);
uint16_t xu_release_srq(void);
uint16_t xu_release_reset(void);
void xu_sniff_loop(void *state);

/* The sniff loop's index to [lines] table, at a 256-byte boundary. */
extern uint8_t xu_sniff_table[256];
#endif

#endif
