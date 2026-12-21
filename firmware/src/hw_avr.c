/* The engine's hardware on the ZoomFloppy: IEC pins, LED, bulk endpoints,
 * the timer and the timed sections. An image without the raw capability never
 * touches an IEC pin or the LED. */
#include <avr/io.h>
#include <avr/wdt.h>
#include <stddef.h>

#include <LUFA/Drivers/USB/USB.h>

#include "bus.h"
#include "engine.h"
#include "fast.h"
#include "guards.h"
#include "hw.h"
#include "hw_avr.h"
#include "timed.h"
#include "xu_image.h"

#define TIMER1_RUN ((1 << CS11) | (1 << CS10))
#define TIMER1_CPU_CLOCK (1 << CS10)
#define TIMER1_WRAP_CLOCKS 65536UL

_Static_assert(XU_TIMER_DIVIDER == 64, "timer 1 runs at clk/64 (CS11, CS10)");
_Static_assert(XU_FINE_CLOCKS_PER_TICK == XU_TIMER_DIVIDER,
               "a tick is the coarse clock's divider in fine clocks");

#define FINE_HALF 0x8000U

_Static_assert(XU_IECWAIT_EDGE_MAX == XU_WAIT_EDGES, "edge buffers agree");
_Static_assert(offsetof(xu_iecwait_t, room) == XU_IECWAIT_ROOM, "layout");
_Static_assert(offsetof(xu_iecwait_t, limit) == XU_IECWAIT_LIMIT, "layout");
_Static_assert(offsetof(xu_iecwait_t, start) == XU_IECWAIT_START, "layout");
_Static_assert(offsetof(xu_iecwait_t, sample) == XU_IECWAIT_SAMPLE, "layout");
_Static_assert(offsetof(xu_iecwait_t, met) == XU_IECWAIT_MET, "layout");
_Static_assert(offsetof(xu_iecwait_t, stamp) == XU_IECWAIT_STAMP, "layout");
_Static_assert(offsetof(xu_iecwait_t, edges) == XU_IECWAIT_EDGES, "layout");
_Static_assert(offsetof(xu_iecsend_t, byte) == XU_IECSEND_BYTE, "layout");
_Static_assert(offsetof(xu_iecrecv_t, first_limit) == XU_IECRECV_FIRST_LIMIT,
               "layout");
_Static_assert(offsetof(xu_iecrecv_t, limit) == XU_IECRECV_LIMIT, "layout");
_Static_assert(offsetof(xu_iecrecv_t, left) == XU_IECRECV_LEFT, "layout");
_Static_assert(offsetof(xu_iecrecv_t, pending) == XU_IECRECV_PENDING, "layout");
_Static_assert(offsetof(xu_iecrecv_t, byte) == XU_IECRECV_BYTE, "layout");
_Static_assert(offsetof(xu_iecrecv_t, sample) == XU_IECRECV_SAMPLE, "layout");
_Static_assert(offsetof(xu_iecrecv_t, start) == XU_IECRECV_START, "layout");
_Static_assert(offsetof(xu_iecrecv_t, first) == XU_IECRECV_FIRST, "layout");
_Static_assert(offsetof(xu_iecrecv_t, data) == XU_IECRECV_DATA, "layout");
_Static_assert(offsetof(xu_iecrecv_t, exit) == XU_IECRECV_EXIT, "layout");
_Static_assert(offsetof(xu_iecrecv_t, stamps) == XU_IECRECV_STAMPS, "layout");
_Static_assert(XU_IECRECV_EDGES == XU_RECV_EDGES, "edge counts agree");
#define RECV_LEFT_MAX 0xFFFFFFUL
_Static_assert(offsetof(xu_iecsend_t, clk) == XU_IECSEND_CLK, "layout");

static xu_clock_t clock;

/* Fine time: wraps of Timer 1 at the CPU clock, and the coarse time at its
 * start. */
static struct {
  uint8_t on;
  uint32_t wraps;
  uint32_t base;
} fine;
static uint8_t outputs_now;

void xu_hw_bus_init(void) {
#if XU_IMAGE_HAS_LINES
  PORTD = 0;
  DDRD = XU_PORTD_OUTPUTS;
  PORTC = 0;
  DDRC = XU_PORTC_OUTPUTS | XU_PIN(LED);
#endif
}

