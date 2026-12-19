#include "engine.h"

#include "bus.h"
#include "guards.h"
#include "hw.h"

#define BANK XU_USB_BANK_BYTES
#define RECORD XU_TRACE_RECORD_BYTES
#define KIND_SHIFT 6
#define STATUS_FLAG(name) (1U << XU_STATUS_FLAGS_##name)

enum {
  PHASE_START,
  PHASE_HOLD,
  PHASE_SETTLE,
  PHASE_END,
};

_Static_assert(1000000UL % XU_TICKS_PER_S == 0, "whole us per tick");
_Static_assert(XU_TICKS_PER_S % 1000UL == 0, "whole ticks per ms");

static void set_outputs(xu_engine_t *e, uint8_t outputs) {
  e->outputs = outputs;
  xu_hw_outputs(outputs);
}

static uint8_t timed_out(const xu_engine_t *e, uint32_t now) {
  return now - e->start >= e->limit;
}

static uint8_t passed(uint32_t now, uint32_t mark, uint32_t ticks) {
  return now - mark > ticks;
}

void xu_engine_init(xu_engine_t *e, uint32_t caps) {
  xu_engine_t idle = {0};
  *e = idle;
  e->caps = caps;
  set_outputs(e, 0);
}

void xu_engine_session_reset(xu_engine_t *e) {
  e->session.identified = 0;
  e->session.version_ok = 0;
  e->state = XU_ENG_IDLE;
  set_outputs(e, 0);
  xu_hw_led(0);
}

void xu_engine_identify(xu_engine_t *e, uint16_t w_value) {
  e->session.identified = 1;
  e->session.version_ok = xu_version_matches(w_value);
}

void xu_engine_lines(const xu_engine_t *e, uint8_t reply[2]) {
  reply[0] = xu_hw_lines();
  reply[1] = e->outputs;
}

uint32_t xu_sniff_wraps(uint32_t ms) {
  return (ms * XU_SNIFF_WRAP_NUM + XU_SNIFF_WRAP_DEN - 1) / XU_SNIFF_WRAP_DEN;
}

uint8_t xu_sniff_bank_code(uint8_t fill) {
  return (uint8_t)(((BANK - fill) / RECORD) << 5);
}

uint8_t xu_sniff_bank_fill(uint8_t code) {
  return (uint8_t)((BANK / RECORD - (code >> 5)) * RECORD);
}

static void finish(xu_engine_t *e, uint8_t code) {
  if (e->cmd.op != XU_OPS_LINES_SET || code != XU_STATUS_OK) {
    set_outputs(e, 0);
  }
  xu_status_pack(e->status, &e->cmd, code, e->flags, xu_hw_lines(), e->count,
                 e->detail);
  e->state = XU_ENG_FLUSH;
}

static void put_record(xu_engine_t *e, uint32_t record) {
  uint8_t bytes[RECORD];
  xu_put32(bytes, record);
  xu_hw_in_put(bytes, RECORD);
  e->bank_fill = (uint8_t)(e->bank_fill + RECORD);
  e->in_sent += RECORD;
  e->aux++;
}

static void run_echo(xu_engine_t *e, uint32_t now) {
  uint8_t buf[BANK];
  if (e->out_left == 0) {
    e->count = e->in_sent;
    finish(e, XU_STATUS_OK);
    return;
  }
  if (timed_out(e, now)) {
    e->count = e->in_sent;
    finish(e, XU_STATUS_TIMEOUT);
    return;
  }
  uint8_t forward = e->in_sent < e->cmd.in_len;
  if (forward && !xu_hw_in_free()) {
    return;
  }
  int16_t n = xu_hw_out_packet(buf);
  if (n < 0) {
    return;
  }
  uint32_t take = (uint32_t)n < e->out_left ? (uint32_t)n : e->out_left;
  e->out_left -= take;
  uint32_t room = e->cmd.in_len - e->in_sent;
  uint8_t m = (uint8_t)(take < room ? take : room);
  if (forward && m) {
    xu_hw_in_put(buf, m);
    xu_hw_in_commit();
    e->in_sent += m;
  }
}

