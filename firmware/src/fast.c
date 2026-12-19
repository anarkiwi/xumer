#include "fast.h"

#include "hw.h"

#define BANK XU_USB_BANK_BYTES
#define BURST XU_BUDGETS_BURST_BYTES
#define RETRACTED (1U << XU_STATUS_FLAGS_RETRACTED)

_Static_assert(BURST == 2 * BANK, "a burst fills both banks");
_Static_assert(XU_DRIVE_XB_BURST_BYTES == BURST, "drive and adapter bursts");

uint8_t xu_fast_op(uint8_t op) {
  return op == XU_OPS_XB_READ || op == XU_OPS_XB_WRITE ||
         op == XU_OPS_SRQ_READ || op == XU_OPS_SRQ_WRITE;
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

void xu_fast_run(xu_engine_t *e, uint32_t now) {
  if (e->cmd.op == XU_OPS_XB_READ || e->cmd.op == XU_OPS_SRQ_READ) {
    run_read(e, now);
  } else {
    run_write(e, now);
  }
}
