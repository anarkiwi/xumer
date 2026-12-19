#include <string.h>

#include "bus.h"
#include "check.h"
#include "fake_hw.h"
#include "harness.h"

#define CLK XU_LINE(CLK)
#define DATA XU_LINE(DATA)
#define TRACE (1U << XU_FLAGS_TRACE)
#define CLK2 (1U << XU_FLAGS_CLK2)
#define RETRACTED (1U << XU_STATUS_FLAGS_RETRACTED)
#define TIMEOUT_MS 4
#define POLLS 5000

static uint8_t op_status(void) { return status()[3]; }

static uint8_t flags(void) { return status()[6]; }

static uint32_t received(uint8_t *buf) {
  uint32_t n = 0;
  for (unsigned p = 0; p + 1 < fake.in_count; p++) {
    memcpy(buf + n, fake.in[p].data, fake.in[p].len);
    n += fake.in[p].len;
  }
  return n;
}

static void fast(uint8_t op, uint8_t fl, uint32_t in_len) {
  command(op, fl, 0, 0, 0, in_len, TIMEOUT_MS);
  CHECK(run(POLLS));
}

static void test_open_close(void) {
  setup(HARNESS_FULL);
  fake.dev.fast = FAKE_FAST_CLK;
  fast(XU_OPS_FAST_OPEN, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.fast, FAKE_FAST_RELEASED);
  CHECK_EQ(fake.outputs, 0);
  fake.dev.fast = FAKE_FAST_CLK;
  fast(XU_OPS_FAST_CLOSE, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.dev.fast, FAKE_FAST_RELEASED);
  CHECK_EQ(fake_bus(), 0);
}

static void test_open_needs_clk_alone(void) {
  setup(HARNESS_FULL);
  fake.dev.fast = FAKE_FAST_CLK;
  fake.lines = DATA;
  fast(XU_OPS_FAST_OPEN, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(fake.outputs, 0);
  fake.dev.fast = FAKE_FAST_CLK;
  fast(XU_OPS_FAST_CLOSE, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  setup(HARNESS_FULL);
  fast(XU_OPS_FAST_CLOSE, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
}

static void test_open_traced(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  fake.dev.fast = FAKE_FAST_CLK;
  fast(XU_OPS_FAST_OPEN, TRACE, 256);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  uint32_t n = received(got);
  CHECK(n > 3 * XU_TRACE_RECORD_BYTES);
  CHECK_EQ(n % XU_TRACE_RECORD_BYTES, 0);
}

static void drive_code(void) {
  fake.drive.present = 1;
  for (unsigned i = 0; i < FAKE_DRIVE_BYTES; i++) {
    fake.drive.tx[i] = (uint8_t)(i * 7 + 3);
  }
}

static void test_xb_read(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  drive_code();
  fast(XU_OPS_XB_READ, 0, 100);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 100);
  CHECK_EQ(detail(), 2);
  CHECK_EQ(flags(), 0);
  CHECK_EQ(fake.drive.bursts, 2);
  CHECK_EQ(fake.drive.burst[0], 64);
  CHECK_EQ(fake.drive.burst[1], 36);
  CHECK_EQ(received(got), 100);
  CHECK(!memcmp(got, fake.drive.tx, 100));
  CHECK_EQ(fake.in[3].len, 4);
  CHECK_EQ(fake.outputs, 0);
}

static void test_xb_read_whole_banks(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  drive_code();
  fast(XU_OPS_XB_READ, 0, 64);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(received(got), 64);
  CHECK_EQ(fake.in_count, 3);
  setup(HARNESS_FULL);
  drive_code();
  fast(XU_OPS_XB_READ, 0, 0);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.drive.slices, 0);
}

static void test_xb_retract(void) {
  setup(HARNESS_FULL);
  drive_code();
  fake.drive.misses = 3;
  fast(XU_OPS_XB_READ, 0, 10);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(flags(), RETRACTED);
  CHECK_EQ(fake.drive.slices, 4);
  CHECK_EQ(detail(), 1);
}

static void test_xb_read_timeouts(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  fast(XU_OPS_XB_READ, 0, 10);
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(count(), 0);
  CHECK_EQ(flags(), RETRACTED);
  CHECK_EQ(fake.outputs, 0);
  setup(HARNESS_FULL);
  drive_code();
  fake.drive.stop_after = 1;
  fast(XU_OPS_XB_READ, 0, 200);
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(count(), 64);
  CHECK_EQ(detail(), 1);
  CHECK_EQ(received(got), 64);
  setup(HARNESS_FULL);
  drive_code();
  fake.host_reads = 0;
  command(XU_OPS_XB_READ, 0, 0, 0, 0, 200, TIMEOUT_MS);
  CHECK_EQ(run(100), 0);
  CHECK_EQ(fake.drive.bursts, 1);
  fake.host_reads = 1;
  fake.busy = 0;
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.drive.bursts, 4);
}

