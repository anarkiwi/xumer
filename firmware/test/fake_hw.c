#include "fake_hw.h"

#include <string.h>

#include "bus.h"
#include "engine.h"
#include "fast.h"
#include "timed.h"

#define STEP_CLOCKS XU_CLOCKS_PER_US
#define ATN XU_LINE(ATN)
#define CLK XU_LINE(CLK)
#define DATA XU_LINE(DATA)
#define LINE_BYTE_MASK 0xE0
#define DEVICE_MASK 0x1F
#define DEV_EOI_US XU_IEC_PUBLIC_T_YE_MIN
#define DEV_EOI_HOLD_US XU_IEC_PUBLIC_T_EI_MIN
#define DEV_TURN_US XU_IEC_PUBLIC_T_TK_TYP
#define DEV_STEP_US XU_IEC_PUBLIC_T_S_MIN
#define DEV_VALID_US XU_IEC_PUBLIC_T_V_EXTERNAL_TALKER_MIN
#define DEV_GIVE_UP_US XU_IEC_PUBLIC_T_F_MAX

enum {
  D_IDLE,
  D_L_READY,
  D_L_FREE,
  D_L_START,
  D_L_EOI,
  D_L_START2,
  D_L_LOW,
  D_L_HIGH,
  D_ATN_IGNORE,
  D_T_TURN,
  D_T_PREP,
  D_T_WAIT,
  D_T_EOI1,
  D_T_EOI2,
  D_T_SET,
  D_T_REL,
  D_T_HOLD,
  D_T_FRAME,
};

fake_hw_t fake;

void fake_reset(void) {
  memset(&fake, 0, sizeof(fake));
  fake.host_reads = 1;
}

void fake_send(const uint8_t *data, uint8_t len) {
  fake_packet_t *p = &fake.out[(fake.out_head + fake.out_count) % FAKE_PACKETS];
  if (len) {
    memcpy(p->data, data, len);
  }
  p->len = len;
  fake.out_count++;
}

uint8_t fake_bus(void) {
  if (fake.sample)
    return fake.sample(fake.clock, fake.outputs, 1);
  return (uint8_t)(fake.lines | fake.outputs | fake.dev.lines);
}

void fake_device(uint8_t addr, const uint8_t *tx, unsigned n_tx) {
  memset(&fake.dev, 0, sizeof(fake.dev));
  fake.dev.present = 1;
  fake.dev.addr = addr;
  if (n_tx) {
    memcpy(fake.dev.tx, tx, n_tx);
  }
  fake.dev.n_tx = n_tx;
}

static uint8_t asserted(uint8_t line) { return (fake_bus() & line) != 0; }

/* Record a byte; under ATN, 1 when it addresses another device. */
static uint8_t dev_byte(fake_dev_t *d) {
  uint8_t b = d->shift;
  if (d->n_rx < FAKE_BYTES) {
    d->rx[d->n_rx] = b;
    d->rx_atn[d->n_rx] = d->atn;
    d->rx_eoi[d->n_rx] = d->eoi;
    d->n_rx++;
  }
  if (!d->atn) {
    return 0;
  }
  uint8_t kind = (uint8_t)(b & LINE_BYTE_MASK);
  uint8_t other = (b & DEVICE_MASK) != d->addr;
  if (b == XU_IEC_UNLISTEN) {
    d->listening = 0;
  } else if (b == XU_IEC_UNTALK) {
    d->talking = 0;
  } else if (kind == XU_IEC_LISTEN) {
    d->listening = !other;
  } else if (kind == XU_IEC_TALK) {
    d->talking = !other;
  }
  return (kind == XU_IEC_LISTEN || kind == XU_IEC_TALK) && other &&
         b != XU_IEC_UNLISTEN && b != XU_IEC_UNTALK;
}

