#include "engine.h"

#include "bus.h"
#include "fast.h"
#include "guards.h"
#include "hw.h"
#include "iec.h"

#define BANK XU_USB_BANK_BYTES
#define RECORD XU_TRACE_RECORD_BYTES
#define KIND_SHIFT 6
#define STATUS_FLAG(name) (1U << XU_STATUS_FLAGS_##name)

enum {
  PHASE_START,
  PHASE_END,
};

_Static_assert(1000000UL % XU_TICKS_PER_S == 0, "whole us per tick");
_Static_assert(XU_TICKS_PER_S % 1000UL == 0, "whole ticks per ms");
_Static_assert(RECORD == sizeof(uint32_t), "trace records are 32 bits");
_Static_assert(BANK == 8 * RECORD, "sniff bank position uses three bits");

static void set_outputs(xu_engine_t *e, uint8_t outputs) {
  e->outputs = outputs;
  xu_hw_outputs(outputs);
}

void xu_engine_outputs(xu_engine_t *e, uint8_t outputs) {
  set_outputs(e, outputs);
}

static uint8_t timed_out(const xu_engine_t *e, uint32_t now) {
  return now - e->start >= e->limit;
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
  e->drop = 0;
  e->role = XU_ROLE_NONE;
  set_outputs(e, 0);
  xu_hw_fine_end();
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

void xu_engine_finish(xu_engine_t *e, uint8_t code) {
  if (code != XU_STATUS_OK || !xu_iec_op(e->cmd.op)) {
    e->role = XU_ROLE_NONE;
  }
  if (code != XU_STATUS_OK || e->cmd.op != XU_OPS_LINES_SET) {
    set_outputs(e, xu_role_lines(e->role));
  }
  xu_hw_fine_end();
  xu_status_pack(e->status, &e->cmd, code, e->flags, xu_hw_lines(), e->count,
                 e->detail);
  e->drop = e->out_left;
  e->state = XU_ENG_FLUSH;
}

static void finish(xu_engine_t *e, uint8_t code) { xu_engine_finish(e, code); }

void xu_engine_put_record(xu_engine_t *e, uint32_t record) {
  uint8_t bytes[RECORD];
  xu_put32(bytes, record);
  xu_hw_in_put(bytes, RECORD);
  e->bank_fill = (uint8_t)(e->bank_fill + RECORD);
  e->in_sent += RECORD;
  e->aux++;
}

static void run_echo(xu_engine_t *e, uint32_t now) {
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
  int16_t n = xu_hw_out_packet(e->packet);
  if (n < 0) {
    return;
  }
  uint32_t take = (uint32_t)n < e->out_left ? (uint32_t)n : e->out_left;
  e->out_left -= take;
  uint32_t room = e->cmd.in_len - e->in_sent;
  uint8_t m = (uint8_t)(take < room ? take : room);
  if (forward && m) {
    xu_hw_in_put(e->packet, m);
    xu_hw_in_commit();
    e->in_sent += m;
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
  xu_engine_put_record(e, (uint32_t)XU_TRACE_KIND_TIME << 30);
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
  xu_engine_put_record(e, ((uint32_t)XU_TRACE_KIND_END << 30) | e->mark);
  e->detail = e->aux;
  e->count = e->in_sent;
  finish(e, e->code);
}

static void run(xu_engine_t *e, uint32_t now) {
  switch (e->cmd.op) {
  case XU_OPS_ECHO:
    run_echo(e, now);
    return;
  case XU_OPS_SNIFF:
    run_sniff(e, now);
    return;
  default:
    if (xu_line_op(e->cmd.op)) {
      xu_line_run(e, now);
    } else if (xu_fast_op(e->cmd.op)) {
      xu_fast_run(e, now);
    } else {
      finish(e, XU_STATUS_NOT_SUPPORTED);
    }
    return;
  }
}

/* OUT data of a command that ended before taking it all: packets that are
 * not a command header are dropped, up to the bytes the command had left. */
static uint8_t dropped(xu_engine_t *e, uint8_t decoded, uint8_t n) {
  if (!e->drop) {
    return 0;
  }
  if (decoded == XU_STATUS_OK || n > e->drop) {
    e->drop = 0;
    return 0;
  }
  e->drop -= n;
  return 1;
}

static void start(xu_engine_t *e, uint32_t now) {
  int16_t n = xu_hw_out_packet(e->packet);
  if (n < 0) {
    return;
  }
  uint8_t decoded = xu_cmd_decode(e->packet, (uint8_t)n, &e->cmd);
  if (dropped(e, decoded, (uint8_t)n)) {
    return;
  }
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
  e->staged = 0;
  e->phase = PHASE_START;
  xu_hw_led(1);
  if (e->code == XU_STATUS_OK && xu_line_op(e->cmd.op)) {
    xu_line_start(e);
  } else {
    e->role = XU_ROLE_NONE;
    set_outputs(e, 0);
  }
  e->state = e->code == XU_STATUS_OK ? XU_ENG_RUN : XU_ENG_DISCARD;
}

static void discard(xu_engine_t *e, uint32_t now) {
  if (e->out_left) {
    int16_t n = xu_hw_out_packet(e->packet);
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
  e->role = XU_ROLE_NONE;
  set_outputs(e, 0);
  xu_hw_fine_end();
  e->state = XU_ENG_IDLE;
  e->drop = 0;
  xu_hw_led(0);
  return running;
}
