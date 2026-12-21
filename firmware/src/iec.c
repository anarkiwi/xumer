#include "iec.h"

#include "bus.h"
#include "hw.h"
#include "timed.h"

#define US(us) ((uint32_t)(us) * XU_CLOCKS_PER_US)
#define MS(ms) ((uint32_t)(ms) * 1000UL * XU_CLOCKS_PER_US)
/* A wait between USB service passes. */
#define SLICE_US 1000
#define SLICE US(SLICE_US)
#define ATN XU_LINE(ATN)
#define CLK XU_LINE(CLK)
#define DATA XU_LINE(DATA)
#define RESET XU_LINE(RESET)
#define NONE XU_WAIT_NO_ACT
#define RECORD XU_TRACE_RECORD_BYTES
#define BANK XU_USB_BANK_BYTES
#define KIND(name) ((uint32_t)XU_TRACE_KIND_##name << 30)
#define STATUS_FLAG(name) (1U << XU_STATUS_FLAGS_##name)
#define EDGE_LINES_SHIFT 16
#define EDGE_OUTPUTS_SHIFT 21
#define DATA_FROM_BUS (1UL << 8)
#define DATA_EOI (1UL << 9)
#define DATA_UNDER_ATN (1UL << 10)
#define SEG_KIND 0x0F
#define SEG_COUNT_SHIFT 4
#define NO_SA 0xFF
#define BITS 8
#define BUS_FREE_WAIT_US 2000
#define BUS_FREE_POLL_US 10

_Static_assert(US(XU_IEC_EOI_DETECT_US) <= XU_IECRECV_LIMIT_MAX &&
                   US(XU_IEC_BIT_WAIT_MAX_US) <= XU_IECRECV_LIMIT_MAX,
               "the receive's waits are single section waits");
_Static_assert(US(XU_IEC_LISTENER_BYTE_MAX_US) <= 0xFFFFFFUL,
               "the receive's byte clocks fit its 24-bit count");
/* One listener poll: a slice for the talker's ready, then the byte with its
 * EOI steps and ack gap, or its failure's release, inside the service bound
 * with a service pass to spare. */
_Static_assert(SLICE_US + XU_IEC_EOI_DETECT_US + XU_IEC_EOI_ACK_HOLD_US +
                       XU_IEC_LISTENER_BYTE_MAX_US +
                       XU_IEC_LISTENER_ACK_GAP_US +
                       XU_IEC_FRAME_TO_ATN_RELEASE_US <=
                   (XU_USB_TIMING_CONTROL_SERVICE_MAX_MS -
                    XU_USB_TIMING_SERVICE_PASS_MAX_MS) *
                       1000UL,
               "a listener's byte fits the USB service bound");

enum {
  PHASE_START,
  PHASE_RUN,
  PHASE_SETTLE,
  PHASE_TRACE_END,
};

enum {
  SEG_DONE,
  SEG_ATN,
  SEG_CMD,
  SEG_OUT,
  SEG_OUT_EOI,
  SEG_OUT_ATN,
  SEG_STAY,
  SEG_TURN,
  SEG_RELEASE,
  SEG_RECV,
  SEG_TALKER,
};

enum {
  STEP_YIELD,
  STEP_NEXT,
  STEP_FAILED,
};

enum {
  SRC_BYTE,
  SRC_WAIT,
  SRC_END,
};

uint8_t xu_line_op(uint8_t op) {
  return op == XU_OPS_BUS_RESET || op == XU_OPS_LINES_SET ||
         op == XU_OPS_LINES_WAIT || op == XU_OPS_RELEASE_TIME ||
         op == XU_OPS_FAST_OPEN || op == XU_OPS_FAST_CLOSE || xu_iec_op(op);
}

uint8_t xu_iec_op(uint8_t op) {
  return op >= XU_OPS_IEC_LISTEN && op <= XU_OPS_IEC_ATN;
}

uint8_t xu_role_lines(uint8_t role) {
  if (role == XU_ROLE_TALKER) {
    return CLK;
  }
  return role == XU_ROLE_LISTENER ? DATA : 0;
}

static uint8_t traced(const xu_engine_t *e) {
  return (e->cmd.flags & (1U << XU_FLAGS_TRACE)) != 0;
}

static void overrun(xu_engine_t *e) {
  e->trace.on = 0;
  e->trace.end = XU_TRACE_END_OVERRUN;
  e->flags |= STATUS_FLAG(TRACE_OVERRUN);
}

