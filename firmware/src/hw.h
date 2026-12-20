/* The hardware the command engine drives. The AVR build implements it in
 * hw_avr.c; the unit tests implement it with a simulated bus and endpoints. */
#ifndef XU_HW_H
#define XU_HW_H

#include <stdint.h>

#include "timed.h"
#include "xumer_spec.h"

#define XU_SNIFF_END_NONE 0xFF

/* State of the sniff loop. The counts are 24 bits, low byte first. */
typedef struct {
  uint8_t budget[3];
  uint8_t duration[3];
  uint8_t bank;
  uint8_t end;
} xu_sniff_t;

/* Bus lines read now, [lines] bits, 1 = asserted. */
uint8_t xu_hw_lines(void);

/* Drive the adapter's outputs, [lines] bits, 1 = asserted. */
void xu_hw_outputs(uint8_t outputs);

/* Read one OUT packet into buf and free its bank; -1 when none is waiting. */
int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]);

/* Up to max bytes of the current OUT bank into buf, freeing the bank once it
 * is empty; -1 when no packet is waiting. */
int16_t xu_hw_out_take(uint8_t *buf, uint8_t max);

/* Whether the current IN bank can take data. */
uint8_t xu_hw_in_free(void);

/* Whether every IN bank is free. */
uint8_t xu_hw_in_idle(void);

void xu_hw_in_put(const uint8_t *buf, uint8_t len);

/* Hand the current IN bank to USB; an empty bank goes as a zero-length
 * packet. */
void xu_hw_in_commit(void);

void xu_hw_led(uint8_t on);

/* release_time's timed part: release the line's output, then poll its input
 * every poll_clocks. Returns the polls up to and including the one that read
 * it released, or 0 when none did within the bound. */
uint16_t xu_hw_release(uint8_t line);

/* The sniff loop, from the IN bank position in s->bank (see timed.S). */
void xu_hw_sniff(xu_sniff_t *s);

/* One XB burst (docs/spec/transports.md#xb): go, SYNC within one slice, then
 * the burst. Returns 1 when it ran, 0 when no SYNC came (go retracted). A
 * read puts its bytes in the IN banks, both free, handing off each full one. */
uint8_t xu_hw_xb_read(uint8_t n);
uint8_t xu_hw_xb_write(const uint8_t *buf, uint8_t n);

/* One SRQ burst (docs/spec/transports.md#srq) on the 2 MHz schedule when
 * clk2. A read returns the bytes read: 0 when no SYNC came (go retracted),
 * fewer than n when a next byte did not come (sync_lost). A write returns 1
 * when it ran, 0 when no SYNC came. */
uint8_t xu_hw_srq_read(uint8_t n, uint8_t clk2);
uint8_t xu_hw_srq_write(const uint8_t *buf, uint8_t n, uint8_t clk2);

/* The capture stream loop (docs/spec/transports.md#srq-capture-stream) from
 * both IN banks free: returns its [stream.end] code with its state in s, or
 * XU_FAST_MISS when no SYNC came (go retracted). */
struct xu_stream;
uint8_t xu_hw_srq_stream(struct xu_stream *s);

#define XU_WAIT_EDGES 6
#define XU_WAIT_NO_ACT 0xFF
#define XU_WAIT_LIMIT_MAX XU_IECWAIT_LIMIT_MAX

/* One change of the bus lines seen by a wait: fine time and lines after. */
typedef struct {
  uint32_t t;
  uint8_t lines;
} xu_edge_t;

/* A wait on the lines (docs/spec/iec.md#adapter-obligations): poll until
 * (lines & mask) == value, at most limit clocks. mask 0 never matches, so the
 * wait is a delay. When it matches, the outputs become act at once unless act
 * is XU_WAIT_NO_ACT; act may change only port D lines, never ATN. */
typedef struct {
  uint8_t mask;
  uint8_t value;
  uint8_t act;
  uint16_t limit;
  uint8_t met;
  uint8_t lines;
  uint8_t count;
  uint8_t lost;
  uint32_t t;
  xu_edge_t edge[XU_WAIT_EDGES];
} xu_wait_t;

/* Fine time: Timer 1 at the CPU clock, from 0 at xu_hw_fine_begin. The coarse
 * clock continues from the returned tick at fine time zero. */
uint32_t xu_hw_fine_begin(uint32_t now);
void xu_hw_fine_end(void);
uint32_t xu_hw_fine_now(void);
/* Elapsed coarse ticks since fine_begin, including full fine-time wraps. */
uint32_t xu_hw_fine_ticks(void);

/* Run a wait. Fills met, lines (at the match, or the last sample), t (fine
 * time of the match or of the end), the edges seen and how many were lost. */
void xu_hw_wait(xu_wait_t *w);

/* A byte sent as talker (docs/spec/iec.md#jiffydos-detection): a wait as
 * xu_hw_wait for DATA released, at most w->limit clocks, then at the match
 * the eight bits on the fixed schedule of timed.h, the first CLK assertion
 * XU_IECSEND_ACT_CLOCKS after w->t. outputs' lines other than CLK and DATA
 * stay as they are; CLK is left asserted and DATA released. */
void xu_hw_send_byte(xu_wait_t *w, uint8_t byte, uint8_t outputs);

/* A byte received as listener (docs/spec/iec.md#byte-sequences), steps 2
 * to 6 in one timed section: the outputs become release, then CLK asserted
 * within first_limit clocks, then each bit's CLK release (DATA read) and
 * assertion within limit clocks of the edge before and left clocks of the
 * first assertion; at the eighth assertion the outputs become ack. count is
 * the edges seen, the first assertion included: XU_RECV_EDGES when the byte
 * came. t_release, t and gap place the write and the edges in fine time;
 * data bit i is DATA at edge i (1 asserted), lines the last sample. */
#define XU_RECV_EDGES 17

typedef struct {
  uint8_t release;
  uint8_t ack;
  uint16_t first_limit;
  uint16_t limit;
  uint32_t left;
  uint8_t count;
  uint8_t byte;
  uint8_t lines;
  uint32_t data;
  uint32_t t_release;
  uint32_t t;
  uint16_t gap[XU_RECV_EDGES - 1];
} xu_recv_t;

void xu_hw_recv_byte(xu_recv_t *r);

#endif
