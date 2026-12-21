#include <string.h>

#include "bus.h"
#include "check.h"
#include "fake_hw.h"
#include "harness.h"

#define ATN XU_LINE(ATN)
#define CLK XU_LINE(CLK)
#define DATA XU_LINE(DATA)
#define RESET XU_LINE(RESET)
#define TRACE (1U << XU_FLAGS_TRACE)
#define EOI_LAST (1U << XU_FLAGS_EOI_LAST)
#define DEV 8
#define POLLS 2000

static uint8_t op_status(void) { return status()[3]; }

static uint8_t flags(void) { return status()[6]; }

static void iec(uint8_t op, uint8_t a, uint8_t b) {
  uint8_t p[2] = {a, b};
  uint8_t plen = op == XU_OPS_IEC_UNLISTEN || op == XU_OPS_IEC_UNTALK ? 0 : 2;
  command(op, 0, p, plen, 0, 0, 1000);
  CHECK(run(POLLS));
}

static void send(uint8_t op, uint8_t fl, const uint8_t *p, uint8_t plen,
                 const uint8_t *data, uint32_t n) {
  command(op, fl, p, plen, n, 0, 1000);
  for (uint32_t i = 0; i < n; i += 32) {
    fake_send(data + i, (uint8_t)(n - i < 32 ? n - i : 32));
  }
  CHECK(run(POLLS));
}

static uint32_t received(uint8_t *buf, unsigned first) {
  uint32_t n = 0;
  for (unsigned p = first; p < fake.in_count - 1; p++) {
    memcpy(buf + n, fake.in[p].data, fake.in[p].len);
    n += fake.in[p].len;
  }
  return n;
}

static void test_listen_write(void) {
  static const uint8_t bytes[] = "HELLO, DRIVE";
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(fake.dev.listening);
  CHECK_EQ(fake.dev.n_rx, 2);
  CHECK_EQ(fake.dev.rx[0], XU_IEC_LISTEN + DEV);
  CHECK_EQ(fake.dev.rx[1], XU_IEC_SECOND + 2);
  CHECK(fake.dev.rx_atn[1]);
  /* the adapter stays talker between commands */
  CHECK_EQ(fake.outputs, CLK);
  send(XU_OPS_IEC_WRITE, EOI_LAST, 0, 0, bytes, sizeof(bytes) - 1);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), sizeof(bytes) - 1);
  CHECK_EQ(fake.dev.n_rx, 2 + sizeof(bytes) - 1);
  CHECK(memcmp(fake.dev.rx + 2, bytes, sizeof(bytes) - 1) == 0);
  CHECK(!fake.dev.rx_atn[2]);
  CHECK(!fake.dev.rx_eoi[2]);
  CHECK(fake.dev.rx_eoi[fake.dev.n_rx - 1]);
  CHECK_EQ(fake.outputs, CLK);
  iec(XU_OPS_IEC_UNLISTEN, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(!fake.dev.listening);
  CHECK_EQ(fake.dev.rx[fake.dev.n_rx - 1], XU_IEC_UNLISTEN);
  CHECK_EQ(fake.outputs, CLK);
}

static void test_write_without_eoi(void) {
  static const uint8_t bytes[40] = {1, 2, 3};
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  fake.dev.holdoff_us = 1500;
  iec(XU_OPS_IEC_LISTEN, DEV, 0xFF);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.n_rx, 1);
  send(XU_OPS_IEC_WRITE, 0, 0, 0, bytes, sizeof(bytes));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), sizeof(bytes));
  CHECK(!fake.dev.rx_eoi[fake.dev.n_rx - 1]);
  /* a listener that never acknowledges the frame */
  fake.dev.no_frame_ack = 1;
  send(XU_OPS_IEC_WRITE, 0, 0, 0, bytes, 2);
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  CHECK_EQ(count(), 0);
  CHECK_EQ(fake.outputs, 0);
}

static void test_talk_read(void) {
  static const uint8_t bytes[] = "00, OK,00,00\r";
  uint8_t buf[64];
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, sizeof(bytes) - 1);
  iec(XU_OPS_IEC_TALK, DEV, 15);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(fake.dev.talking);
  CHECK_EQ(fake.outputs, DATA);
  unsigned first = fake.in_count;
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), sizeof(bytes) - 1);
  CHECK(flags() & (1U << XU_STATUS_FLAGS_EOI));
  CHECK_EQ(received(buf, first), sizeof(bytes) - 1);
  CHECK(memcmp(buf, bytes, sizeof(bytes) - 1) == 0);
  CHECK_EQ(fake.outputs, DATA);
  iec(XU_OPS_IEC_UNTALK, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(!fake.dev.talking);
  CHECK_EQ(fake.outputs, CLK);
}