static void trace_put(xu_engine_t *e, uint32_t record) {
  if (!e->trace.on) {
    return;
  }
  if (!e->trace.left) {
    overrun(e);
    return;
  }
  if (e->bank_fill == BANK) {
    xu_hw_in_commit();
    e->bank_fill = 0;
  }
  if (!xu_hw_in_free()) {
    overrun(e);
    return;
  }
  xu_engine_put_record(e, record);
  e->trace.left--;
}

static void trace_time(xu_engine_t *e, uint32_t t) {
  while (e->trace.on && e->trace.wraps < (t >> 16)) {
    e->trace.wraps++;
    trace_put(e, KIND(TIME) | e->trace.wraps);
  }
}

static void trace_edge(xu_engine_t *e, uint32_t t, uint8_t lines,
                       uint8_t outputs) {
  if (!e->trace.on ||
      (lines == e->trace.lines && outputs == e->trace.outputs)) {
    return;
  }
  trace_time(e, t);
  trace_put(e, KIND(EDGE) | (t & 0xFFFF) |
                   ((uint32_t)lines << EDGE_LINES_SHIFT) |
                   ((uint32_t)outputs << EDGE_OUTPUTS_SHIFT));
  e->trace.lines = lines;
  e->trace.outputs = outputs;
}

static void trace_data(xu_engine_t *e, uint8_t byte, uint32_t bits) {
  trace_put(e, KIND(DATA) | byte | bits);
}

/* Trace an output write made at fine time t. Lines it releases are not read
 * as released before they have had rise_clocks. */
static void wrote(xu_engine_t *e, uint8_t was, uint8_t outputs, uint32_t t) {
  trace_edge(e, t, (uint8_t)(e->trace.lines | (outputs & ~was)), outputs);
  if (was & ~outputs) {
    e->iec.rising = (uint8_t)(e->iec.rising | (was & ~outputs));
    e->iec.t_rise = t + XU_BUDGETS_RISE_CLOCKS;
  }
}

/* Drive the outputs and trace the write; returns its fine time. */
static uint32_t out(xu_engine_t *e, uint8_t outputs) {
  uint8_t was = e->outputs;
  xu_engine_outputs(e, outputs);
  uint32_t t = xu_hw_fine_now();
  wrote(e, was, outputs, t);
  return t;
}

static uint32_t since(uint32_t t) { return xu_hw_fine_now() - t; }

/* Trace the edges a wait saw and keep its last sample. */
static void waited(xu_engine_t *e, const xu_wait_t *w) {
  for (uint8_t i = 0; i < w->count; i++) {
    trace_edge(e, w->edge[i].t, w->edge[i].lines, e->outputs);
  }
  if (w->lost && e->trace.on) {
    e->flags |= STATUS_FLAG(TRACE_OVERRUN);
  }
  e->iec.seen = w->lines;
  e->iec.t_seen = w->t;
}

/* Wait up to clocks for (lines & mask) == value, in waits of at most
 * XU_WAIT_LIMIT_MAX; act is written at the match. */
static uint8_t wait_raw(xu_engine_t *e, uint8_t mask, uint8_t value,
                        uint8_t act, uint32_t clocks) {
  uint32_t start = xu_hw_fine_now();
  uint32_t left = clocks;
  xu_wait_t w;
  for (;;) {
    w.mask = mask;
    w.value = value;
    w.act = act;
    w.limit = (uint16_t)(left > XU_WAIT_LIMIT_MAX ? XU_WAIT_LIMIT_MAX : left);
    xu_hw_wait(&w);
    waited(e, &w);
    uint32_t spent = since(start);
    if (w.met || spent >= clocks) {
      break;
    }
    left = clocks - spent;
  }
  if (w.met && act != NONE) {
    e->outputs = act;
    trace_edge(e, w.t + XU_IECWAIT_ACT_CLOCKS, (uint8_t)(w.lines | act), act);
  }
  return w.met;
}

static void settle(xu_engine_t *e, uint8_t mask) {
  if (!(e->iec.rising & mask)) {
    return;
  }
  e->iec.rising = 0;
  int32_t left = (int32_t)(e->iec.t_rise - xu_hw_fine_now());
  if (left > 0) {
    wait_raw(e, 0, 0, NONE, (uint32_t)left);
  }
}

static uint8_t wait(xu_engine_t *e, uint8_t mask, uint8_t value, uint8_t act,
                    uint32_t clocks) {
  settle(e, mask);
  return wait_raw(e, mask, value, act, clocks);
}