static void dev_atn(fake_dev_t *d) {
  uint8_t atn = asserted(ATN);
  if (atn && !d->atn) {
    d->atn = 1;
    d->lines = DATA;
    d->state = D_L_READY;
    d->timer = 0;
  } else if (!atn && d->atn && d->state == D_ATN_IGNORE) {
    d->atn = 0;
    d->lines = 0;
    d->state = D_IDLE;
  } else if (!atn && d->atn && d->state == D_L_READY) {
    d->atn = 0;
    d->timer = 0;
    if (d->talking) {
      d->lines = 0;
      d->state = D_T_TURN;
    } else if (!d->listening) {
      d->lines = 0;
      d->state = D_IDLE;
    }
  }
}

static void dev_hold(fake_dev_t *d, uint32_t held) {
  if (!d->holds || held < d->hold_min) {
    d->hold_min = held;
  }
  if (held > d->hold_max) {
    d->hold_max = held;
  }
  d->holds++;
}

static void dev_listen(fake_dev_t *d) {
  switch (d->state) {
  case D_L_READY:
    if (!asserted(CLK) && d->timer >= d->holdoff_us) {
      d->lines &= (uint8_t)~DATA;
      d->timer = 0;
      d->eoi = 0;
      d->state = d->free_sample_us ? D_L_FREE : D_L_START;
    }
    return;
  case D_L_FREE:
    if (d->timer >= d->free_sample_us && !asserted(DATA)) {
      d->state = D_L_START;
    }
    return;
  case D_L_START:
  case D_L_START2:
    if (asserted(CLK)) {
      d->bit = 0;
      d->shift = 0;
      d->clk_at = fake.fine;
      d->state = D_L_LOW;
    } else if (d->state == D_L_START && d->timer > DEV_EOI_US &&
               !d->no_eoi_ack) {
      d->lines |= DATA;
      d->eoi = 1;
      d->timer = 0;
      d->state = D_L_EOI;
    }
    return;
  case D_L_EOI:
    if (d->timer >= DEV_EOI_HOLD_US && !d->eoi_ack_stuck) {
      d->lines &= (uint8_t)~DATA;
      d->state = D_L_START2;
    }
    return;
  case D_L_LOW:
    if (!asserted(CLK)) {
      dev_hold(d, fake.fine - d->clk_at);
      if (!asserted(DATA)) {
        d->shift = (uint8_t)(d->shift | (1U << d->bit));
      }
      d->state = D_L_HIGH;
    }
    return;
  default:
    if (asserted(CLK)) {
      d->clk_at = fake.fine;
      if (++d->bit < 8) {
        d->state = D_L_LOW;
        return;
      }
      if (!d->no_frame_ack) {
        d->lines |= DATA;
      }
      d->timer = 0;
      d->state = dev_byte(d) ? D_ATN_IGNORE : D_L_READY;
    }
    return;
  }
}

static uint32_t bit_step(const fake_dev_t *d) {
  return d->bit_step_us ? d->bit_step_us : DEV_STEP_US;
}

static void dev_send(fake_dev_t *d) {
  uint8_t bit = (uint8_t)((d->tx[d->tx_i] >> d->bit) & 1);
  switch (d->state) {
  case D_T_TURN:
    if (!asserted(ATN) && asserted(DATA) && d->timer >= DEV_TURN_US &&
        !d->no_turnaround) {
      d->lines = CLK;
      d->timer = 0;
      d->state = D_T_PREP;
    }
    return;
  case D_T_PREP:
    if (d->silent_talker && d->timer >= DEV_STEP_US) {
      d->lines = 0;
      d->state = D_IDLE;
      return;
    }
    if (d->tx_i < d->n_tx && d->timer >= DEV_STEP_US) {
      d->lines &= (uint8_t)~CLK;
      d->timer = 0;
      d->state = D_T_WAIT;
    }
    return;
  case D_T_WAIT:
  case D_T_EOI2:
    if (!asserted(DATA)) {
      d->timer = 0;
      if (d->state == D_T_WAIT && d->tx_i == d->n_tx - 1) {
        d->state = D_T_EOI1;
        return;
      }
      d->lines |= CLK;
      d->bit = 0;
      d->state = D_T_SET;
    }
    return;
  case D_T_EOI1:
    if (asserted(DATA)) {
      d->state = D_T_EOI2;
    }
    return;
  case D_T_SET:
    if (d->timer >= bit_step(d) && !d->stall_bits) {
      d->lines = (uint8_t)(bit ? CLK : (CLK | DATA));
      d->timer = 0;
      d->state = D_T_REL;
    }
    return;
  case D_T_REL:
    if (d->timer >= bit_step(d)) {
      d->lines &= (uint8_t)~CLK;
      d->timer = 0;
      d->state = D_T_HOLD;
    }
    return;
  case D_T_HOLD:
    if (d->timer >= DEV_VALID_US) {
      d->lines = CLK;
      d->timer = 0;
      d->state = ++d->bit < 8 ? D_T_SET : D_T_FRAME;
    }
    return;
  default:
    if (asserted(DATA)) {
      d->tx_i++;
      d->timer = 0;
      d->state = D_T_PREP;
      if (d->tx_i == d->n_tx) {
        d->lines = 0;
        d->state = D_IDLE;
      }
    } else if (d->timer > DEV_GIVE_UP_US) {
      d->lines = 0;
      d->state = D_IDLE;
    }
    return;
  }
}