void xu_hw_bus_release_all(void) {
#if XU_IMAGE_HAS_LINES
  PORTD = 0;
  DDRD = 0;
  PORTC = 0;
  DDRC = 0;
#endif
}

void xu_hw_timer_init(void) {
  TCCR1A = 0;
  TCCR1B = TIMER1_RUN;
  xu_clock_init(&clock, TCNT1);
#if XU_IMAGE_HAS_LINES
  xu_sniff_table_fill(xu_sniff_table);
#endif
}

uint32_t xu_hw_fine_now(void) {
  uint16_t t = TCNT1;
  if (TIFR1 & (1 << TOV1)) {
    TIFR1 = 1 << TOV1;
    fine.wraps++;
    t = TCNT1;
  }
  return (fine.wraps << 16) | t;
}

uint32_t xu_hw_fine_ticks(void) {
  uint16_t t = (uint16_t)xu_hw_fine_now();
  return xu_fine_ticks(fine.wraps, t);
}

uint32_t xu_hw_now(void) {
  if (fine.on) {
    return fine.base + xu_hw_fine_ticks();
  }
  return xu_clock_advance(&clock, TCNT1);
}

uint32_t xu_hw_fine_begin(uint32_t now) {
  (void)now;
  if (fine.on) {
    return fine.base;
  }
  fine.base = xu_hw_now();
  fine.wraps = 0;
  TCCR1B = 0;
  TCNT1 = 0;
  TIFR1 = 1 << TOV1;
  TCCR1B = TIMER1_CPU_CLOCK;
  fine.on = 1;
  return fine.base;
}

void xu_hw_fine_end(void) {
  if (!fine.on) {
    return;
  }
  uint32_t elapsed = xu_hw_fine_ticks();
  TCCR1B = 0;
  TIFR1 = 1 << TOV1;
  TCNT1 = 0;
  TCCR1B = TIMER1_RUN;
  fine.on = 0;
  xu_clock_jump(&clock, elapsed, 0);
}

#if XU_IMAGE_HAS_LINES
static uint8_t sample_bits(uint8_t lines) {
  uint8_t pins = (uint8_t)(xu_portd_inputs_from_lines(lines) |
                           ((lines & XU_LINE(ATN)) ? XU_IECWAIT_ATN : 0));
  return pins;
}
#endif

#if XU_IMAGE_HAS_LINES
static void wait_load(xu_iecwait_t *a, const xu_wait_t *w) {
  uint8_t act = w->act == XU_WAIT_NO_ACT ? outputs_now : w->act;
  a->mask = w->mask ? sample_bits(w->mask) : XU_IECWAIT_NONE;
  a->value =
      w->mask ? (uint8_t)(a->mask & ~sample_bits(w->value)) : XU_IECWAIT_NONE;
  a->act = xu_portd_from_outputs(act);
  a->room = XU_WAIT_EDGES;
  a->limit = w->limit > XU_WAIT_LIMIT_MAX ? XU_WAIT_LIMIT_MAX : w->limit;
  wdt_reset();
}

/* The wait's results in fine time; base is the fine time's wrap before the
 * section ran. */
static void wait_store(xu_wait_t *w, const xu_iecwait_t *a, uint32_t base,
                       uint8_t met) {
  uint32_t after = 0;
  if (TIFR1 & (1 << TOV1)) {
    TIFR1 = 1 << TOV1;
    fine.wraps++;
    if (a->start < FINE_HALF) {
      base += 0x10000UL;
    } else {
      after = 0x10000UL;
    }
  }
  w->lost = a->room > XU_WAIT_EDGES;
  w->count = w->lost ? 0 : (uint8_t)(XU_WAIT_EDGES - a->room);
  for (uint8_t i = 0; i < XU_WAIT_EDGES; i++) {
    if (i == w->count) {
      break;
    }
    uint16_t stamp =
        (uint16_t)(a->edges[i][0] | ((uint16_t)a->edges[i][1] << 8));
    w->edge[i].t =
        base + stamp - XU_IECWAIT_STAMP_OFFSET + (stamp < a->start ? after : 0);
    w->edge[i].lines = xu_lines_from_pins(a->edges[i][2], a->edges[i][2]);
  }
  w->met = met;
  w->lines = xu_lines_from_pins(a->sample, a->sample);
  if (met) {
    w->t = base + a->stamp - XU_IECWAIT_STAMP_OFFSET +
           (a->stamp < a->start ? after : 0);
  } else {
    w->t = xu_hw_fine_now();
  }
}
#endif