static void run_bus_reset(xu_engine_t *e, uint32_t now) {
  uint32_t hold = xu_get16(e->cmd.params) * XU_TICKS_PER_MS;
  uint32_t settle = xu_get16(e->cmd.params + 2) * XU_TICKS_PER_MS;
  switch (e->phase) {
  case PHASE_START:
    if (xu_hw_lines() & XU_LINE(RESET)) {
      finish(e, XU_STATUS_BUS_BUSY);
      return;
    }
    set_outputs(e, XU_LINE(RESET));
    e->mark = now;
    e->phase = PHASE_HOLD;
    return;
  case PHASE_HOLD:
    if (timed_out(e, now)) {
      finish(e, XU_STATUS_TIMEOUT);
    } else if (passed(now, e->mark, hold)) {
      set_outputs(e, 0);
      e->mark = now;
      e->phase = PHASE_SETTLE;
      if (!settle) {
        finish(e, XU_STATUS_OK);
      }
    }
    return;
  default:
    e->detail = (now - e->mark) / XU_TICKS_PER_MS;
    if (!(xu_hw_lines() & (XU_LINE(CLK) | XU_LINE(DATA)))) {
      finish(e, XU_STATUS_OK);
    } else if (now - e->mark >= settle || timed_out(e, now)) {
      finish(e, XU_STATUS_TIMEOUT);
    }
    return;
  }
}

static void run_lines_wait(xu_engine_t *e, uint32_t now) {
  uint8_t mask = e->cmd.params[0];
  uint8_t value = e->cmd.params[1];
  e->detail = (now - e->start) * XU_US_PER_TICK;
  if ((xu_hw_lines() & mask) == value) {
    finish(e, XU_STATUS_OK);
  } else if (timed_out(e, now)) {
    finish(e, XU_STATUS_TIMEOUT);
  }
}

static void run_release_time(xu_engine_t *e, uint32_t now) {
  uint8_t line = e->cmd.params[0];
  uint32_t hold_us = xu_get16(e->cmd.params + 1);
  if (e->phase == PHASE_START) {
    set_outputs(e, (uint8_t)(1U << line));
    e->mark = now;
    e->phase = PHASE_HOLD;
    return;
  }
  if (timed_out(e, now)) {
    finish(e, XU_STATUS_TIMEOUT);
    return;
  }
  if (!passed(now, e->mark, (hold_us + XU_US_PER_TICK - 1) / XU_US_PER_TICK)) {
    return;
  }
  uint16_t polls = xu_hw_release(line);
  e->outputs = 0;
  if (polls) {
    e->detail = (uint32_t)polls * XU_BUDGETS_POLL_CLOCKS;
    finish(e, XU_STATUS_OK);
  } else {
    e->detail = XU_RELEASE_POLLS * XU_BUDGETS_POLL_CLOCKS;
    finish(e, XU_STATUS_TIMEOUT);
  }
}

static uint32_t get24(const uint8_t *p) {
  return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16);
}

static void put24(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)(v & 0xFF);
  p[1] = (uint8_t)((v >> 8) & 0xFF);
  p[2] = (uint8_t)((v >> 16) & 0xFF);
}

static void sniff_loop(xu_engine_t *e) {
  uint32_t ms = xu_get32(e->cmd.params);
  uint32_t records = e->cmd.in_len / RECORD;
  uint32_t budget = records - 1;
  xu_sniff_t s;
  if (budget > XU_SNIFF_BUDGET_MAX) {
    budget = XU_SNIFF_BUDGET_MAX;
  }
  if (e->cmd.timeout_ms < ms) {
    ms = e->cmd.timeout_ms;
    e->code = XU_STATUS_TIMEOUT;
  }
  put_record(e, (uint32_t)XU_TRACE_KIND_TIME << 30);
  put24(s.budget, budget);
  put24(s.duration, xu_sniff_wraps(ms));
  s.bank = xu_sniff_bank_code(e->bank_fill);
  s.end = XU_SNIFF_END_NONE;
  xu_hw_sniff(&s);
  uint32_t written = budget - get24(s.budget);
  if (s.end != XU_TRACE_END_DURATION) {
    written--;
  }
  e->in_sent += written * RECORD;
  e->aux += written;
  e->bank_fill = xu_sniff_bank_fill(s.bank);
  if (s.end == XU_TRACE_END_OVERRUN) {
    e->bank_fill = 0;
    e->flags |= STATUS_FLAG(TRACE_OVERRUN);
  }
  e->mark = s.end;
  e->phase = PHASE_END;
}

static void run_sniff(xu_engine_t *e, uint32_t now) {
  if (e->phase == PHASE_START) {
    if (timed_out(e, now)) {
      finish(e, XU_STATUS_TIMEOUT);
    } else if (xu_hw_in_free()) {
      sniff_loop(e);
    }
    return;
  }
  if (e->bank_fill == BANK) {
    xu_hw_in_commit();
    e->bank_fill = 0;
  }
  if (!xu_hw_in_free()) {
    if (timed_out(e, now)) {
      finish(e, XU_STATUS_TIMEOUT);
    }
    return;
  }
  put_record(e, ((uint32_t)XU_TRACE_KIND_END << 30) | e->mark);
  e->detail = e->aux;
  e->count = e->in_sent;
  finish(e, e->code);
}