static void dev_fast(fake_dev_t *d) {
  if (d->fast != FAKE_FAST_CLK) {
    return;
  }
  if ((d->lines & CLK) && asserted(DATA)) {
    d->lines = 0;
    d->fast = FAKE_FAST_RELEASED;
  } else {
    d->lines = CLK;
  }
}

static void dev_step(void) {
  fake_dev_t *d = &fake.dev;
  if (fake.change_at && fake.clock >= fake.change_at) {
    fake.lines = fake.change_lines;
    fake.change_at = 0;
  }
  if (d->fast) {
    dev_fast(d);
    return;
  }
  if (!d->present || d->deaf) {
    return;
  }
  dev_atn(d);
  d->timer++;
  if (d->state == D_ATN_IGNORE) {
    if (d->timer >= DEV_STEP_US) {
      d->lines = 0;
    }
  } else if (d->state >= D_T_TURN) {
    dev_send(d);
  } else if (d->state != D_IDLE) {
    dev_listen(d);
  }
}

uint32_t xu_hw_fine_begin(uint32_t now) {
  fake.fine_on = 1;
  fake.clock += fake.fine_setup_ticks * XU_TIMER_DIVIDER;
  fake.fine_start = fake.clock;
  fake.fine = 0;
  return now + fake.fine_setup_ticks;
}

uint32_t xu_hw_fine_ticks(void) {
  return (uint32_t)((fake.clock - fake.fine_start) / XU_TIMER_DIVIDER);
}

void xu_hw_fine_end(void) { fake.fine_on = 0; }

uint32_t xu_hw_fine_now(void) { return fake.fine; }

/* Fine time on by clocks; fake.clock counts every clock. */
static void advance(uint32_t clocks) {
  fake.fine += clocks;
  fake.clock += clocks;
}

/* A wait that nothing on the bus can end before its limit. */
static uint8_t quiet(uint32_t left) {
  return !fake.sample && !fake.dev.present && !fake.dev.fast &&
         (!fake.change_at || fake.change_at > fake.clock + left);
}

void xu_hw_wait(xu_wait_t *w) {
  uint32_t start = fake.fine;
  uint8_t prev = 0xFF;
  w->count = 0;
  w->lost = fake.wait_lost;
  w->met = 0;
  fake.waits++;
  for (;;) {
    dev_step();
    uint8_t bus = fake_bus();
    if (bus != prev && w->count < XU_WAIT_EDGES) {
      w->edge[w->count].t = fake.fine;
      w->edge[w->count].lines = bus;
      w->count++;
    }
    prev = bus;
    w->lines = bus;
    w->t = fake.fine;
    if (w->mask && (bus & w->mask) == w->value) {
      w->met = 1;
      if (w->act != XU_WAIT_NO_ACT) {
        xu_hw_outputs(w->act);
      }
      return;
    }
    uint32_t spent = fake.fine - start;
    if (spent >= w->limit) {
      return;
    }
    advance(quiet(w->limit - spent) ? w->limit - spent : STEP_CLOCKS);
  }
}