void xu_hw_wait(xu_wait_t *w) {
#if XU_IMAGE_HAS_LINES
  xu_iecwait_t a;
  wait_load(&a, w);
  uint32_t base = xu_hw_fine_now() & 0xFFFF0000UL;
  uint8_t met = xu_iec_wait_loop(&a);
  wait_store(w, &a, base, met);
  if (met && w->act != XU_WAIT_NO_ACT) {
    outputs_now = w->act;
  }
#else
  w->met = 0;
  w->count = 0;
  w->lost = 0;
  w->lines = 0;
  w->t = 0;
#endif
}

#if XU_IMAGE_HAS_LINES
/* Fine time on from base to the 16-bit stamp, which is under a wrap later. */
static uint32_t unwrap(uint32_t base, uint16_t stamp) {
  return base + (uint16_t)(stamp - (uint16_t)base);
}

/* Fine time after a section that may have spanned several wraps, from the
 * fine time of its last stamp. */
static void fine_after(uint32_t last) {
  TIFR1 = 1 << TOV1;
  fine.wraps = xu_extend_wraps(fine.wraps, last);
  if (TCNT1 < (uint16_t)last) {
    fine.wraps++;
  }
}
#endif

void xu_hw_recv_byte(xu_recv_t *r) {
#if XU_IMAGE_HAS_LINES
  xu_iecrecv_t a;
  a.release = xu_portd_from_outputs(r->release);
  a.ack = xu_portd_from_outputs(r->ack);
  a.first_limit = r->first_limit > XU_IECRECV_LIMIT_MAX ? XU_IECRECV_LIMIT_MAX
                                                        : r->first_limit;
  a.limit = r->limit > XU_IECRECV_LIMIT_MAX ? XU_IECRECV_LIMIT_MAX : r->limit;
  uint32_t left = r->left > RECV_LEFT_MAX ? RECV_LEFT_MAX : r->left;
  a.left[0] = (uint8_t)left;
  a.left[1] = (uint8_t)(left >> 8);
  a.left[2] = (uint8_t)(left >> 16);
  a.stamps = r->gap;
  wdt_reset();
  uint32_t base = xu_hw_fine_now();
  uint8_t met = xu_iec_recv_byte(&a);
  uint8_t count =
      a.pending > XU_RECV_EDGES ? 0 : (uint8_t)(XU_RECV_EDGES - a.pending);
  uint32_t start = unwrap(base, a.start);
  r->t_release = start - XU_IECRECV_RELEASE_OFFSET;
  uint32_t last = start;
  if (count) {
    last = unwrap(start, a.first);
    r->t = last - XU_IECRECV_STAMP_OFFSET;
    uint16_t prev = a.first;
    for (uint8_t i = 0; i + 1 < count; i++) {
      uint16_t stamp = r->gap[i];
      r->gap[i] = (uint16_t)(stamp - prev);
      last += r->gap[i];
      prev = stamp;
    }
  }
  fine_after(unwrap(last, a.exit));
  r->count = count;
  r->byte = a.byte;
  r->lines = xu_lines_from_pins(a.sample, (uint8_t)~0);
  r->data = count > 1 ? (uint32_t)(a.data >> (XU_RECV_EDGES - count)) << 1 : 0;
  outputs_now = met ? r->ack : r->release;
#else
  r->count = 0;
  r->byte = 0;
  r->lines = 0;
  r->data = 0;
  r->t_release = 0;
  r->t = 0;
#endif
}