static void write_packets(const uint8_t *data, const uint8_t *sizes,
                          unsigned n) {
  for (unsigned i = 0; i < n; i++) {
    fake_send(data, sizes[i]);
    data += sizes[i];
  }
}

static void test_xb_write(void) {
  static const uint8_t sizes[] = {32, 32, 6};
  static const uint8_t odd[] = {20, 30, 20};
  uint8_t data[70];
  for (unsigned i = 0; i < sizeof(data); i++) {
    data[i] = (uint8_t)(0xA5 ^ i);
  }
  setup(HARNESS_FULL);
  drive_code();
  command(XU_OPS_XB_WRITE, 0, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, sizes, sizeof(sizes));
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 70);
  CHECK_EQ(detail(), 2);
  CHECK_EQ(fake.drive.n_rx, 70);
  CHECK(!memcmp(fake.drive.rx, data, 70));
  CHECK_EQ(fake.drive.burst[1], 6);
  setup(HARNESS_FULL);
  drive_code();
  command(XU_OPS_XB_WRITE, 0, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, odd, sizeof(odd));
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(fake.drive.burst[0], 64);
  CHECK(!memcmp(fake.drive.rx, data, 70));
  CHECK_EQ(fake.out_count, 0);
}

static void test_xb_write_errors(void) {
  static const uint8_t sizes[] = {32, 32, 6};
  uint8_t data[70] = {0};
  setup(HARNESS_FULL);
  drive_code();
  command(XU_OPS_XB_WRITE, 0, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, sizes, 1);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OUT_UNDERRUN);
  CHECK_EQ(count(), 0);
  CHECK_EQ(fake.drive.bursts, 0);
  setup(HARNESS_FULL);
  command(XU_OPS_XB_WRITE, 0, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, sizes, sizeof(sizes));
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(flags(), RETRACTED);
  CHECK_EQ(count(), 0);
  setup(HARNESS_FULL);
  command(XU_OPS_XB_WRITE, CLK2, 0, 0, 0, 0, TIMEOUT_MS);
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_NOT_SUPPORTED);
}

static void test_srq_read(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  drive_code();
  fast(XU_OPS_SRQ_READ, CLK2, 70);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 70);
  CHECK_EQ(detail(), 2);
  CHECK(fake.drive.clk2);
  CHECK_EQ(received(got), 70);
  CHECK(!memcmp(got, fake.drive.tx, 70));
  setup(HARNESS_FULL);
  drive_code();
  fast(XU_OPS_SRQ_READ, 0, 1);
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK(!fake.drive.clk2);
}

static void test_srq_sync_lost(void) {
  uint8_t got[256];
  setup(HARNESS_FULL);
  drive_code();
  fake.drive.lose_after = 40;
  fast(XU_OPS_SRQ_READ, 0, 100);
  CHECK_EQ(op_status(), XU_STATUS_SYNC_LOST);
  CHECK_EQ(count(), 40);
  CHECK_EQ(received(got), 40);
  CHECK(!memcmp(got, fake.drive.tx, 40));
  CHECK_EQ(fake.in[1].len, 8);
  CHECK_EQ(fake.outputs, 0);
  setup(HARNESS_FULL);
  drive_code();
  fake.drive.lose_after = 32;
  fast(XU_OPS_SRQ_READ, 0, 100);
  CHECK_EQ(op_status(), XU_STATUS_SYNC_LOST);
  CHECK_EQ(received(got), 32);
  CHECK_EQ(fake.in[1].len, 0);
}

static void test_srq_write(void) {
  static const uint8_t sizes[] = {32, 32, 32, 4};
  uint8_t data[100];
  for (unsigned i = 0; i < sizeof(data); i++) {
    data[i] = (uint8_t)(i ^ 0x5A);
  }
  setup(HARNESS_FULL);
  drive_code();
  command(XU_OPS_SRQ_WRITE, CLK2, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, sizes, sizeof(sizes));
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_OK);
  CHECK_EQ(count(), 100);
  CHECK(fake.drive.clk2);
  CHECK(!memcmp(fake.drive.rx, data, 100));
  setup(HARNESS_FULL);
  command(XU_OPS_SRQ_WRITE, 0, 0, 0, sizeof(data), 0, TIMEOUT_MS);
  write_packets(data, sizes, sizeof(sizes));
  CHECK(run(POLLS));
  CHECK_EQ(op_status(), XU_STATUS_TIMEOUT);
  CHECK_EQ(flags(), RETRACTED);
}

void test_fast(void) {
  test_open_close();
  test_open_needs_clk_alone();
  test_open_traced();
  test_xb_read();
  test_xb_read_whole_banks();
  test_xb_retract();
  test_xb_read_timeouts();
  test_xb_write();
  test_xb_write_errors();
  test_srq_read();
  test_srq_sync_lost();
  test_srq_write();
}