/* Fine time on by clocks, the device stepped from the current time on. */
static void fake_run(uint32_t clocks) {
  uint32_t end = fake.fine + clocks;
  while (fake.fine < end) {
    dev_step();
    advance(end - fake.fine > STEP_CLOCKS ? STEP_CLOCKS : end - fake.fine);
  }
}

void xu_hw_send_byte(xu_wait_t *w, uint8_t byte, uint8_t outputs) {
  uint8_t clk = (uint8_t)((outputs & ~(CLK | DATA)) | CLK);
  w->mask = DATA;
  w->value = 0;
  w->act = XU_WAIT_NO_ACT;
  if (w->limit > XU_IECSEND_LIMIT_MAX) {
    w->limit = XU_IECSEND_LIMIT_MAX;
  }
  xu_hw_wait(w);
  if (!w->met) {
    return;
  }
  fake.sends++;
  fake_run(XU_IECSEND_ACT_CLOCKS);
  xu_hw_outputs(clk);
  for (uint8_t i = 0; i < 8; i++) {
    uint8_t held = (uint8_t)(clk | (((byte >> i) & 1) ? 0 : DATA));
    fake_run(XU_IECSEND_FREE_CLOCKS);
    xu_hw_outputs(held);
    fake_run(XU_IECSEND_DATA_CLOCKS);
    xu_hw_outputs((uint8_t)(held & ~CLK));
    fake_run(XU_IECSEND_VALID_CLOCKS);
    xu_hw_outputs(clk);
  }
}

void xu_hw_recv_byte(xu_recv_t *r) {
  fake.recvs++;
  xu_hw_outputs(r->release);
  r->t_release = fake.fine;
  r->count = 0;
  r->byte = 0;
  r->data = 0;
  uint32_t prev = fake.fine;
  uint32_t limit = r->first_limit;
  uint32_t left = r->left;
  uint8_t want = CLK;
  for (;;) {
    dev_step();
    uint8_t bus = fake_bus();
    r->lines = bus;
    if ((bus & CLK) == want) {
      uint32_t gap = fake.fine - prev;
      if (r->count) {
        r->gap[r->count - 1] = (uint16_t)gap;
        left = gap < left ? left - gap : 0;
      } else {
        r->t = fake.fine;
      }
      if (bus & DATA) {
        r->data |= 1UL << r->count;
      }
      if (!want) {
        r->byte = (uint8_t)((r->byte >> 1) | ((bus & DATA) ? 0 : 0x80));
      }
      prev = fake.fine;
      want ^= CLK;
      limit = r->limit < left ? r->limit : left;
      if (++r->count == XU_RECV_EDGES) {
        xu_hw_outputs(r->ack);
        return;
      }
    } else if (fake.fine - prev >= limit) {
      return;
    }
    advance(STEP_CLOCKS);
  }
}

uint8_t xu_hw_lines(void) {
  fake.read_outputs |= fake.outputs;
  return fake_bus();
}

void xu_hw_outputs(uint8_t outputs) {
  fake.outputs = outputs;
  if (fake.sample)
    fake.sample(fake.clock, outputs, 0);
  if (fake.dev.present && !fake.dev.deaf && fake.dev.state == D_ATN_IGNORE) {
    dev_atn(&fake.dev);
  }
}

void xu_hw_led(uint8_t on) { fake.led = on; }

int16_t xu_hw_out_take(uint8_t *buf, uint8_t max) {
  if (!fake.out_count) {
    return -1;
  }
  fake_packet_t *p = &fake.out[fake.out_head];
  uint8_t n = (uint8_t)(p->len - fake.out_pos);
  n = n < max ? n : max;
  memcpy(buf, p->data + fake.out_pos, n);
  fake.out_pos = (uint8_t)(fake.out_pos + n);
  if (fake.out_pos == p->len) {
    fake.out_pos = 0;
    fake.out_head = (fake.out_head + 1) % FAKE_PACKETS;
    fake.out_count--;
  }
  return n;
}