static void test_read_limit(void) {
  static const uint8_t bytes[] = "0123456789";
  uint8_t buf[64];
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, sizeof(bytes) - 1);
  iec(XU_OPS_IEC_TALK, DEV, 0);
  unsigned first = fake.in_count;
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 4, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 4);
  CHECK(!(flags() & (1U << XU_STATUS_FLAGS_EOI)));
  CHECK_EQ(received(buf, first), 4);
  first = fake.in_count;
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(count(), 6);
  CHECK_EQ(received(buf, first), 6);
  CHECK(memcmp(buf, bytes + 4, 6) == 0);
  /* the talker stops mid-byte */
  fake_device(DEV, bytes, sizeof(bytes) - 1);
  iec(XU_OPS_IEC_TALK, DEV, 0);
  fake.dev.stall_bits = 1;
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  CHECK_EQ(fake.outputs, 0);
  /* a talker that never answers keeps the read waiting to its timeout */
  fake_device(DEV, bytes, 0);
  iec(XU_OPS_IEC_TALK, DEV, 0);
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 5);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(fake.outputs, 0);
}

static void test_open_close(void) {
  static const uint8_t name[] = "$";
  uint8_t p[2] = {DEV, 0};
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  send(XU_OPS_IEC_OPEN, 0, p, 2, name, 1);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.n_rx, 4);
  CHECK_EQ(fake.dev.rx[1], XU_IEC_OPEN);
  CHECK_EQ(fake.dev.rx[2], '$');
  CHECK(fake.dev.rx_eoi[2]);
  CHECK_EQ(fake.dev.rx[3], XU_IEC_UNLISTEN);
  CHECK_EQ(count(), 1);
  CHECK_EQ(fake.outputs, CLK);
  iec(XU_OPS_IEC_CLOSE, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.rx[5], XU_IEC_CLOSE);
  CHECK_EQ(fake.dev.rx[6], XU_IEC_UNLISTEN);
}

static void test_atn(void) {
  uint8_t bytes[2] = {XU_IEC_LISTEN + DEV, XU_IEC_SECOND + 3};
  uint8_t after = 0;
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  send(XU_OPS_IEC_ATN, 0, &after, 1, bytes, 2);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 2);
  CHECK(fake.dev.listening);
  CHECK_EQ(fake.outputs, CLK);
  bytes[0] = XU_IEC_UNLISTEN;
  after = 2;
  send(XU_OPS_IEC_ATN, 0, &after, 1, bytes, 1);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.outputs, CLK);
}

static void test_failures(void) {
  setup(HARNESS_FULL);
  iec(XU_OPS_IEC_LISTEN, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_NO_DEVICE);
  CHECK_EQ(fake.outputs, 0);
  fake.lines = ATN | RESET;
  iec(XU_OPS_IEC_LISTEN, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_BUS_BUSY);
  CHECK(fake.fine >= XU_CLOCKS_PER_US * 2000UL);
  CHECK_EQ(fake.outputs, 0);
  /* one of the two asserted is not busy */
  fake.lines = RESET;
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_NO_DEVICE);
  fake.lines = 0;
  /* a device that answers ATN but never turns the bus around */
  fake_device(DEV, (const uint8_t *)"X", 1);
  fake.dev.no_turnaround = 1;
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_NO_DEVICE);
  CHECK_EQ(fake.outputs, 0);
  /* a listener that holds off past the command timeout */
  fake_device(DEV, 0, 0);
  fake.dev.holdoff_us = 10000000;
  uint8_t p[2] = {DEV, 0};
  command(XU_OPS_IEC_LISTEN, 0, p, 2, 0, 0, 3);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(fake.outputs, 0);
  /* abort mid-command releases the bus */
  fake_device(DEV, 0, 0);
  fake.dev.holdoff_us = 10000000;
  command(XU_OPS_IEC_LISTEN, 0, p, 2, 0, 0, 1000);
  CHECK_EQ(run(3), 0);
  uint8_t reply[8];
  CHECK_EQ(xu_engine_abort(&engine, reply), 1);
  CHECK_EQ(fake.outputs, 0);
}

static uint32_t rec(unsigned packet, unsigned i) {
  return xu_get32(fake.in[packet].data + 4 * i);
}

static unsigned records(unsigned first, uint32_t *out, unsigned max) {
  unsigned n = 0;
  for (unsigned p = first; p < fake.in_count - 1; p++) {
    for (unsigned i = 0; i < fake.in[p].len / 4 && n < max; i++) {
      out[n++] = rec(p, i);
    }
  }
  return n;
}

#define KIND_OF(r) ((r) >> 30)