static void delay_to(xu_engine_t *e, uint32_t t) {
  int32_t left = (int32_t)(t - xu_hw_fine_now());
  if (left > 0) {
    wait(e, 0, 0, NONE, (uint32_t)left);
  }
}

/* Write the trace's END when a bank takes it, then the status. */
static void close_out(xu_engine_t *e, uint32_t now) {
  if (e->trace.pending) {
    if (e->bank_fill == BANK) {
      xu_hw_in_commit();
      e->bank_fill = 0;
    }
    if (!xu_hw_in_free()) {
      if (now - e->start < e->limit) {
        return;
      }
      e->code = XU_STATUS_TIMEOUT;
    } else {
      xu_engine_put_record(e, KIND(END) | e->trace.end);
    }
    e->trace.pending = 0;
  }
  if (e->out_left) {
    e->state = XU_ENG_DISCARD;
    return;
  }
  xu_engine_finish(e, e->code);
}

/* Coarse ticks now: the command's start plus its fine time. */
static uint32_t coarse(const xu_engine_t *e) {
  return e->start + xu_hw_fine_ticks();
}

static void done(xu_engine_t *e, uint32_t now, uint8_t code) {
  if (code != XU_STATUS_OK) {
    if (xu_iec_op(e->cmd.op) && e->outputs) {
      delay_to(e, xu_hw_fine_now() + US(XU_IEC_FRAME_TO_ATN_RELEASE_US));
    }
    e->role = XU_ROLE_NONE;
    out(e, 0);
  }
  e->bus_end = coarse(e);
  e->bus_ended = 1;
  trace_time(e, xu_hw_fine_now());
  e->trace.on = 0;
  e->code = code;
  e->phase = PHASE_TRACE_END;
  close_out(e, now);
}

void xu_line_start(xu_engine_t *e) {
  uint8_t op = e->cmd.op;
  uint8_t keep = 0;
  if (xu_iec_op(op)) {
    keep = xu_role_lines(e->role);
  } else {
    keep = op == XU_OPS_LINES_SET && e->role == XU_ROLE_NONE ? e->outputs : 0;
    e->role = XU_ROLE_NONE;
  }
  uint8_t dropped = (uint8_t)(e->outputs & ~keep);
  xu_engine_outputs(e, keep);
  e->mark = xu_hw_fine_begin(e->start);
  xu_iec_t idle = {0};
  e->iec = idle;
  e->trace.on = traced(e);
  e->trace.pending = e->trace.on;
  e->trace.end = XU_TRACE_END_DONE;
  e->trace.wraps = 0;
  e->trace.left = e->cmd.in_len / RECORD - 1;
  e->trace.lines = (uint8_t)~0;
  trace_put(e, KIND(TIME));
  trace_edge(e, xu_hw_fine_now(), xu_hw_lines(), e->outputs);
  if (dropped) {
    wait(e, 0, 0, NONE, XU_BUDGETS_RISE_CLOCKS);
  }
}

static void run_lines_set(xu_engine_t *e, uint32_t now) {
  uint8_t mask = e->cmd.params[0];
  out(e, (uint8_t)((e->outputs & ~mask) | (e->cmd.params[1] & mask)));
  e->detail = e->outputs;
  done(e, now, XU_STATUS_OK);
}

/* Fine clocks span FINE_SPAN_TICKS ticks before they wrap. */
#define FINE_SPAN_SHIFT (32 - 6)
_Static_assert(XU_TIMER_DIVIDER == 1UL << (32 - FINE_SPAN_SHIFT),
               "a tick is 64 fine clocks");
#define FINE_SPAN_US_SHIFT (FINE_SPAN_SHIFT + 2)
_Static_assert(XU_US_PER_TICK == 4, "a tick is 4 us");

/* Microseconds from the wait's start to its last sample, past the fine
 * clock's wrap: the wraps follow from the ticks since the command began. */
static uint32_t waited_us(const xu_engine_t *e, uint32_t now) {
  uint32_t clocks = e->iec.t_seen - e->iec.t_mark;
  uint32_t ticks = now - e->start;
  uint32_t near = ticks - clocks / XU_TIMER_DIVIDER;
  uint32_t wraps = (near + (1UL << (FINE_SPAN_SHIFT - 1))) >> FINE_SPAN_SHIFT;
  return (wraps << FINE_SPAN_US_SHIFT) + clocks / XU_CLOCKS_PER_US;
}