void xu_hw_send_byte(xu_wait_t *w, uint8_t byte, uint8_t outputs) {
#if XU_IMAGE_HAS_LINES
  uint8_t clk =
      (uint8_t)((outputs & ~(XU_LINE(CLK) | XU_LINE(DATA))) | XU_LINE(CLK));
  xu_iecsend_t s;
  w->mask = XU_LINE(DATA);
  w->value = 0;
  w->act = XU_WAIT_NO_ACT;
  if (w->limit > XU_IECSEND_LIMIT_MAX) {
    w->limit = XU_IECSEND_LIMIT_MAX;
  }
  wait_load(&s.wait, w);
  s.byte = byte;
  s.clk = xu_portd_from_outputs(clk);
  uint32_t base = xu_hw_fine_now() & 0xFFFF0000UL;
  uint8_t met = xu_iec_send_byte(&s);
  wait_store(w, &s.wait, base, met);
  if (met) {
    outputs_now = clk;
  }
#else
  (void)byte;
  (void)outputs;
  w->met = 0;
  w->count = 0;
  w->lost = 0;
  w->lines = 0;
  w->t = 0;
#endif
}

uint8_t xu_hw_lines(void) {
#if XU_IMAGE_HAS_LINES
  uint8_t pind = PIND;
  return xu_lines_from_pins(pind, PINC);
#else
  return 0;
#endif
}

void xu_hw_outputs(uint8_t outputs) {
  outputs_now = outputs;
#if XU_IMAGE_HAS_LINES
  PORTD = xu_portd_from_outputs(outputs);
  PORTC = (uint8_t)((PORTC & XU_PIN(LED)) | xu_portc_from_outputs(outputs));
#else
  (void)outputs;
#endif
}

void xu_hw_led(uint8_t on) {
#if XU_IMAGE_HAS_LINES
  if (on) {
    PORTC |= XU_PIN(LED);
  } else {
    PORTC &= (uint8_t)~XU_PIN(LED);
  }
#else
  (void)on;
#endif
}