static void test_status_address(void) {
  uint8_t p[] = {8, 15};
  const uint32_t ms = 30000;
  for (unsigned held = 0; held <= 1; held++) {
    for (unsigned active = 0; active <= 1; active++) {
      setup(HARNESS_FULL);
      fake.lines = held ? DATA : 0;
      command(XU_OPS_IEC_TALK, active ? TRACE : 0, p, sizeof p, 0,
              active ? 65536UL : 0, ms);
      unsigned polls = run_timed(ms * 2);
      CHECK(polls);
      if (!polls) {
        return;
      }
      CHECK_EQ(op_status(), held ? XU_STATUS_TIMEOUT : XU_STATUS_NO_DEVICE);
      CHECK_EQ(fake.outputs, 0);
      if (active) {
        uint32_t r[FAKE_PACKETS * XU_USB_BANK_BYTES / XU_TRACE_RECORD_BYTES];
        unsigned n = records(0, r, sizeof r / sizeof *r);
        CHECK_EQ(engine.in_sent, n * sizeof *r);
        CHECK(n >= 3);
        if (n < 3) {
          return;
        }
        CHECK_EQ(KIND_OF(r[n - 1]), XU_TRACE_KIND_END);
        unsigned times = 0;
        for (unsigned i = 0; i < n; i++) {
          if (KIND_OF(r[i]) == XU_TRACE_KIND_TIME) {
            CHECK_EQ(r[i] & 0x3FFFFFFF, times);
            times++;
          }
        }
        CHECK_EQ(times, held ? 1 + (ms * 1000UL * XU_CLOCKS_PER_US >> 16) : 1);
      }
    }
  }
}

static void test_traced(void) {
  static const uint8_t bytes[] = "AB";
  uint32_t r[512];
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, 2);
  uint8_t p[2] = {DEV, 15};
  unsigned first = fake.in_count;
  command(XU_OPS_IEC_TALK, TRACE, p, 2, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  unsigned n = records(first, r, 512);
  CHECK(n > 4);
  CHECK_EQ(KIND_OF(r[0]), XU_TRACE_KIND_TIME);
  CHECK_EQ(r[0] & 0x3FFFFFFF, 0);
  CHECK_EQ(KIND_OF(r[n - 1]), XU_TRACE_KIND_END);
  CHECK_EQ(r[n - 1] & 0xFF, XU_TRACE_END_DONE);
  unsigned data = 0;
  for (unsigned i = 0; i < n; i++) {
    if (KIND_OF(r[i]) == XU_TRACE_KIND_DATA) {
      CHECK(r[i] & (1UL << 10));
      data++;
    }
  }
  CHECK_EQ(data, 2);
  /* a traced read: DATA records carry the bytes and the EOI */
  first = fake.in_count;
  command(XU_OPS_IEC_READ, TRACE, 0, 0, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 2);
  n = records(first, r, 512);
  unsigned got = 0;
  for (unsigned i = 0; i < n; i++) {
    if (KIND_OF(r[i]) == XU_TRACE_KIND_DATA) {
      CHECK(r[i] & (1UL << 8));
      CHECK_EQ(r[i] & 0xFF, bytes[got]);
      CHECK_EQ((r[i] >> 9) & 1, got == 1);
      got++;
    }
  }
  CHECK_EQ(got, 2);
  /* a record budget too small for the command ends the trace with overrun */
  iec(XU_OPS_IEC_UNTALK, 0, 0);
  fake_device(DEV, 0, 0);
  first = fake.in_count;
  command(XU_OPS_IEC_LISTEN, TRACE, p, 2, 0, 16, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(flags() & (1U << XU_STATUS_FLAGS_TRACE_OVERRUN));
  n = records(first, r, 512);
  CHECK_EQ(n, 4);
  CHECK_EQ(KIND_OF(r[3]), XU_TRACE_KIND_END);
  CHECK_EQ(r[3] & 0xFF, XU_TRACE_END_OVERRUN);
  /* a traced write with OUT data and records together */
  first = fake.in_count;
  command(XU_OPS_IEC_WRITE, TRACE | EOI_LAST, 0, 0, 2, 2048, 1000);
  fake_send(bytes, 2);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 2);
  CHECK(fake.dev.rx_eoi[fake.dev.n_rx - 1]);
  /* lost wait edges mark the trace overrun */
  fake.wait_lost = 1;
  command(XU_OPS_IEC_UNLISTEN, TRACE, p, 0, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK(flags() & (1U << XU_STATUS_FLAGS_TRACE_OVERRUN));
  fake.wait_lost = 0;
}

static void test_trace_end_waits(void) {
  uint8_t p[2] = {CLK, CLK};
  setup(HARNESS_FULL);
  fake.host_reads = 0;
  fake.busy = 2;
  command(XU_OPS_LINES_SET, TRACE, p, 2, 0, 64, 2);
  CHECK_EQ(run(POLLS), 0);
  fake.host_reads = 1;
  fake.busy = 0;
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  command(XU_OPS_LINES_SET, TRACE, p, 2, 0, 64, 100);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
}

static void test_line_ops(void) {
  uint8_t all[2] = {CLK | DATA, CLK | DATA};
  uint8_t never[2] = {CLK, DATA};
  setup(HARNESS_FULL);
  /* a value outside the mask never matches: the wait runs to its timeout */
  command(XU_OPS_LINES_WAIT, 0, never, 2, 0, 0, 3);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  /* an IEC op starts by dropping raw outputs lines_set held */
  command(XU_OPS_LINES_SET, 0, all, 2, 0, 0, 100);
  CHECK(run(POLLS));
  CHECK_EQ(fake.outputs, CLK | DATA);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.outputs, CLK);
}