static void run(xu_engine_t *e, uint32_t now) {
  switch (e->cmd.op) {
  case XU_OPS_ECHO:
    run_echo(e, now);
    return;
  case XU_OPS_BUS_RESET:
    run_bus_reset(e, now);
    return;
  case XU_OPS_LINES_SET: {
    uint8_t mask = e->cmd.params[0];
    set_outputs(e, (uint8_t)((e->outputs & ~mask) | (e->cmd.params[1] & mask)));
    e->detail = e->outputs;
    finish(e, XU_STATUS_OK);
    return;
  }
  case XU_OPS_LINES_WAIT:
    run_lines_wait(e, now);
    return;
  case XU_OPS_RELEASE_TIME:
    run_release_time(e, now);
    return;
  case XU_OPS_SNIFF:
    run_sniff(e, now);
    return;
  default:
    finish(e, XU_STATUS_NOT_SUPPORTED);
    return;
  }
}

static void start(xu_engine_t *e, uint32_t now) {
  uint8_t buf[BANK];
  int16_t n = xu_hw_out_packet(buf);
  if (n < 0) {
    return;
  }
  uint8_t decoded = xu_cmd_decode(buf, (uint8_t)n, &e->cmd);
  e->code = xu_cmd_verdict(&e->cmd, decoded, &e->session, e->caps);
  e->start = now;
  e->limit = xu_ms_to_ticks(xu_cmd_timeout_ms(&e->cmd), XU_TICKS_PER_S);
  e->mark = now;
  e->out_left = e->cmd.out_len;
  e->in_sent = 0;
  e->count = 0;
  e->detail = 0;
  e->aux = 0;
  e->flags = 0;
  e->bank_fill = 0;
  e->phase = PHASE_START;
  xu_hw_led(1);
  if (e->code != XU_STATUS_OK || e->cmd.op != XU_OPS_LINES_SET) {
    set_outputs(e, 0);
  }
  e->state = e->code == XU_STATUS_OK ? XU_ENG_RUN : XU_ENG_DISCARD;
}

static void discard(xu_engine_t *e, uint32_t now) {
  uint8_t buf[BANK];
  if (e->out_left) {
    int16_t n = xu_hw_out_packet(buf);
    if (n > 0) {
      e->out_left = (uint32_t)n >= e->out_left ? 0 : e->out_left - (uint32_t)n;
    }
  }
  if (e->out_left == 0) {
    finish(e, e->code);
  } else if (timed_out(e, now)) {
    finish(e, XU_STATUS_TIMEOUT);
  }
}

static uint8_t send(xu_engine_t *e) {
  if (e->state == XU_ENG_FLUSH) {
    if (e->bank_fill) {
      xu_hw_in_commit();
      e->bank_fill = 0;
    }
    uint8_t zlp =
        e->cmd.in_len && e->in_sent < e->cmd.in_len && e->in_sent % BANK == 0;
    e->state = zlp ? XU_ENG_ZLP : XU_ENG_STATUS;
  }
  if (!xu_hw_in_free()) {
    return 0;
  }
  if (e->state == XU_ENG_ZLP) {
    xu_hw_in_commit();
    e->state = XU_ENG_STATUS;
    return 0;
  }
  xu_hw_in_put(e->status, XU_USB_STATUS_BYTES);
  xu_hw_in_commit();
  e->state = XU_ENG_IDLE;
  xu_hw_led(0);
  return 1;
}

uint8_t xu_engine_poll(xu_engine_t *e, uint32_t now) {
  switch (e->state) {
  case XU_ENG_IDLE:
    start(e, now);
    return 0;
  case XU_ENG_DISCARD:
    discard(e, now);
    return 0;
  case XU_ENG_RUN:
    run(e, now);
    return 0;
  default:
    return send(e);
  }
}

uint8_t xu_engine_abort(xu_engine_t *e,
                        uint8_t reply[XU_USB_ABORT_REPLY_BYTES]) {
  uint8_t running = e->state != XU_ENG_IDLE;
  xu_put16(reply, running ? e->cmd.tag : 0);
  reply[2] = running ? e->cmd.op : 0;
  reply[3] = running;
  xu_put32(reply + 4, running ? e->in_sent : 0);
  set_outputs(e, 0);
  e->state = XU_ENG_IDLE;
  xu_hw_led(0);
  return running;
}