static void run_lines_wait(xu_engine_t *e, uint32_t now) {
  uint8_t mask = e->cmd.params[0];
  uint8_t value = e->cmd.params[1];
  uint8_t never = (uint8_t)(value & ~mask);
  if (e->phase == PHASE_START) {
    e->iec.t_mark = xu_hw_fine_now();
    e->phase = PHASE_RUN;
    if (!never && (xu_hw_lines() & mask) == value) {
      done(e, now, XU_STATUS_OK);
      return;
    }
  }
  uint32_t elapsed = now - e->start;
  uint32_t left = e->limit - elapsed;
  uint32_t clocks = left < XU_TICKS_PER_MS ? left * XU_TIMER_DIVIDER : SLICE;
  uint8_t met = 0;
  if (mask && !never) {
    met = wait(e, mask, value, NONE, clocks);
  } else {
    wait(e, 0, 0, NONE, clocks);
  }
  e->detail = waited_us(e, now);
  if (met) {
    /* The sample follows the poll by less than one fine clock wrap. */
    uint32_t delta = e->iec.t_seen - (now - e->mark) * XU_TIMER_DIVIDER;
    done(e, now,
         delta / XU_TIMER_DIVIDER >= left ? XU_STATUS_TIMEOUT : XU_STATUS_OK);
  }
}

static void run_bus_reset(xu_engine_t *e, uint32_t now) {
  uint32_t hold = MS(xu_get16(e->cmd.params));
  uint32_t settle = MS(xu_get16(e->cmd.params + 2));
  xu_iec_t *s = &e->iec;
  if (e->phase == PHASE_START) {
    if (xu_hw_lines() & RESET) {
      done(e, now, XU_STATUS_BUS_BUSY);
      return;
    }
    s->t_mark = out(e, RESET);
    e->phase = PHASE_RUN;
    return;
  }
  if (e->phase == PHASE_RUN) {
    uint32_t held = since(s->t_mark);
    if (held < hold) {
      uint32_t left = hold - held;
      wait(e, 0, 0, NONE, left < SLICE ? left : SLICE);
      return;
    }
    s->t_mark = out(e, 0);
    if (!settle) {
      done(e, now, XU_STATUS_OK);
      return;
    }
    e->phase = PHASE_SETTLE;
  }
  uint8_t met = wait(e, CLK | DATA, 0, NONE, SLICE);
  uint32_t waited = s->t_seen - s->t_mark;
  e->detail = waited / MS(1);
  if (met) {
    done(e, now, XU_STATUS_OK);
  } else if (waited >= settle) {
    e->detail = xu_get16(e->cmd.params + 2);
    done(e, now, XU_STATUS_TIMEOUT);
  }
}

static void run_release_time(xu_engine_t *e, uint32_t now) {
  uint8_t line = e->cmd.params[0];
  uint32_t hold = US(xu_get16(e->cmd.params + 1));
  xu_iec_t *s = &e->iec;
  if (e->phase == PHASE_START) {
    s->t_mark = out(e, (uint8_t)(1U << line));
    e->phase = PHASE_RUN;
    return;
  }
  uint32_t held = since(s->t_mark);
  if (held < hold) {
    uint32_t left = hold - held;
    wait(e, 0, 0, NONE, left < SLICE ? left : SLICE);
    return;
  }
  uint32_t t = xu_hw_fine_now();
  uint16_t polls = xu_hw_release(line);
  e->outputs = 0;
  trace_edge(e, t, e->trace.lines, 0);
  if (polls) {
    e->detail = (uint32_t)polls * XU_BUDGETS_POLL_CLOCKS;
    trace_edge(e, t + e->detail, (uint8_t)(e->trace.lines & ~(1U << line)), 0);
    done(e, now, XU_STATUS_OK);
  } else {
    e->detail = XU_RELEASE_POLLS * XU_BUDGETS_POLL_CLOCKS;
    done(e, now, XU_STATUS_TIMEOUT);
  }
}

/* fast_open waits for CLK asserted alone, fast_close for CLK asserted; both
 * then assert DATA, wait for CLK released and release DATA
 * (docs/spec/transports.md#open-and-close). */
static void run_fast(xu_engine_t *e, uint32_t now) {
  if (e->phase == PHASE_START) {
    uint8_t mask = e->cmd.op == XU_OPS_FAST_OPEN ? CLK | DATA : CLK;
    if (wait(e, mask, CLK, DATA, SLICE)) {
      e->phase = PHASE_RUN;
    }
    return;
  }
  if (wait(e, CLK, 0, 0, SLICE)) {
    done(e, now, XU_STATUS_OK);
  }
}