/* After an ATN phase the adapter holds CLK as talker. */
static void talker_at_rest(void) {
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 15);
  iec(XU_OPS_IEC_UNLISTEN, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(engine.role, XU_ROLE_TALKER);
  CHECK_EQ(fake.outputs, CLK);
  fake.read_outputs = 0;
}

static void test_ops_release_clk_first(void) {
  static const struct {
    uint8_t op;
    uint8_t flags;
    uint8_t params[4];
    uint8_t plen;
    uint32_t in_len;
    uint8_t code;
  } ops[] = {
      {XU_OPS_LINES_WAIT, 0, {CLK, CLK}, 2, 0, XU_STATUS_TIMEOUT},
      {XU_OPS_LINES_SET, 0, {0, 0}, 2, 0, XU_STATUS_OK},
      {XU_OPS_RELEASE_TIME, 0, {XU_LINES_ATN, 10, 0}, 3, 0, XU_STATUS_OK},
      {XU_OPS_FAST_OPEN, 0, {0}, 0, 0, XU_STATUS_TIMEOUT},
      {XU_OPS_FAST_CLOSE, 0, {0}, 0, 0, XU_STATUS_TIMEOUT},
      {XU_OPS_XB_READ, 0, {0}, 0, 8, XU_STATUS_OK},
      {XU_OPS_SRQ_READ, 0, {0}, 0, 8, XU_STATUS_OK},
      {XU_OPS_SNIFF, 0, {1, 0, 0, 0}, 4, 256, XU_STATUS_OK},
      {XU_OPS_ECHO, 0, {0}, 0, 0, XU_STATUS_OK},
  };
  for (unsigned i = 0; i < sizeof(ops) / sizeof(ops[0]); i++) {
    talker_at_rest();
    fake.drive.present = 1;
    fake.release_polls = 2;
    command(ops[i].op, ops[i].flags, ops[i].params, ops[i].plen, 0,
            ops[i].in_len, 5);
    CHECK(run(POLLS));
    CHECK_EQ(op_status(), ops[i].code);
    CHECK_EQ(fake.read_outputs & (CLK | DATA), 0);
    CHECK_EQ(fake.outputs, 0);
    CHECK_EQ(engine.role, XU_ROLE_NONE);
  }
  /* a lines_wait for a drive's CLK is met by the drive, not the adapter */
  talker_at_rest();
  uint8_t drive_clk[2] = {CLK, CLK};
  fake.lines = CLK;
  command(XU_OPS_LINES_WAIT, 0, drive_clk, 2, 0, 0, 5);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  fake.lines = 0;
  /* bus_reset releases everything */
  talker_at_rest();
  uint8_t reset[4] = {10, 0, 0, 0};
  command(XU_OPS_BUS_RESET, 0, reset, 4, 0, 0, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(fake.outputs, 0);
  CHECK_EQ(engine.role, XU_ROLE_NONE);
  /* the next ATN phase starts from the held CLK */
  talker_at_rest();
  iec(XU_OPS_IEC_TALK, DEV, 15);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.outputs, DATA);
}

static void test_role_release(void) {
  uint8_t clk_only[2] = {CLK, CLK};
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  CHECK_EQ(engine.role, XU_ROLE_TALKER);
  CHECK_EQ(fake.outputs, CLK);
  /* a non-IEC command releases the role */
  command(XU_OPS_ECHO, 0, 0, 0, 0, 0, 100);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(engine.role, XU_ROLE_NONE);
  CHECK_EQ(fake.outputs, 0);
  iec(XU_OPS_IEC_TALK, DEV, 15);
  CHECK_EQ(engine.role, XU_ROLE_LISTENER);
  CHECK_EQ(fake.outputs, DATA);
  /* lines_set does not inherit the listener's DATA outside its mask */
  command(XU_OPS_LINES_SET, 0, clk_only, 2, 0, 0, 100);
  CHECK(run(POLLS));
  CHECK_EQ(engine.role, XU_ROLE_NONE);
  CHECK_EQ(fake.outputs, CLK);
  /* an error status from an IEC op releases the role it took */
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  CHECK_EQ(engine.role, XU_ROLE_TALKER);
  fake.dev.no_frame_ack = 1;
  send(XU_OPS_IEC_WRITE, 0, 0, 0, (const uint8_t *)"AB", 2);
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  CHECK_EQ(engine.role, XU_ROLE_NONE);
  CHECK_EQ(fake.outputs, 0);
}