uint8_t xu_hw_in_idle(void) {
  return fake.bank_len == 0 && (fake.host_reads || fake.busy == 0);
}

/* Whether the drive answers this go; counts the slice. */
static uint8_t drive_sync(void) {
  fake.read_outputs |= fake.outputs;
  fake.drive.slices++;
  if (!fake.drive.present ||
      (fake.drive.stop_after && fake.drive.bursts >= fake.drive.stop_after)) {
    return 0;
  }
  if (fake.drive.misses) {
    fake.drive.misses--;
    return 0;
  }
  return 1;
}

static void drive_count(uint8_t n) {
  if (fake.drive.bursts < FAKE_DRIVE_BURSTS) {
    fake.drive.burst[fake.drive.bursts] = n;
  }
  fake.drive.bursts++;
}

/* The drive's bytes for a read burst into the IN banks. */
static uint8_t drive_send(uint8_t n) {
  for (uint8_t i = 0; i < n; i++) {
    uint8_t byte = fake.drive.tx[fake.drive.tx_i++ % FAKE_DRIVE_BYTES];
    xu_hw_in_put(&byte, 1);
    if (fake.bank_len == XU_USB_BANK_BYTES) {
      xu_hw_in_commit();
    }
  }
  drive_count(n);
  return n;
}

uint8_t xu_hw_xb_read(uint8_t n) {
  if (!drive_sync()) {
    return 0;
  }
  drive_send(n);
  return 1;
}

uint8_t xu_hw_xb_write(const uint8_t *buf, uint8_t n) {
  if (!drive_sync()) {
    return 0;
  }
  for (uint8_t i = 0; i < n; i++) {
    fake.drive.rx[fake.drive.n_rx++ % FAKE_DRIVE_BYTES] = buf[i];
  }
  drive_count(n);
  return 1;
}

uint8_t xu_hw_srq_read(uint8_t n, uint8_t clk2) {
  fake.drive.clk2 = clk2;
  if (!drive_sync()) {
    return 0;
  }
  uint8_t lose = fake.drive.lose_after;
  return drive_send(lose && lose < n ? lose : n);
}

uint8_t xu_hw_srq_write(const uint8_t *buf, uint8_t n, uint8_t clk2) {
  fake.drive.clk2 = clk2;
  return xu_hw_xb_write(buf, n);
}

int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]) {
  if (!fake.out_count) {
    return -1;
  }
  fake_packet_t *p = &fake.out[fake.out_head];
  memcpy(buf, p->data, p->len);
  fake.out_head = (fake.out_head + 1) % FAKE_PACKETS;
  fake.out_count--;
  return p->len;
}

uint8_t xu_hw_in_free(void) {
  return fake.bank_len < 32 && (fake.host_reads || fake.busy < 2);
}

void xu_hw_in_put(const uint8_t *buf, uint8_t len) {
  memcpy(fake.bank + fake.bank_len, buf, len);
  fake.bank_len = (uint8_t)(fake.bank_len + len);
}

void xu_hw_in_commit(void) {
  if (fake.in_count == FAKE_PACKETS) {
    fake.in_count = 0;
  }
  fake_packet_t *p = &fake.in[fake.in_count++];
  memcpy(p->data, fake.bank, fake.bank_len);
  p->len = fake.bank_len;
  fake.bank_len = 0;
  if (!fake.host_reads) {
    fake.busy++;
  }
}

uint16_t xu_hw_release(uint8_t line) {
  fake.release_line = line;
  fake.outputs = 0;
  return fake.release_polls;
}

static uint32_t get24(const uint8_t *p) {
  return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16);
}

static void put24(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)v;
  p[1] = (uint8_t)(v >> 8);
  p[2] = (uint8_t)(v >> 16);
}