static void iec_prog(xu_engine_t *e) {
  xu_iec_t *s = &e->iec;
  uint8_t dev = e->cmd.params[0];
  uint8_t sa = e->cmd.params[1];
  uint8_t n = 0;
  uint8_t c = 0;
  switch (e->cmd.op) {
  case XU_OPS_IEC_LISTEN:
  case XU_OPS_IEC_TALK:
    s->cmd[c++] = (uint8_t)((e->cmd.op == XU_OPS_IEC_LISTEN ? XU_IEC_LISTEN
                                                            : XU_IEC_TALK) +
                            dev);
    if (sa != NO_SA) {
      s->cmd[c++] = (uint8_t)(XU_IEC_SECOND + sa);
    }
    s->prog[n++] = SEG_ATN;
    s->prog[n++] = (uint8_t)(SEG_CMD | (c << SEG_COUNT_SHIFT));
    s->prog[n++] = e->cmd.op == XU_OPS_IEC_LISTEN ? SEG_STAY : SEG_TURN;
    break;
  case XU_OPS_IEC_UNLISTEN:
  case XU_OPS_IEC_UNTALK:
    s->cmd[0] =
        e->cmd.op == XU_OPS_IEC_UNLISTEN ? XU_IEC_UNLISTEN : XU_IEC_UNTALK;
    s->prog[n++] = SEG_ATN;
    s->prog[n++] = (uint8_t)(SEG_CMD | (1 << SEG_COUNT_SHIFT));
    s->prog[n++] = SEG_RELEASE;
    break;
  case XU_OPS_IEC_OPEN:
  case XU_OPS_IEC_CLOSE:
    s->cmd[0] = (uint8_t)(XU_IEC_LISTEN + dev);
    s->cmd[1] =
        (uint8_t)((e->cmd.op == XU_OPS_IEC_OPEN ? XU_IEC_OPEN : XU_IEC_CLOSE) +
                  sa);
    s->cmd[2] = XU_IEC_UNLISTEN;
    s->prog[n++] = SEG_ATN;
    s->prog[n++] = (uint8_t)(SEG_CMD | (2 << SEG_COUNT_SHIFT));
    s->prog[n++] = SEG_STAY;
    if (e->cmd.op == XU_OPS_IEC_OPEN) {
      s->prog[n++] = SEG_OUT_EOI;
    }
    s->prog[n++] = SEG_ATN;
    s->prog[n++] = (uint8_t)(SEG_CMD | (1 << SEG_COUNT_SHIFT));
    s->prog[n++] = SEG_RELEASE;
    break;
  case XU_OPS_IEC_WRITE:
    s->prog[n++] = SEG_TALKER;
    s->prog[n++] =
        (e->cmd.flags & (1U << XU_FLAGS_EOI_LAST)) ? SEG_OUT_EOI : SEG_OUT;
    break;
  case XU_OPS_IEC_READ:
    s->prog[n++] = SEG_RECV;
    break;
  default:
    s->prog[n++] = SEG_ATN;
    s->prog[n++] = SEG_OUT_ATN;
    s->prog[n++] = (uint8_t)(SEG_STAY + e->cmd.params[0]);
    break;
  }
  s->prog[n] = SEG_DONE;
  s->seg_left = (uint8_t)(s->prog[0] >> SEG_COUNT_SHIFT);
}

static void next_seg(xu_engine_t *e) {
  xu_iec_t *s = &e->iec;
  s->pc++;
  s->seg_left = (uint8_t)(s->prog[s->pc] >> SEG_COUNT_SHIFT);
  s->holdoff = 0;
}

static uint8_t next_byte(xu_engine_t *e, uint8_t kind, uint8_t *last) {
  xu_iec_t *s = &e->iec;
  *last = 0;
  if (kind == SEG_CMD) {
    if (!s->seg_left) {
      return SRC_END;
    }
    s->seg_left--;
    s->byte = s->cmd[s->cmd_i++];
    return SRC_BYTE;
  }
  if (s->buf_i == s->buf_len) {
    if (!e->out_left) {
      return SRC_END;
    }
    int16_t n = xu_hw_out_packet(s->buf);
    if (n <= 0) {
      return SRC_WAIT;
    }
    uint32_t take = (uint32_t)n < e->out_left ? (uint32_t)n : e->out_left;
    e->out_left -= take;
    s->buf_len = (uint8_t)take;
    s->buf_i = 0;
  }
  s->byte = s->buf[s->buf_i++];
  *last = s->buf_i == s->buf_len && !e->out_left;
  return SRC_BYTE;
}