/* One drive on the bus: it frame-acks a TALK or LISTEN for another device
 * and then ignores the bus until ATN is released, so the secondary address
 * finds no listener. */
static void test_other_device_absent(void) {
  setup(HARNESS_FULL);
  fake_device(DEV, (const uint8_t *)"X", 1);
  iec(XU_OPS_IEC_TALK, DEV + 1, 15);
  CHECK_EQ(op_status(), XU_STATUS_NO_DEVICE);
  CHECK_EQ(fake.outputs, 0);
  CHECK_EQ(fake.dev.n_rx, 1);
  CHECK_EQ(fake.dev.rx[0], XU_IEC_TALK + DEV + 1);
  iec(XU_OPS_IEC_LISTEN, DEV + 1, 15);
  CHECK_EQ(op_status(), XU_STATUS_NO_DEVICE);
  CHECK_EQ(fake.outputs, 0);
  iec(XU_OPS_IEC_TALK, DEV, 15);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(fake.dev.talking);
}

/* A talker that releases CLK after the turnaround and then never sends:
 * the listener takes EOI, acknowledges it, and the talker stays silent. */
static void test_silent_talker(void) {
  static const uint8_t bytes[] = "0";
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, 1);
  fake.dev.silent_talker = 1;
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  CHECK_EQ(count(), 0);
  CHECK(!(flags() & (1U << XU_STATUS_FLAGS_EOI)));
  CHECK_EQ(fake.outputs, 0);
  CHECK_EQ(engine.role, XU_ROLE_NONE);
  fake.dev.silent_talker = 0;
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 1);
}

/* A talker that holds CLK and never becomes ready to send: every poll of the
 * read returns within one wait slice, and the read ends at its timeout. */
static void test_held_clk_read_bound(void) {
  const uint32_t timeout_ms = 5000;
  const uint32_t slice = 1000UL * XU_CLOCKS_PER_US;
  const uint32_t limit =
      XU_IEC_TALKER_READY_WAIT_MAX_MS * 1000UL * XU_CLOCKS_PER_US;
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 0x1FF, timeout_ms);
  CHECK_EQ(run(1), 0);
  uint32_t base = now;
  uint32_t fine0 = fake.fine;
  uint32_t worst = 0;
  uint32_t taken = 0;
  for (;;) {
    uint32_t before = fake.fine;
    now = base + (fake.fine - fine0) / XU_TIMER_DIVIDER;
    if (xu_engine_poll(&engine, now)) {
      break;
    }
    uint32_t poll = fake.fine - before;
    worst = poll > worst ? poll : worst;
    if (++taken > 2 * timeout_ms) {
      CHECK(0);
      return;
    }
  }
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(count(), 0);
  CHECK(worst <=
        slice + (XU_IEC_FRAME_TO_ATN_RELEASE_US + 2) * XU_CLOCKS_PER_US);
  CHECK(fake.fine - fine0 >= limit - slice);
  CHECK(fake.fine - fine0 <= limit + 2 * slice);
  CHECK_EQ(fake.outputs, 0);
}

static void check_holds(void) {
  CHECK_EQ(fake.sends, fake.dev.n_rx);
  CHECK_EQ(fake.dev.holds, 8 * fake.dev.n_rx);
  CHECK(fake.dev.hold_min >= XU_IEC_TALKER_BIT_SETUP_US * XU_CLOCKS_PER_US);
  CHECK(fake.dev.hold_max <= XU_IEC_TALKER_BIT_HOLD_MAX_US * XU_CLOCKS_PER_US);
}

/* Every bit of every byte the adapter sends, under ATN or not, holds CLK
 * between the bit set-up and the JiffyDOS detection bound, as the listener
 * sees it. */
static void test_bit_hold(void) {
  static const uint8_t bytes[] = {0x00, 0xFF, 0x55, 0xAA, 0x01, 0x80, 0x7E};
  setup(HARNESS_FULL);
  fake_device(DEV, (const uint8_t *)"X", 1);
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  check_holds();
  send(XU_OPS_IEC_WRITE, EOI_LAST, 0, 0, bytes, sizeof(bytes));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(fake.dev.rx_eoi[fake.dev.n_rx - 1]);
  iec(XU_OPS_IEC_UNLISTEN, 0, 0);
  iec(XU_OPS_IEC_TALK, DEV, 15);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  unsigned atn = 0;
  for (unsigned i = 0; i < fake.dev.n_rx; i++) {
    atn += fake.dev.rx_atn[i];
  }
  CHECK_EQ(atn, 5);
  CHECK_EQ(fake.dev.n_rx, 5 + sizeof(bytes));
  check_holds();
}