void xu_hw_sniff(xu_sniff_t *s) {
  fake.read_outputs |= fake.outputs;
  uint32_t budget = get24(s->budget);
  uint32_t duration = get24(s->duration);
  uint32_t count = 0;
  unsigned i = 0;
  for (;;) {
    uint8_t ev = i < fake.event_count ? fake.events[i++] : FAKE_WRAP;
    uint8_t rec[4] = {0, 0, 0, 0};
    if (ev == FAKE_WRAP) {
      count++;
      if (--duration == 0) {
        s->end = XU_TRACE_END_DURATION;
        break;
      }
      put24(rec, count);
      rec[3] = 0x40;
    } else {
      rec[0] = (uint8_t)i;
      rec[2] = fake.edge_lines;
    }
    if (--budget == 0) {
      s->end = XU_TRACE_END_DONE;
      break;
    }
    uint8_t before = s->bank;
    s->bank = (uint8_t)(s->bank - 0x20);
    if (before < 0x20) {
      xu_hw_in_commit();
      if (!xu_hw_in_free()) {
        s->end = XU_TRACE_END_OVERRUN;
        break;
      }
    }
    xu_hw_in_put(rec, 4);
  }
  put24(s->budget, budget);
  put24(s->duration, duration);
}

static uint8_t drive_end(uint8_t byte, uint8_t meta) {
  return meta && (byte == XU_DRIVE_STREAM_DRIVE_END_0 ||
                  byte == XU_DRIVE_STREAM_DRIVE_END_1 ||
                  byte == XU_DRIVE_STREAM_DRIVE_END_2);
}

/* One stream byte into the units as the stream loop puts it, or its end. */
static uint8_t stream_byte(xu_stream_t *s, uint64_t *bitmap, uint32_t *units,
                           unsigned i) {
  uint8_t byte = fake.drive.tx[i], meta = fake.drive.meta[i];
  s->last = meta;
  *bitmap = (*bitmap >> 1) | ((uint64_t)meta << (XU_STREAM_PAYLOAD_BYTES - 1));
  xu_put32(s->meta, xu_get32(s->meta) + meta);
  if (fake.drive.framing_at == i + 1) {
    return XU_STREAM_END_FRAMING;
  }
  if (!*units) {
    return XU_STREAM_END_TRUNCATED;
  }
  if (!xu_hw_in_free()) {
    return XU_STREAM_END_OVERRUN;
  }
  xu_hw_in_put(&byte, 1);
  if (++s->pos == XU_USB_BANK_BYTES) {
    xu_hw_in_commit();
  }
  if (s->pos == XU_STREAM_PAYLOAD_BYTES) {
    uint8_t trailer[XU_STREAM_BITMAP_BYTES + 2];
    for (unsigned k = 0; k < XU_STREAM_BITMAP_BYTES; k++) {
      trailer[k] = (uint8_t)(*bitmap >> (8 * k));
    }
    trailer[XU_STREAM_BITMAP_BYTES] = s->seq++;
    trailer[XU_STREAM_BITMAP_BYTES + 1] = XU_STREAM_PAYLOAD_BYTES;
    xu_hw_in_put(trailer, sizeof(trailer));
    xu_hw_in_commit();
    s->pos = 0;
    --*units;
  }
  return drive_end(byte, meta) ? XU_STREAM_END_DONE : XU_FAST_MISS;
}

uint8_t xu_hw_srq_stream(struct xu_stream *s) {
  if (!drive_sync()) {
    return XU_FAST_MISS;
  }
  uint32_t units = get24(s->units);
  uint64_t bitmap = 0;
  uint8_t end = XU_STREAM_END_TIMEOUT;
  memset(s->bitmap, 0, sizeof(s->bitmap));
  memset(s->meta, 0, sizeof(s->meta));
  s->seq = s->pos = s->last = 0;
  for (unsigned i = 0; i < fake.drive.stream_n && end == XU_STREAM_END_TIMEOUT;
       i++) {
    uint8_t got = stream_byte(s, &bitmap, &units, i);
    end = got == XU_FAST_MISS ? end : got;
  }
  for (unsigned k = 0; k < XU_STREAM_BITMAP_BYTES; k++) {
    s->bitmap[k] = (uint8_t)(bitmap >> (8 * k));
  }
  put24(s->units, units);
  drive_count(0);
  return end;
}