/* The byte as talker once DATA is released, within clocks
 * (docs/spec/iec.md#jiffydos-detection); its edges are traced after it from
 * the section's schedule. Returns whether it was sent. */
static uint8_t send_byte(xu_engine_t *e, uint8_t atn, uint32_t clocks) {
  xu_iec_t *s = &e->iec;
  settle(e, DATA);
  xu_wait_t w;
  w.limit =
      (uint16_t)(clocks > XU_IECSEND_LIMIT_MAX ? XU_IECSEND_LIMIT_MAX : clocks);
  xu_hw_send_byte(&w, s->byte, atn);
  waited(e, &w);
  if (!w.met) {
    return 0;
  }
  uint8_t was = e->outputs;
  uint8_t clk = (uint8_t)(atn | CLK);
  uint32_t t = w.t + XU_IECSEND_ACT_CLOCKS;
  wrote(e, was, clk, t);
  for (uint8_t i = 0; i < BITS; i++) {
    uint8_t held = (uint8_t)(clk | (((s->byte >> i) & 1) ? 0 : DATA));
    wrote(e, clk, held, t + XU_IECSEND_FREE_CLOCKS);
    wrote(e, held, (uint8_t)(held & ~CLK), t + XU_IECSEND_HOLD_CLOCKS);
    t += XU_IECSEND_PERIOD_CLOCKS;
    wrote(e, (uint8_t)(held & ~CLK), clk, t);
  }
  e->outputs = clk;
  return 1;
}

/* An EOI byte after the listeners are ready: the EOI acknowledgement, then
 * the byte once DATA is released again. */
static uint8_t send_eoi(xu_engine_t *e, uint8_t atn) {
  if (!wait(e, DATA, DATA, NONE, US(XU_IEC_BIT_WAIT_MAX_US))) {
    return XU_STATUS_FRAME;
  }
  uint32_t end = xu_hw_fine_now() + US(XU_IEC_BIT_WAIT_MAX_US);
  for (;;) {
    int32_t left = (int32_t)(end - xu_hw_fine_now());
    if (left <= 0) {
      return XU_STATUS_FRAME;
    }
    if (send_byte(e, atn, (uint32_t)left)) {
      return XU_STATUS_OK;
    }
  }
}

/* The listeners' frame ack, then the gap before the next byte. */
static uint8_t frame_ack(xu_engine_t *e) {
  if (!wait(e, DATA, DATA, NONE, US(XU_IEC_FRAME_ACK_WAIT_MAX_US))) {
    return XU_STATUS_FRAME;
  }
  delay_to(e, e->iec.t_seen + US(XU_IEC_BETWEEN_BYTES_US));
  return XU_STATUS_OK;
}

static uint8_t send_step(xu_engine_t *e, uint32_t now, uint8_t kind) {
  xu_iec_t *s = &e->iec;
  uint8_t atn = (kind == SEG_CMD || kind == SEG_OUT_ATN) ? ATN : 0;
  if (!s->holdoff) {
    uint8_t last;
    uint8_t got = next_byte(e, kind, &last);
    if (got != SRC_BYTE) {
      return got == SRC_END ? STEP_NEXT : STEP_YIELD;
    }
    s->eoi = kind == SEG_OUT_EOI && last;
    settle(e, DATA);
    if (!(xu_hw_lines() & DATA)) {
      done(e, now, XU_STATUS_NO_DEVICE);
      return STEP_FAILED;
    }
    out(e, atn);
    s->holdoff = 1;
  }
  if (s->eoi ? !wait(e, DATA, 0, NONE, SLICE) : !send_byte(e, atn, SLICE)) {
    return STEP_YIELD;
  }
  s->holdoff = 0;
  uint8_t code = s->eoi ? send_eoi(e, atn) : XU_STATUS_OK;
  if (code == XU_STATUS_OK) {
    code = frame_ack(e);
  }
  if (code != XU_STATUS_OK) {
    done(e, now, code);
    return STEP_FAILED;
  }
  trace_data(e, s->byte, (s->eoi ? DATA_EOI : 0) | (atn ? DATA_UNDER_ATN : 0));
  if (kind != SEG_CMD) {
    e->count++;
  }
  return STEP_YIELD;
}

/* The receive's edges in the trace, after it: the release write, each CLK
 * edge with DATA as sampled, and the frame ack. */