/* The trace of a sent byte comes from the section's schedule: CLK held for
 * the hold on each bit, asserted with DATA released, and DATA asserted for
 * each 0 bit only the data set-up before the release. */
static void test_bit_trace(void) {
  static const uint8_t byte = 0x35;
  uint32_t r[512];
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  unsigned first = fake.in_count;
  command(XU_OPS_IEC_WRITE, TRACE, 0, 0, 1, 2048, 1000);
  fake_send(&byte, 1);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  unsigned n = records(first, r, 512);
  uint32_t held[16];
  uint8_t data[16];
  unsigned pairs = 0;
  uint32_t asserted = 0;
  uint8_t outputs = 0;
  for (unsigned i = 0; i < n && pairs < 16; i++) {
    if (KIND_OF(r[i]) != XU_TRACE_KIND_EDGE) {
      continue;
    }
    uint32_t t = r[i] & 0xFFFF;
    uint8_t now_out = (uint8_t)((r[i] >> 21) & 0x1F);
    if ((now_out & CLK) && !(outputs & CLK)) {
      CHECK(!(now_out & DATA));
      asserted = t;
    } else if ((now_out & CLK) && (now_out & DATA) && !(outputs & DATA)) {
      CHECK_EQ((t - asserted) & 0xFFFF, XU_IECSEND_FREE_CLOCKS);
    } else if (!(now_out & CLK) && (outputs & CLK)) {
      held[pairs] = (t - asserted) & 0xFFFF;
      data[pairs++] = (now_out & DATA) != 0;
    }
    outputs = now_out;
  }
  CHECK(pairs >= 8);
  for (unsigned bit = 0; bit < 8 && pairs >= 8; bit++) {
    CHECK_EQ(held[pairs - 8 + bit], XU_IECSEND_HOLD_CLOCKS);
    CHECK_EQ(!data[pairs - 8 + bit], (byte >> bit) & 1);
  }
  CHECK_EQ(fake.dev.rx[fake.dev.n_rx - 1], byte);
}

/* An EOI byte whose listener never acknowledges the EOI, or never releases
 * DATA after it, ends the write with a frame error. */
static void test_eoi_frame(void) {
  for (int stuck = 0; stuck < 2; stuck++) {
    setup(HARNESS_FULL);
    fake_device(DEV, 0, 0);
    iec(XU_OPS_IEC_LISTEN, DEV, 2);
    fake.dev.no_eoi_ack = !stuck;
    fake.dev.eoi_ack_stuck = (uint8_t)stuck;
    send(XU_OPS_IEC_WRITE, EOI_LAST, 0, 0, (const uint8_t *)"A", 1);
    CHECK_EQ(op_status(), XU_STATUS_FRAME);
    CHECK_EQ(fake.outputs, 0);
    CHECK_EQ(fake.sends, 2);
  }
}

/* A listener that sees DATA released only late in the first part of the
 * hold still gets every byte: DATA stays released there, bit 0 included. */
static void test_late_ready_listener(void) {
  static const uint8_t bytes[] = {0x00, 0xFE, 0x55, 0xAA};
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  fake.dev.free_sample_us = 50;
  iec(XU_OPS_IEC_LISTEN, DEV, 2);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.n_rx, 2);
  CHECK_EQ(fake.dev.rx[0], XU_IEC_LISTEN + DEV);
  CHECK_EQ(fake.dev.rx[1], XU_IEC_SECOND + 2);
  send(XU_OPS_IEC_WRITE, EOI_LAST, 0, 0, bytes, sizeof(bytes));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.n_rx, 2 + sizeof(bytes));
  CHECK(memcmp(fake.dev.rx + 2, bytes, sizeof(bytes)) == 0);
  CHECK(fake.dev.rx_eoi[fake.dev.n_rx - 1]);
}

typedef struct {
  uint32_t t;
  uint8_t lines;
  uint8_t outputs;
} edge_t;

/* The trace's edges with their fine times unwrapped. */
static unsigned edges(unsigned first, edge_t *out, unsigned max) {
  static uint32_t r[1024];
  unsigned n = records(first, r, 1024);
  unsigned k = 0;
  uint32_t wraps = 0;
  for (unsigned i = 0; i < n && k < max; i++) {
    if (KIND_OF(r[i]) == XU_TRACE_KIND_TIME) {
      wraps = r[i] & 0x3FFFFFFF;
    } else if (KIND_OF(r[i]) == XU_TRACE_KIND_EDGE) {
      out[k].t = wraps << 16 | (r[i] & 0xFFFF);
      out[k].lines = (uint8_t)((r[i] >> 16) & 0x1F);
      out[k++].outputs = (uint8_t)((r[i] >> 21) & 0x1F);
    }
  }
  return k;
}

