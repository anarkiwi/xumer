#include "fast.h"

#include <stddef.h>
#include <string.h>

#include "hw.h"

#define BANK XU_USB_BANK_BYTES
#define BURST XU_BUDGETS_BURST_BYTES
#define RETRACTED (1U << XU_STATUS_FLAGS_RETRACTED)

_Static_assert(BURST == 2 * BANK, "a burst fills both banks");
_Static_assert(XU_DRIVE_XB_BURST_BYTES == BURST, "drive and adapter bursts");
_Static_assert(XU_STREAM_UNIT_BYTES == BURST, "a stream unit is both banks");
_Static_assert(offsetof(xu_stream_t, units) == XU_STREAM_ST_UNITS, "units");
_Static_assert(offsetof(xu_stream_t, bitmap) == XU_STREAM_ST_BITMAP, "bitmap");
_Static_assert(offsetof(xu_stream_t, seq) == XU_STREAM_ST_SEQ, "seq");
_Static_assert(offsetof(xu_stream_t, pos) == XU_STREAM_ST_POS, "pos");
_Static_assert(offsetof(xu_stream_t, meta) == XU_STREAM_ST_META, "meta");
_Static_assert(offsetof(xu_stream_t, last) == XU_STREAM_ST_LAST, "last");

#define PAYLOAD XU_STREAM_PAYLOAD_BYTES

_Static_assert(BURST <= UINT8_MAX, "burst lengths must fit uint8_t");
_Static_assert(PAYLOAD < 64 && PAYLOAD <= 8 * XU_STREAM_BITMAP_BYTES,
               "payload needs one bitmap bit per byte and a 64-bit mask");
_Static_assert(XU_STREAM_BITMAP_BYTES <= sizeof(uint64_t),
               "stream bitmap must fit uint64_t");
_Static_assert(PAYLOAD <= XU_STREAM_BITMAP_OFFSET &&
                   XU_STREAM_BITMAP_OFFSET + XU_STREAM_BITMAP_BYTES <=
                       XU_STREAM_SEQ_OFFSET &&
                   XU_STREAM_SEQ_OFFSET < XU_STREAM_TAG_OFFSET &&
                   XU_STREAM_TAG_OFFSET < BURST,
               "stream fields must fit without overlap");

#define BITMAP_MASK ((1ULL << PAYLOAD) - 1)
#define US_TICKS(us) (((us) * (XU_TICKS_PER_S / 1000UL) + 999UL) / 1000UL)

enum { ATN_NONE, ATN_ASSERT, ATN_HOLD };

uint8_t xu_fast_op(uint8_t op) {
  return op == XU_OPS_XB_READ || op == XU_OPS_XB_WRITE ||
         op == XU_OPS_SRQ_READ || op == XU_OPS_SRQ_WRITE ||
         op == XU_OPS_SRQ_STREAM;
}

static uint8_t clk2(const xu_engine_t *e) {
  return (e->cmd.flags & (1U << XU_FLAGS_CLK2)) != 0;
}

/* Bytes one read burst moved: n, fewer when a next byte did not come, 0
 * when no SYNC came. */
static uint8_t read_burst(xu_engine_t *e, uint8_t n) {
  if (e->cmd.op == XU_OPS_XB_READ) {
    return xu_hw_xb_read(n) ? n : 0;
  }
  return xu_hw_srq_read(n, clk2(e));
}

static uint8_t write_burst(xu_engine_t *e, uint8_t n) {
  if (e->cmd.op == XU_OPS_XB_WRITE) {
    return xu_hw_xb_write(e->burst, n);
  }
  return xu_hw_srq_write(e->burst, n, clk2(e));
}

static uint8_t timed_out(const xu_engine_t *e, uint32_t now) {
  return now - e->start >= e->limit;
}

static uint8_t burst_of(uint32_t left) {
  return (uint8_t)(left < BURST ? left : BURST);
}

static void ran(xu_engine_t *e, uint8_t ok) {
  if (ok) {
    e->detail++;
  } else {
    e->flags |= RETRACTED;
  }
}