static void recv_traced(xu_engine_t *e, uint8_t was, const xu_recv_t *r) {
  wrote(e, was, r->release, r->t_release);
  uint8_t keep = (uint8_t)(e->trace.lines & ~(CLK | DATA));
  uint32_t t = r->t;
  uint8_t lines = 0;
  for (uint8_t i = 0; i < r->count; i++) {
    t += i ? r->gap[i - 1] : 0;
    lines = (uint8_t)(keep | ((i & 1) ? 0 : CLK) |
                      (((r->data >> i) & 1) ? DATA : 0));
    trace_edge(e, t, lines, r->release);
  }
  e->outputs = r->release;
  e->iec.seen = r->lines;
  e->iec.t_seen = r->count ? t : xu_hw_fine_now();
  if (r->count == XU_RECV_EDGES) {
    e->outputs = r->ack;
    trace_edge(e, t + XU_IECRECV_ACT_CLOCKS, (uint8_t)(lines | DATA), r->ack);
  }
}

/* Steps 2 to 6 in the timed section, first_limit for the first CLK
 * assertion: the number of CLK edges seen. */
static uint8_t recv_run(xu_engine_t *e, uint32_t first_limit) {
  xu_recv_t r;
  uint8_t was = e->outputs;
  r.release = (uint8_t)(was & ~DATA);
  r.ack = (uint8_t)(r.release | DATA);
  r.first_limit = (uint16_t)first_limit;
  r.limit = (uint16_t)US(XU_IEC_BIT_WAIT_MAX_US);
  r.left = US(XU_IEC_LISTENER_BYTE_MAX_US);
  xu_hw_recv_byte(&r);
  recv_traced(e, was, &r);
  e->iec.byte = r.byte;
  return r.count;
}

/* One byte as listener once the talker is ready; *eoi when it carried EOI. */
static uint8_t recv_bits(xu_engine_t *e, uint8_t *eoi) {
  *eoi = 0;
  uint8_t count = recv_run(e, US(XU_IEC_EOI_DETECT_US));
  if (!count) {
    *eoi = 1;
    uint32_t t = out(e, (uint8_t)(e->outputs | DATA));
    delay_to(e, t + US(XU_IEC_EOI_ACK_HOLD_US));
    count = recv_run(e, US(XU_IEC_BIT_WAIT_MAX_US));
  }
  if (count != XU_RECV_EDGES) {
    return XU_STATUS_FRAME;
  }
  delay_to(e, e->iec.t_seen + XU_IECRECV_ACT_CLOCKS +
                  US(XU_IEC_LISTENER_ACK_GAP_US));
  return XU_STATUS_OK;
}

static uint8_t recv_step(xu_engine_t *e, uint32_t now) {
  xu_iec_t *s = &e->iec;
  if (!s->holdoff) {
    if (traced(e) ? e->count >= e->cmd.in_len / RECORD
                  : e->count >= e->cmd.in_len) {
      return STEP_NEXT;
    }
    if (!(e->outputs & DATA)) {
      out(e, DATA);
      e->role = XU_ROLE_LISTENER;
    }
    if (!traced(e)) {
      if (e->bank_fill == BANK) {
        xu_hw_in_commit();
        e->bank_fill = 0;
      }
      if (!xu_hw_in_free()) {
        return STEP_YIELD;
      }
    }
    s->holdoff = 1;
    s->t_mark = xu_hw_fine_now();
  }
  if (!wait(e, CLK, 0, NONE, SLICE)) {
    if (since(s->t_mark) >= MS(XU_IEC_TALKER_READY_WAIT_MAX_MS)) {
      done(e, now, XU_STATUS_TIMEOUT);
      return STEP_FAILED;
    }
    return STEP_YIELD;
  }
  s->holdoff = 0;
  uint8_t eoi;
  uint8_t code = recv_bits(e, &eoi);
  if (code != XU_STATUS_OK) {
    done(e, now, code);
    return STEP_FAILED;
  }
  if (traced(e)) {
    trace_data(e, s->byte, DATA_FROM_BUS | (eoi ? DATA_EOI : 0));
  } else {
    xu_hw_in_put(&s->byte, 1);
    e->bank_fill++;
    e->in_sent++;
  }
  e->count++;
  if (eoi) {
    e->flags |= STATUS_FLAG(EOI);
    return STEP_NEXT;
  }
  return STEP_YIELD;
}

