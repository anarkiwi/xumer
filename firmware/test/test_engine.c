#include <string.h>

#include "bus.h"
#include "check.h"
#include "engine.h"
#include "fake_hw.h"
#include "harness.h"
#include "xu_image.h"

#define FULL HARNESS_FULL
#define ATN XU_LINE(ATN)
#define CLK XU_LINE(CLK)
#define DATA XU_LINE(DATA)
#define RESET XU_LINE(RESET)
#define PROTOCOL HARNESS_PROTOCOL
#define TAG HARNESS_TAG

static void test_identify_gate(void) {
  uint8_t p[2] = {CLK, CLK};
  fake_reset();
  xu_engine_init(&engine, FULL);
  command(XU_OPS_LINES_SET, 0, p, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_NOT_IDENTIFIED);
  CHECK_EQ(fake.outputs, 0);
  xu_engine_identify(&engine, PROTOCOL + 1);
  command(XU_OPS_LINES_SET, 0, p, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_VERSION);
  xu_engine_identify(&engine, PROTOCOL + 0x100);
  command(XU_OPS_LINES_SET, 0, p, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_VERSION);
  xu_engine_identify(&engine, PROTOCOL);
  command(XU_OPS_LINES_SET, 0, p, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK_EQ(fake.outputs, CLK);
  CHECK_EQ(status()[0], 'X');
  CHECK_EQ(status()[1], 'S');
  CHECK_EQ(status()[2], XU_OPS_LINES_SET);
  CHECK_EQ(xu_get16(status() + 4), TAG);
  CHECK_EQ(status()[7], CLK);
}

static void echo(uint32_t n, uint32_t in_len) {
  uint8_t data[32];
  command(XU_OPS_ECHO, 0, 0, 0, n, in_len, 1000);
  for (uint32_t done = 0; done < n; done += 32) {
    uint8_t len = (uint8_t)(n - done < 32 ? n - done : 32);
    for (uint8_t i = 0; i < len; i++) {
      data[i] = (uint8_t)(done + i);
    }
    fake_send(data, len);
  }
}

static uint32_t in_bytes(unsigned first, unsigned last, uint8_t *ok) {
  uint32_t total = 0;
  *ok = 1;
  for (unsigned p = first; p < last; p++) {
    for (uint8_t i = 0; i < fake.in[p].len; i++) {
      *ok &= fake.in[p].data[i] == (uint8_t)(total + i);
    }
    total += fake.in[p].len;
  }
  return total;
}

static void test_echo(void) {
  static const uint32_t sizes[][3] = {
      /* out, in_len, IN packets before the status */
      {0, 0, 0},   {5, 5, 1},   {32, 32, 1}, {33, 33, 2},
      {64, 64, 2}, {64, 96, 3}, {0, 8, 1},   {70, 40, 2},
  };
  setup(FULL);
  for (unsigned k = 0; k < sizeof(sizes) / sizeof(sizes[0]); k++) {
    unsigned first = fake.in_count;
    uint8_t ok;
    echo(sizes[k][0], sizes[k][1]);
    CHECK(run(100));
    CHECK_EQ(fake.in_count - first - 1, sizes[k][2]);
    uint32_t moved = in_bytes(first, fake.in_count - 1, &ok);
    uint32_t want = sizes[k][0] < sizes[k][1] ? sizes[k][0] : sizes[k][1];
    CHECK_EQ(moved, want);
    CHECK(ok);
    CHECK_EQ(status()[3], XU_STATUS_OK);
    CHECK_EQ(count(), want);
  }
  /* OUT data that never arrives */
  command(XU_OPS_ECHO, 0, 0, 0, 40, 40, 1);
  fake_send((const uint8_t *)"0123456789abcdef0123456789abcdef", 32);
  CHECK(run(1000));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK_EQ(count(), 32);
  CHECK_EQ(fake.in[fake.in_count - 2].len, 0);
}

static void test_held_lines(void) {
  uint8_t all[2] = {XU_LINES_ALL, XU_LINES_ALL};
  uint8_t reply[8];
  uint8_t lines[2];
  setup(FULL);
  command(XU_OPS_LINES_SET, 0, all, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(detail(), XU_LINES_ALL);
  xu_engine_lines(&engine, lines);
  CHECK_EQ(lines[1], XU_LINES_ALL);
  /* lines_set changes only the masked lines */
  uint8_t some[2] = {CLK | DATA, DATA};
  command(XU_OPS_LINES_SET, 0, some, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(fake.outputs, XU_LINES_ALL & ~CLK);
  /* idle abort still releases what lines_set left asserted */
  CHECK_EQ(xu_engine_abort(&engine, reply), 0);
  CHECK_EQ(reply[3], 0);
  CHECK_EQ(xu_get16(reply), 0);
  CHECK_EQ(fake.outputs, 0);
  /* every other command starts by releasing them */
  command(XU_OPS_LINES_SET, 0, all, 2, 0, 0, 100);
  CHECK(run(10));
  echo(0, 0);
  CHECK(run(10));
  CHECK_EQ(fake.outputs, 0);
  /* a request answered with bad_request releases them too */
  command(XU_OPS_LINES_SET, 0, all, 2, 0, 0, 100);
  CHECK(run(10));
  command(XU_OPS_LINES_SET, 0, all, 1, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BAD_REQUEST);
  CHECK_EQ(fake.outputs, 0);
  command(XU_OPS_LINES_SET, 0, all, 2, 0, 0, 100);
  CHECK(run(10));
  xu_engine_session_reset(&engine);
  CHECK_EQ(fake.outputs, 0);
  CHECK_EQ(fake.led, 0);
}

static void test_lines_wait(void) {
  uint8_t want_clk[2] = {CLK, CLK};
  uint8_t reply[8];
  setup(FULL);
  fake.lines = CLK;
  command(XU_OPS_LINES_WAIT, 0, want_clk, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  fake.lines = 0;
  command(XU_OPS_LINES_WAIT, 0, want_clk, 2, 0, 0, 2);
  CHECK(run(10000));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK(detail() >= 2000);
  CHECK_EQ(fake.outputs, 0);
  /* abort while waiting */
  command(XU_OPS_LINES_WAIT, 0, want_clk, 2, 0, 0, 60000);
  CHECK_EQ(run(50), 0);
  CHECK(fake.led);
  CHECK_EQ(xu_engine_abort(&engine, reply), 1);
  CHECK_EQ(xu_get16(reply), TAG);
  CHECK_EQ(reply[2], XU_OPS_LINES_WAIT);
  CHECK_EQ(reply[3], 1);
  CHECK_EQ(fake.led, 0);
  unsigned before = fake.in_count;
  CHECK_EQ(run(50), 0);
  CHECK_EQ(fake.in_count, before);
  /* a change during the wait ends it with the time waited */
  command(XU_OPS_LINES_WAIT, 0, want_clk, 2, 0, 0, 100);
  CHECK_EQ(run(25), 0);
  fake.lines = CLK;
  CHECK(run(5));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK(detail() >= 25 * XU_US_PER_TICK);
}

/* A lines_wait for CLK and DATA released, with both held by the drives and
 * released at release_ms (0: never): (status, detail). */
static uint8_t released_wait(uint32_t timeout_ms, uint32_t release_ms,
                             uint32_t *waited) {
  static const uint8_t released[2] = {CLK | DATA, 0};
  setup(FULL);
  fake.lines = CLK | DATA;
  fake.change_at = fake.clock + (uint64_t)release_ms * 1000 * XU_CLOCKS_PER_US;
  if (!release_ms) {
    fake.change_at = 0;
  }
  fake.change_lines = 0;
  command(XU_OPS_LINES_WAIT, 0, released, 2, 0, 0, timeout_ms);
  uint32_t end = (timeout_ms + 10) * (1000 / XU_US_PER_TICK);
  CHECK(run_timed(end));
  *waited = detail();
  return status()[3];
}

/* Elapsed time must survive fine timer wraps on both release and timeout. */
static void test_long_lines_wait(void) {
  static const uint32_t timeouts[] = {
      1,     2,      1000,   4097,   29917,
      65536, 268435, 268436, 600000, XU_USB_TIMEOUT_MAX_MS};
  uint32_t waited = 0;
  CHECK_EQ(released_wait(29917, 1030, &waited), XU_STATUS_OK);
  CHECK(waited >= 1030000 && waited < 1031000);
  for (unsigned i = 0; i < sizeof(timeouts) / sizeof(timeouts[0]); i++) {
    uint32_t ms = timeouts[i];
    CHECK_EQ(released_wait(ms, 0, &waited), XU_STATUS_TIMEOUT);
    CHECK(waited >= ms * 1000 && waited < ms * 1000 + 2000);
    if (ms > 2) {
      CHECK_EQ(released_wait(ms, ms / 2, &waited), XU_STATUS_OK);
      CHECK(waited >= ms / 2 * 1000 && waited < ms / 2 * 1000 + 1000);
    }
  }
}

/* The USB service gap puts the CLK deadline inside a wait slice. */
static void test_boot_clk_deadline(void) {
  const uint8_t released[] = {CLK, 0};
  const uint32_t deadline = 500000UL * XU_CLOCKS_PER_US;
  const uint32_t service = 500 * XU_CLOCKS_PER_US;
  for (int offset = -1; offset <= 1; ++offset) {
    setup(FULL);
    fake.fine_setup_ticks = 1;
    fake.lines = CLK | DATA;
    fake.change_lines = DATA;
    fake.change_at = deadline + offset * (int)XU_CLOCKS_PER_US;
    command(XU_OPS_LINES_WAIT, 0, released, sizeof released, 0, 0, 500);
    CHECK_EQ(run_timed(2), 0);
    fake.clock += service;
    fake.fine += service;
    now = engine.mark + xu_hw_fine_ticks();
    CHECK(run_timed(510));
    CHECK_EQ(status()[3], offset < 0 ? XU_STATUS_OK : XU_STATUS_TIMEOUT);
    CHECK_EQ(detail() + fake.fine_setup_ticks * XU_US_PER_TICK,
             offset < 0 ? 499999 : 500000);
    CHECK_EQ(fake.outputs, 0);
  }
}

static void test_release_time(void) {
  uint8_t p[3] = {XU_LINES_SRQ, 100, 0};
  setup(FULL);
  fake.release_polls = 2;
  command(XU_OPS_RELEASE_TIME, 0, p, 3, 0, 0, 100);
  CHECK_EQ(run(2), 0);
  CHECK_EQ(fake.outputs, XU_LINE(SRQ));
  CHECK(run(100));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK_EQ(detail(), 2 * XU_BUDGETS_POLL_CLOCKS);
  CHECK_EQ(fake.release_line, XU_LINES_SRQ);
  CHECK_EQ(fake.outputs, 0);
  fake.release_polls = 0;
  command(XU_OPS_RELEASE_TIME, 0, p, 3, 0, 0, 100);
  CHECK(run(100));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK(detail() * 1UL >= XU_RELEASE_MAX_CLOCKS);
  /* a hold longer than the command's timeout */
  uint8_t long_hold[3] = {XU_LINES_CLK, 0xFF, 0xFF};
  command(XU_OPS_RELEASE_TIME, 0, long_hold, 3, 0, 0, 1);
  CHECK(run(1000));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK_EQ(fake.outputs, 0);
  uint8_t bad[3] = {5, 0, 0};
  command(XU_OPS_RELEASE_TIME, 0, bad, 3, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BAD_REQUEST);
}

static void test_bus_reset(void) {
  uint8_t p[4] = {10, 0, 50, 0};
  setup(FULL);
  fake.lines = RESET;
  command(XU_OPS_BUS_RESET, 0, p, 4, 0, 0, 1000);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BUS_BUSY);
  CHECK_EQ(fake.outputs, 0);
  /* each poll holds or settles for at most one wait slice of fine time */
  fake.lines = CLK | DATA;
  command(XU_OPS_BUS_RESET, 0, p, 4, 0, 0, 1000);
  CHECK_EQ(run(5), 0);
  CHECK_EQ(fake.outputs, RESET);
  CHECK(fake.fine >= 3 * XU_CLOCKS_PER_US * 1000UL);
  CHECK_EQ(run(20), 0);
  CHECK_EQ(fake.outputs, 0);
  fake.lines = 0;
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK(detail() >= 10 && detail() <= 16);
  fake.lines = CLK;
  command(XU_OPS_BUS_RESET, 0, p, 4, 0, 0, 1000);
  CHECK(run(100));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK_EQ(detail(), 50);
  uint8_t no_settle[4] = {1, 0, 0, 0};
  command(XU_OPS_BUS_RESET, 0, no_settle, 4, 0, 0, 1000);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK_EQ(detail(), 0);
  uint8_t long_hold[4] = {0xFF, 0xFF, 0, 0};
  command(XU_OPS_BUS_RESET, 0, long_hold, 4, 0, 0, 5);
  CHECK(run(10 * XU_TICKS_PER_MS));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK_EQ(fake.outputs, 0);
}

static uint32_t record(unsigned packet, unsigned index) {
  return xu_get32(fake.in[packet].data + 4 * index);
}

static void sniff(uint32_t ms, uint32_t in_len, uint32_t timeout) {
  uint8_t p[4];
  xu_put32(p, ms);
  command(XU_OPS_SNIFF, 0, p, 4, 0, in_len, timeout);
}

static unsigned records_in(unsigned first, unsigned last) {
  unsigned n = 0;
  for (unsigned i = first; i < last; i++) {
    n += fake.in[i].len / 4u;
  }
  return n;
}

static void test_sniff(void) {
  setup(FULL);
  /* TIME records precede the duration END record. */
  sniff(10, 4096, 1000);
  CHECK(run(10));
  CHECK_EQ(fake.in_count, 2);
  CHECK_EQ(fake.in[0].len, 16);
  CHECK_EQ(record(0, 0), 1UL << 30);
  CHECK_EQ(record(0, 1), (1UL << 30) | 1);
  CHECK_EQ(record(0, 3), (3UL << 30) | XU_TRACE_END_DURATION);
  CHECK_EQ(status()[3], XU_STATUS_OK);
  CHECK_EQ(detail(), 4);
  CHECK_EQ(count(), 16);
  /* done: in_len reached, END in the last slot; exactly in_len, no ZLP */
  fake_reset();
  fake.event_count = 20;
  memset(fake.events, FAKE_EDGE, sizeof(fake.events));
  fake.edge_lines = CLK;
  sniff(1000, 64, 1000);
  CHECK(run(10));
  CHECK_EQ(fake.in_count, 3);
  CHECK_EQ(fake.in[0].len, 32);
  CHECK_EQ(fake.in[1].len, 32);
  CHECK_EQ(record(1, 7), 3UL << 30 | XU_TRACE_END_DONE);
  CHECK_EQ(record(0, 1) >> 16 & 0x1F, CLK);
  CHECK_EQ(detail(), 16);
  /* a full last bank before END ends with END alone, then a short packet */
  fake_reset();
  fake.event_count = 7;
  memset(fake.events, FAKE_EDGE, sizeof(fake.events));
  sniff(20, 4096, 1000);
  CHECK(run(10));
  CHECK_EQ(records_in(0, fake.in_count - 1), 1 + 7 + 4 + 1);
  CHECK_EQ(fake.in[fake.in_count - 2].len % 32 != 0, 1);
  /* a multiple of 32 below in_len ends with a zero-length packet */
  fake_reset();
  fake.event_count = 4;
  memset(fake.events, FAKE_EDGE, sizeof(fake.events));
  sniff(10, 4096, 1000);
  CHECK(run(10));
  CHECK_EQ(fake.in[0].len, 32);
  CHECK_EQ(fake.in[1].len, 0);
  /* overrun: the host stops reading; END follows once a bank frees */
  fake_reset();
  fake.host_reads = 0;
  fake.event_count = 30;
  memset(fake.events, FAKE_EDGE, sizeof(fake.events));
  sniff(1000, 4096, 1000);
  CHECK_EQ(run(50), 0);
  fake.host_reads = 1;
  CHECK(run(10));
  CHECK_EQ(record(fake.in_count - 2, 0), 3UL << 30 | XU_TRACE_END_OVERRUN);
  CHECK(status()[6] & (1 << XU_STATUS_FLAGS_TRACE_OVERRUN));
  CHECK_EQ(detail(), 1 + 15 + 1);
  /* a timeout shorter than the duration ends it early */
  fake_reset();
  sniff(1000, 4096, 5);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
  CHECK_EQ(record(0, 2), (3UL << 30) | XU_TRACE_END_DURATION);
  /* params */
  sniff(0, 4096, 1000);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BAD_REQUEST);
  sniff(XU_TRACE_SNIFF_DURATION_MAX_MS + 1, 4096, 1000);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BAD_REQUEST);
  sniff(10, 8, 1000);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_BAD_REQUEST);
  /* the host never takes the first bank */
  fake_reset();
  fake.bank_len = 32;
  sniff(10, 4096, 1);
  CHECK_EQ(run(1000), 0);
  CHECK_EQ(engine.state, XU_ENG_ZLP);
  CHECK_EQ(fake.in_count, 0);
}