/* The first edge from i on whose outputs are value; n when none. */
static unsigned find_out(const edge_t *e, unsigned i, unsigned n,
                         uint8_t value) {
  while (i < n && e[i].outputs != value) {
    i++;
  }
  return i;
}

/* The step list's order and gaps (docs/spec/iec.md#byte-sequences): the
 * ready delay after the ATN response, the gap from each byte's end to the
 * next ready or the turnaround, the turnaround's DATA with ATN released,
 * and the listener's ack gap. */
static void test_step_timing(void) {
  static const uint8_t bytes[] = "AB";
  static edge_t e[256];
  const uint32_t us = XU_CLOCKS_PER_US;
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, 2);
  uint8_t p[2] = {DEV, 15};
  unsigned first = fake.in_count;
  command(XU_OPS_IEC_TALK, TRACE, p, 2, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  unsigned n = edges(first, e, 256);
  unsigned seen = 0;
  while (seen < n && !(e[seen].lines & DATA)) {
    seen++;
  }
  unsigned ready = find_out(e, seen, n, ATN);
  CHECK(ready < n);
  CHECK(e[ready].t - e[seen].t >= XU_IEC_TALKER_READY_DELAY_US * us);
  unsigned frames = 0;
  for (unsigned i = ready + 1; i < n; i++) {
    uint32_t gap = e[i].t - e[i - 1].t;
    if (e[i - 1].outputs == (ATN | CLK) &&
        (e[i].outputs == ATN || e[i].outputs == (CLK | DATA)) &&
        gap > XU_IECSEND_HOLD_CLOCKS) {
      CHECK(gap >= XU_IEC_BETWEEN_BYTES_US * us);
      frames++;
    }
  }
  CHECK_EQ(frames, 2);
  unsigned turn = find_out(e, ready, n, CLK | DATA);
  CHECK(turn > 0 && turn + 1 < n);
  CHECK_EQ(e[turn - 1].outputs, ATN | CLK);
  CHECK_EQ(e[turn + 1].outputs, DATA);
  first = fake.in_count;
  command(XU_OPS_IEC_READ, TRACE, 0, 0, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 2);
  CHECK(!(flags() & (1U << XU_STATUS_FLAGS_TRACE_OVERRUN)));
  n = edges(first, e, 256);
  unsigned acks = 0;
  for (unsigned i = 1; i < n; i++) {
    if ((e[i].outputs & DATA) && !(e[i - 1].outputs & DATA)) {
      unsigned next = find_out(e, i, n, 0);
      if (next < n) {
        CHECK(e[next].t - e[i].t >= XU_IEC_LISTENER_ACK_GAP_US * us);
      }
      acks++;
    }
  }
  CHECK(acks >= 2);
}

/* A talker whose every edge comes just inside bit_wait_max_us ends with
 * frame once the byte passes listener_byte_max_us, within one poll that
 * fits the USB service bound. */
static void test_listener_byte_bound(void) {
  static const uint8_t bytes[] = "AB";
  const uint32_t us = XU_CLOCKS_PER_US;
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, 2);
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  fake.dev.bit_step_us = (XU_IEC_BIT_WAIT_MAX_US - 100) / 2;
  command(XU_OPS_IEC_READ, 0, 0, 0, 0, 64, 1000);
  uint32_t worst = 0;
  unsigned polls = 0;
  for (;;) {
    uint32_t before = fake.fine;
    now++;
    uint8_t ended = xu_engine_poll(&engine, now);
    uint32_t poll = polls ? fake.fine - before : fake.fine;
    worst = poll > worst ? poll : worst;
    if (ended || ++polls > POLLS) {
      break;
    }
  }
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  CHECK_EQ(count(), 0);
  CHECK(worst >= XU_IEC_LISTENER_BYTE_MAX_US * us);
  CHECK(worst <= (XU_USB_TIMING_CONTROL_SERVICE_MAX_MS -
                  XU_USB_TIMING_SERVICE_PASS_MAX_MS) *
                     1000UL * us);
  CHECK_EQ(fake.outputs, 0);
}

/* The CLK edges of one received byte from e[i] on, host outputs released:
 * each release's DATA gives the bit and each hold the talker's valid time;
 * the frame ack follows the last edge by the section's act clocks. Returns
 * the index after the ack, or n. */