static uint8_t atn_end(xu_engine_t *e, uint32_t now, uint8_t kind) {
  if (kind == SEG_STAY || kind == SEG_RELEASE) {
    out(e, CLK);
    e->role = XU_ROLE_TALKER;
  } else {
    out(e, CLK | DATA);
    out(e, DATA);
    e->role = XU_ROLE_LISTENER;
    if (!wait(e, CLK, CLK, NONE, US(XU_IEC_TURNAROUND_WAIT_MAX_US))) {
      done(e, now, XU_STATUS_NO_DEVICE);
      return STEP_FAILED;
    }
  }
  return STEP_NEXT;
}

/* CLK, and ATN for an ATN phase, asserted with DATA released; a device's
 * DATA, then the ready delay. */
static uint8_t talker_start(xu_engine_t *e, uint32_t now, uint8_t atn) {
  out(e, (uint8_t)(atn | CLK));
  if (!wait(e, DATA, DATA, NONE, US(XU_IEC_ATN_RESPONSE_MAX_US))) {
    done(e, now, XU_STATUS_NO_DEVICE);
    return STEP_FAILED;
  }
  delay_to(e, xu_hw_fine_now() + US(XU_IEC_TALKER_READY_DELAY_US));
  return STEP_NEXT;
}

static uint8_t step(xu_engine_t *e, uint32_t now, uint8_t kind) {
  switch (kind) {
  case SEG_ATN:
    return talker_start(e, now, ATN);
  case SEG_CMD:
  case SEG_OUT:
  case SEG_OUT_EOI:
  case SEG_OUT_ATN:
    return send_step(e, now, kind);
  case SEG_RECV:
    return recv_step(e, now);
  case SEG_TALKER:
    e->role = XU_ROLE_TALKER;
    return talker_start(e, now, 0);
  default:
    return atn_end(e, now, kind);
  }
}

/* Whether ATN and RESET read not both asserted within the bus-free wait,
 * polled every BUS_FREE_POLL_US. */
static uint8_t bus_free(xu_engine_t *e) {
  uint32_t start = xu_hw_fine_now();
  while ((xu_hw_lines() & (ATN | RESET)) == (ATN | RESET)) {
    if (since(start) >= US(BUS_FREE_WAIT_US)) {
      return 0;
    }
    wait(e, 0, 0, NONE, US(BUS_FREE_POLL_US));
  }
  return 1;
}

/* At least atn_gap_min_us from the previous op's end to an ATN phase. */
static void atn_gap(xu_engine_t *e) {
  const int32_t need = XU_IEC_ATN_GAP_MIN_US / XU_US_PER_TICK;
  if (!e->bus_ended) {
    return;
  }
  int32_t gone = (int32_t)(coarse(e) - e->bus_end);
  if (gone < need) {
    gone = gone < 0 ? 0 : gone;
    delay_to(e,
             xu_hw_fine_now() + (uint32_t)(need - gone + 1) * XU_TIMER_DIVIDER);
  }
}

static void run_iec(xu_engine_t *e, uint32_t now) {
  if (e->phase == PHASE_START) {
    iec_prog(e);
    if ((e->iec.prog[0] & SEG_KIND) == SEG_ATN) {
      atn_gap(e);
    }
    if (e->cmd.op != XU_OPS_IEC_READ && !bus_free(e)) {
      done(e, now, XU_STATUS_BUS_BUSY);
      return;
    }
    e->phase = PHASE_RUN;
  }
  for (;;) {
    uint8_t kind = (uint8_t)(e->iec.prog[e->iec.pc] & SEG_KIND);
    if (kind == SEG_DONE) {
      done(e, now, XU_STATUS_OK);
      return;
    }
    uint8_t r = step(e, now, kind);
    if (r != STEP_NEXT) {
      return;
    }
    next_seg(e);
  }
}

void xu_line_run(xu_engine_t *e, uint32_t now) {
  if (e->phase == PHASE_TRACE_END) {
    close_out(e, now);
    return;
  }
  if (now - e->start >= e->limit) {
    done(e, now, XU_STATUS_TIMEOUT);
    return;
  }
  trace_time(e, xu_hw_fine_now());
  switch (e->cmd.op) {
  case XU_OPS_BUS_RESET:
    run_bus_reset(e, now);
    return;
  case XU_OPS_LINES_SET:
    run_lines_set(e, now);
    return;
  case XU_OPS_LINES_WAIT:
    run_lines_wait(e, now);
    return;
  case XU_OPS_RELEASE_TIME:
    run_release_time(e, now);
    return;
  case XU_OPS_FAST_OPEN:
  case XU_OPS_FAST_CLOSE:
    run_fast(e, now);
    return;
  default:
    run_iec(e, now);
    return;
  }
}