/* Read bursts start with both IN banks free. */
static void run_read(xu_engine_t *e, uint32_t now) {
  uint32_t left = e->cmd.in_len - e->in_sent;
  e->count = e->in_sent;
  if (!left) {
    xu_engine_finish(e, XU_STATUS_OK);
    return;
  }
  if (timed_out(e, now)) {
    xu_engine_finish(e, XU_STATUS_TIMEOUT);
    return;
  }
  if (!xu_hw_in_idle()) {
    return;
  }
  uint8_t n = burst_of(left);
  uint8_t got = read_burst(e, n);
  ran(e, got != 0);
  e->in_sent += got;
  e->count = e->in_sent;
  e->bank_fill = (uint8_t)(got % BANK);
  if (got && got < n) {
    xu_engine_finish(e, XU_STATUS_SYNC_LOST);
  }
}

/* Write bursts start with all their bytes taken from the OUT banks. */
static void run_write(xu_engine_t *e, uint32_t now) {
  uint32_t left = e->cmd.out_len - e->count;
  if (!left) {
    xu_engine_finish(e, XU_STATUS_OK);
    return;
  }
  uint8_t n = burst_of(left);
  while (e->staged < n) {
    int16_t got =
        xu_hw_out_take(e->burst + e->staged, (uint8_t)(n - e->staged));
    if (got < 0) {
      break;
    }
    e->staged = (uint8_t)(e->staged + got);
    e->out_left -= (uint32_t)got;
  }
  if (timed_out(e, now)) {
    xu_engine_finish(e, e->staged < n ? XU_STATUS_OUT_UNDERRUN
                                      : XU_STATUS_TIMEOUT);
    return;
  }
  if (e->staged < n) {
    return;
  }
  uint8_t ok = write_burst(e, n);
  ran(e, ok);
  if (ok) {
    e->count += n;
    e->staged = 0;
  }
}

static uint32_t get_le(const uint8_t *p, uint8_t n) {
  uint32_t v = 0;
  while (n--) {
    v = (v << 8) | p[n];
  }
  return v;
}

static void put_le(uint8_t *p, uint32_t v, uint8_t n) {
  for (uint8_t i = 0; i < n; i++, v >>= 8) {
    p[i] = (uint8_t)v;
  }
}

/* Data units the stream may send: all of in_len but the terminal unit. */
static uint32_t stream_units(const xu_engine_t *e) {
  uint32_t units = e->cmd.in_len / XU_STREAM_UNIT_BYTES - 1;
  return units < XU_FAST_UNITS_MAX ? units : XU_FAST_UNITS_MAX;
}

/* After the loop: take back a byte it did not deliver, count what it sent
 * and lay out the rest of a partial data unit for the tail. */
static void stream_ended(xu_engine_t *e, uint8_t end) {
  xu_stream_t *s = &e->stream;
  uint64_t bitmap = 0;
  for (uint8_t i = XU_STREAM_BITMAP_BYTES; i--;) {
    bitmap = (bitmap << 8) | s->bitmap[i];
  }
  s->metas = get_le(s->meta, sizeof(s->meta));
  if (end == XU_STREAM_END_OVERRUN || end == XU_STREAM_END_FRAMING ||
      end == XU_STREAM_END_TRUNCATED) {
    s->metas -= s->last;
    bitmap = (bitmap << 1) & BITMAP_MASK;
  }
  s->sent = stream_units(e) - get_le(s->units, sizeof(s->units));
  s->payload = s->sent * PAYLOAD + s->pos;
  e->in_sent = s->sent * XU_STREAM_UNIT_BYTES + s->pos;
  s->end = end;
  s->atn = end == XU_STREAM_END_DONE ? ATN_NONE : ATN_ASSERT;
  s->tail = BURST;
  s->terminal = 0;
  e->phase = 1;
  if (!s->pos) {
    return;
  }
  bitmap >>= PAYLOAD - s->pos;
  memset(e->burst, 0, BURST);
  for (uint8_t i = 0; i < XU_STREAM_BITMAP_BYTES; i++, bitmap >>= 8) {
    e->burst[XU_STREAM_BITMAP_OFFSET + i] = (uint8_t)bitmap;
  }
  e->burst[XU_STREAM_SEQ_OFFSET] = s->seq++;
  e->burst[XU_STREAM_TAG_OFFSET] = s->pos;
  s->tail = s->pos;
  s->sent++;
}