static unsigned check_received(const edge_t *e, unsigned i, unsigned n,
                               uint8_t byte) {
  while (i < n && !(e[i].outputs == 0 && (e[i].lines & CLK))) {
    i++;
  }
  CHECK(i + 2 * 8 + 1 < n);
  if (i + 2 * 8 + 1 >= n) {
    return n;
  }
  for (unsigned bit = 0; bit < 8; bit++) {
    const edge_t *rel = &e[i + 1 + 2 * bit];
    CHECK_EQ(rel->outputs, 0);
    CHECK(!(rel->lines & CLK));
    CHECK_EQ(!(rel->lines & DATA), (byte >> bit) & 1);
    CHECK(rel[1].lines & CLK);
    CHECK_EQ(rel[1].t - rel->t,
             XU_IEC_PUBLIC_T_V_EXTERNAL_TALKER_MIN * XU_CLOCKS_PER_US);
  }
  const edge_t *ack = &e[i + 2 * 8 + 1];
  CHECK_EQ(ack->outputs, DATA);
  CHECK_EQ(ack->t - ack[-1].t, XU_IECRECV_ACT_CLOCKS);
  return i + 2 * 8 + 2;
}

/* Each received byte is one timed section (two for an EOI byte, around the
 * EOI ack); its trace edges, written after it, carry every CLK edge with
 * DATA as sampled and the frame ack. A talker that stops mid-byte gives
 * frame with the edges it made. */
static void test_receive_section(void) {
  static const uint8_t bytes[] = {0x35, 0xCA};
  static edge_t e[256];
  setup(HARNESS_FULL);
  fake_device(DEV, bytes, sizeof(bytes));
  iec(XU_OPS_IEC_TALK, DEV, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  unsigned first = fake.in_count;
  fake.recvs = 0;
  command(XU_OPS_IEC_READ, TRACE, 0, 0, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 2);
  CHECK(!(flags() & (1U << XU_STATUS_FLAGS_TRACE_OVERRUN)));
  CHECK_EQ(fake.recvs, 3);
  unsigned n = edges(first, e, 256);
  unsigned i = check_received(e, 0, n, bytes[0]);
  check_received(e, i, n, bytes[1]);

  setup(HARNESS_FULL);
  fake_device(DEV, bytes, sizeof(bytes));
  iec(XU_OPS_IEC_TALK, DEV, 0);
  fake.dev.stall_bits = 1;
  first = fake.in_count;
  command(XU_OPS_IEC_READ, TRACE, 0, 0, 0, 2048, 1000);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_FRAME);
  n = edges(first, e, 256);
  unsigned acks = 0;
  for (i = 1; i < n; i++) {
    acks += (e[i].outputs & DATA) && !(e[i - 1].outputs & DATA);
  }
  CHECK_EQ(acks, 0);
  CHECK_EQ(fake.outputs, 0);
}

/* An ATN phase starts at least atn_gap_min_us after the previous op ended;
 * the first after power-up does not wait. */
static void test_atn_gap(void) {
  static edge_t e[256];
  const uint32_t gap = XU_IEC_ATN_GAP_MIN_US * XU_CLOCKS_PER_US;
  uint8_t p[2] = {DEV, 15};
  for (int again = 0; again < 2; again++) {
    unsigned first = fake.in_count;
    if (!again) {
      setup(HARNESS_FULL);
      fake_device(DEV, 0, 0);
      first = fake.in_count;
    }
    command(XU_OPS_IEC_LISTEN, TRACE, p, 2, 0, 2048, 1000);
    CHECK(run(POLLS));
    CHECK_EQ(op_status(), XU_STATUS_OK);
    unsigned n = edges(first, e, 256);
    unsigned atn = 0;
    while (atn < n && !(e[atn].outputs & ATN)) {
      atn++;
    }
    CHECK(atn < n);
    if (atn < n) {
      CHECK(again ? e[atn].t >= gap : e[atn].t < gap);
    }
    iec(XU_OPS_IEC_UNLISTEN, 0, 0);
  }
}

static void test_long_iec(void) {
  setup(HARNESS_FULL);
  fake_device(DEV, 0, 0);
  command(XU_OPS_IEC_UNLISTEN, 0, 0, 0, 0, 0, XU_USB_TIMEOUT_MAX_MS);
  CHECK(!xu_engine_poll(&engine, now));
  CHECK(fake.fine_on);
  fake.clock += UINT64_C(1) << 32;
  now += (UINT64_C(1) << 32) / XU_TIMER_DIVIDER;
  CHECK(run_timed(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(engine.bus_end, engine.start + fake.clock / XU_TIMER_DIVIDER);
}

void test_iec(void) {
  test_long_iec();
  test_receive_section();
  test_listener_byte_bound();
  test_atn_gap();
  test_step_timing();
  test_late_ready_listener();
  test_bit_hold();
  test_bit_trace();
  test_eoi_frame();
  test_held_clk_read_bound();
  test_silent_talker();
  test_other_device_absent();
  test_ops_release_clk_first();
  test_role_release();
  test_line_ops();
  test_listen_write();
  test_write_without_eoi();
  test_talk_read();
  test_read_limit();
  test_open_close();
  test_atn();
  test_failures();
  test_status_address();
  test_traced();
  test_trace_end_waits();
}