static void test_sniff_codes(void) {
  CHECK_EQ(xu_sniff_bank_code(4), 0xE0);
  CHECK_EQ(xu_sniff_bank_code(32), 0);
  CHECK_EQ(xu_sniff_bank_fill(0xE0), 4);
  CHECK_EQ(xu_sniff_bank_fill(0x00), 32);
  CHECK_EQ(xu_sniff_bank_fill(0x20), 28);
  CHECK_EQ(xu_sniff_wraps(1), 1);
  CHECK_EQ(xu_sniff_wraps(10000), 2442);
  CHECK_EQ(xu_sniff_wraps(XU_TRACE_SNIFF_DURATION_MAX_MS), 146485);
}

static void test_unsupported(void) {
  uint8_t p[32] = {CLK, CLK};
  setup((uint32_t)XU_CAPS_MINIMAL_IMAGE_MASK);
  command(XU_OPS_LINES_SET, 0, p, 2, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_NOT_SUPPORTED);
  CHECK_EQ(fake.outputs, 0);
  setup(FULL & ~(uint32_t)(XU_CAP(XB) | XU_CAP(SRQ)));
  command(XU_OPS_ECHO, 0x80, p, 0, 0, 0, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_NOT_SUPPORTED);
  command(XU_OPS_FAST_CLOSE, 0, p, 0, 0, 4, 100);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_NOT_SUPPORTED);
  CHECK_EQ(fake.in[fake.in_count - 2].len, 0);
  /* a rejected command's OUT data is discarded before its status */
  command(XU_OPS_XB_WRITE, 0, p, 0, 40, 0, 100);
  CHECK_EQ(run(10), 0);
  fake_send(p, 32);
  CHECK_EQ(run(10), 0);
  fake_send(p, 8);
  CHECK(run(10));
  CHECK_EQ(status()[3], XU_STATUS_NOT_SUPPORTED);
  command(XU_OPS_XB_WRITE, 0, p, 0, 40, 0, 1);
  CHECK(run(1000));
  CHECK_EQ(status()[3], XU_STATUS_TIMEOUT);
}

void test_engine(void) {
  test_identify_gate();
  test_echo();
  test_held_lines();
  test_lines_wait();
  test_long_lines_wait();
  test_boot_clk_deadline();
  test_release_time();
  test_bus_reset();
  test_sniff();
  test_sniff_codes();
  test_unsupported();
}