static void terminal_unit(xu_engine_t *e) {
  xu_stream_t *s = &e->stream;
  memset(e->burst, 0, BURST);
  e->burst[XU_STREAM_END_UNIT_STATUS_OFFSET] = s->end;
  put_le(e->burst + XU_STREAM_END_UNIT_PAYLOAD_COUNT_OFFSET, s->payload, 4);
  put_le(e->burst + XU_STREAM_END_UNIT_META_COUNT_OFFSET, s->metas, 4);
  put_le(e->burst + XU_STREAM_END_UNIT_UNITS_OFFSET, s->sent, 4);
  e->burst[XU_STREAM_SEQ_OFFSET] = s->seq;
  e->burst[XU_STREAM_TAG_OFFSET] = XU_STREAM_TAG_END;
  s->tail = 0;
  s->terminal = 1;
}

/* Stop the drive through ATN (docs/spec/transports.md#stop). Returns 1 when
 * ATN is released again. */
static uint8_t stream_stop(xu_engine_t *e, uint32_t now) {
  xu_stream_t *s = &e->stream;
  if (s->atn == ATN_ASSERT) {
    xu_engine_outputs(e, 1U << XU_LINES_ATN);
    s->atn_start = s->quiet_start = now;
    s->atn = ATN_HOLD;
  }
  if (s->atn != ATN_HOLD) {
    return 1;
  }
  if (xu_hw_lines() & (1U << XU_LINES_SRQ)) {
    s->quiet_start = now;
  }
  uint32_t held = now - s->atn_start;
  if (held >= US_TICKS(XU_BUDGETS_ATN_HOLD_MAX_US) ||
      (held >= US_TICKS(XU_BUDGETS_ATN_HOLD_MIN_US) &&
       now - s->quiet_start >= US_TICKS(XU_BUDGETS_ATN_QUIET_US))) {
    xu_engine_outputs(e, 0);
    s->atn = ATN_NONE;
    return 1;
  }
  return 0;
}

/* The tail, with USB serviced: the rest of a partial data unit, then the
 * terminal unit, bank by bank, and the ATN stop. */
static void stream_tail(xu_engine_t *e, uint32_t now) {
  xu_stream_t *s = &e->stream;
  uint8_t stopped = stream_stop(e, now);
  for (;;) {
    if (s->tail == BURST) {
      if (s->terminal) {
        break;
      }
      terminal_unit(e);
    }
    if (!xu_hw_in_free()) {
      return;
    }
    uint8_t end = s->tail < BANK ? BANK : BURST;
    xu_hw_in_put(e->burst + s->tail, (uint8_t)(end - s->tail));
    xu_hw_in_commit();
    e->in_sent += end - s->tail;
    s->tail = end;
  }
  if (!stopped) {
    return;
  }
  e->count = e->in_sent;
  e->detail = s->end;
  xu_engine_finish(e, s->end == XU_STREAM_END_DONE ? XU_STATUS_OK
                                                   : XU_STATUS_STREAM_END);
}

static void run_stream(xu_engine_t *e, uint32_t now) {
  if (e->phase) {
    stream_tail(e, now);
    return;
  }
  if (timed_out(e, now)) {
    xu_engine_finish(e, XU_STATUS_TIMEOUT);
    return;
  }
  if (!xu_hw_in_idle()) {
    return;
  }
  put_le(e->stream.units, stream_units(e), sizeof(e->stream.units));
  uint8_t end = xu_hw_srq_stream(&e->stream);
  if (end == XU_FAST_MISS) {
    e->flags |= RETRACTED;
    return;
  }
  stream_ended(e, end);
}

void xu_fast_run(xu_engine_t *e, uint32_t now) {
  if (e->cmd.op == XU_OPS_SRQ_STREAM) {
    run_stream(e, now);
  } else if (e->cmd.op == XU_OPS_XB_READ || e->cmd.op == XU_OPS_SRQ_READ) {
    run_read(e, now);
  } else {
    run_write(e, now);
  }
}