int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]) {
  int16_t n = -1;
  Endpoint_SelectEndpoint(XU_USB_EP_OUT);
  if (Endpoint_IsOUTReceived()) {
    uint16_t count = Endpoint_BytesInEndpoint();
    n = (int16_t)(count > XU_USB_BANK_BYTES ? XU_USB_BANK_BYTES : count);
    for (int16_t i = 0; i < n; i++) {
      buf[i] = Endpoint_Read_8();
    }
    Endpoint_ClearOUT();
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return n;
}

int16_t xu_hw_out_take(uint8_t *buf, uint8_t max) {
  int16_t n = -1;
  Endpoint_SelectEndpoint(XU_USB_EP_OUT);
  if (Endpoint_IsOUTReceived()) {
    uint16_t count = Endpoint_BytesInEndpoint();
    n = (int16_t)(count > max ? max : count);
    for (int16_t i = 0; i < n; i++) {
      buf[i] = Endpoint_Read_8();
    }
    if (count == (uint16_t)n) {
      Endpoint_ClearOUT();
    }
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return n;
}

uint8_t xu_hw_in_idle(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t idle = (UESTA0X & ((1 << NBUSYBK1) | (1 << NBUSYBK0))) == 0;
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return idle;
}

uint8_t xu_hw_in_free(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t free = Endpoint_IsReadWriteAllowed();
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return free;
}

void xu_hw_in_put(const uint8_t *buf, uint8_t len) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  for (uint8_t i = 0; i < len; i++) {
    Endpoint_Write_8(buf[i]);
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

void xu_hw_in_commit(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  Endpoint_ClearIN();
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

#if XU_IMAGE_HAS_LINES
static uint16_t release_line(uint8_t line) {
  switch (line) {
  case XU_LINES_ATN:
    return xu_release_atn();
  case XU_LINES_CLK:
    return xu_release_clk();
  case XU_LINES_DATA:
    return xu_release_data();
  case XU_LINES_SRQ:
    return xu_release_srq();
  default:
    return xu_release_reset();
  }
}

/* Fine time across a release_time poll, which can outlast a wrap: the wrap
 * count follows from the time the polls took. */
static void fine_resync(uint32_t before, uint16_t polls) {
  uint32_t guess = before + (uint32_t)(polls ? polls : XU_RELEASE_POLLS) *
                                XU_BUDGETS_POLL_CLOCKS;
  uint16_t now = TCNT1;
  TIFR1 = 1 << TOV1;
  uint32_t t = (guess & 0xFFFF0000UL) | now;
  if (t + FINE_HALF < guess) {
    t += 0x10000UL;
  } else if (t > guess + FINE_HALF) {
    t -= 0x10000UL;
  }
  fine.wraps = t >> 16;
}
#endif

uint16_t xu_hw_release(uint8_t line) {
#if XU_IMAGE_HAS_LINES
  uint32_t before = fine.on ? xu_hw_fine_now() : 0;
  uint16_t polls = release_line(line);
  outputs_now = (uint8_t)(outputs_now & ~(1U << line));
  if (fine.on) {
    fine_resync(before, polls);
  }
  return polls;
#else
  (void)line;
  return 0;
#endif
}

void xu_hw_sniff(xu_sniff_t *s) {
#if XU_IMAGE_HAS_LINES
  uint32_t wraps = s->duration[0] | ((uint32_t)s->duration[1] << 8) |
                   ((uint32_t)s->duration[2] << 16);
  wdt_reset();
  xu_hw_now();
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  TCCR1B = 0;
  TCNT1 = 0;
  TIFR1 = 1 << TOV1;
  TCCR1B = TIMER1_CPU_CLOCK;
  xu_sniff_loop(s);
  TCCR1B = 0;
  uint8_t pending = (TIFR1 & (1 << TOV1)) != 0;
  uint16_t rest = TCNT1;
  wraps -= s->duration[0] | ((uint32_t)s->duration[1] << 8) |
           ((uint32_t)s->duration[2] << 16);
  wraps += pending;
  TIFR1 = 1 << TOV1;
  TCNT1 = 0;
  TCCR1B = TIMER1_RUN;
  xu_clock_jump(&clock,
                wraps * (TIMER1_WRAP_CLOCKS / XU_TIMER_DIVIDER) +
                    rest / XU_TIMER_DIVIDER,
                0);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  wdt_reset();
#else
  s->end = XU_TRACE_END_DONE;
#endif
}

/* A timed burst with the IN endpoint selected and the watchdog just reset;
 * timer 1 keeps the coarse clock through it. */
uint8_t xu_hw_xb_read(uint8_t n) {
#if XU_IMAGE_HAS_LINES
  wdt_reset();
  xu_hw_now();
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t ran = xu_xb_read_loop(n);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  outputs_now = 0;
  wdt_reset();
  return ran;
#else
  (void)n;
  return 0;
#endif
}

uint8_t xu_hw_xb_write(const uint8_t *buf, uint8_t n) {
#if XU_IMAGE_HAS_LINES
  wdt_reset();
  xu_hw_now();
  uint8_t ran = xu_xb_write_loop(buf, n);
  outputs_now = 0;
  wdt_reset();
  return ran;
#else
  (void)buf;
  (void)n;
  return 0;
#endif
}

uint8_t xu_hw_srq_read(uint8_t n, uint8_t clk2) {
#if XU_IMAGE_HAS_LINES
  wdt_reset();
  xu_hw_now();
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t got = clk2 ? xu_srq_read_f8_loop(n) : xu_srq_read_f16_loop(n);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  outputs_now = 0;
  wdt_reset();
  return got;
#else
  (void)n;
  (void)clk2;
  return 0;
#endif
}

uint8_t xu_hw_srq_stream(struct xu_stream *s) {
#if XU_IMAGE_HAS_LINES
  wdt_reset();
  xu_hw_now();
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t end = xu_srq_stream_loop(s);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  outputs_now = 0;
  wdt_reset();
  return end;
#else
  (void)s;
  return XU_FAST_MISS;
#endif
}

uint8_t xu_hw_srq_write(const uint8_t *buf, uint8_t n, uint8_t clk2) {
#if XU_IMAGE_HAS_LINES
  wdt_reset();
  xu_hw_now();
  uint8_t ran =
      clk2 ? xu_srq_write_f8_loop(buf, n) : xu_srq_write_f16_loop(buf, n);
  outputs_now = 0;
  wdt_reset();
  return ran;
#else
  (void)buf;
  (void)n;
  (void)clk2;
  return 0;
#endif
}
