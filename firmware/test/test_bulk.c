#include <string.h>

#include "check.h"
#include "command.h"

#define TICKS 15625

static uint8_t packet(uint8_t *b, uint8_t op, uint32_t out_len, uint32_t in_len,
                      uint32_t timeout_ms) {
  memset(b, 0, 32);
  b[0] = 'X';
  b[1] = 'C';
  b[2] = op;
  b[4] = 7;
  memcpy(b + 8, &out_len, 4);
  memcpy(b + 12, &in_len, 4);
  memcpy(b + 16, &timeout_ms, 4);
  return 20;
}

static const xu_session_t ready = {1, 1};

static void test_no_data(void) {
  xu_bulk_t k;
  uint8_t b[32];
  xu_bulk_reset(&k);
  CHECK(xu_bulk_wants_out(&k));
  CHECK_EQ(xu_bulk_step(&k, 0), XU_BULK_NONE);
  xu_bulk_command(&k, b, packet(b, 0x02, 0, 0, 100), &ready, 0, TICKS);
  CHECK_EQ(xu_bulk_step(&k, 1), XU_BULK_SEND_STATUS);
  CHECK_EQ(k.status[3], 0x05);
  CHECK_EQ(k.status[4], 7);
  CHECK(!xu_bulk_wants_out(&k));
  CHECK_EQ(xu_bulk_sent(&k), 1);
  CHECK_EQ(k.state, XU_BULK_IDLE);
  CHECK_EQ(xu_bulk_sent(&k), 0);
}

static void test_discard_then_zlp(void) {
  xu_bulk_t k;
  uint8_t b[32];
  xu_bulk_reset(&k);
  xu_bulk_command(&k, b, packet(b, 0x01, 40, 40, 100), &ready, 0, TICKS);
  CHECK_EQ(xu_bulk_step(&k, 1), XU_BULK_NONE);
  CHECK(xu_bulk_wants_out(&k));
  xu_bulk_out_data(&k, 32);
  CHECK_EQ(xu_bulk_step(&k, 2), XU_BULK_NONE);
  xu_bulk_out_data(&k, 32);
  CHECK_EQ(xu_bulk_step(&k, 3), XU_BULK_SEND_ZLP);
  CHECK_EQ(xu_bulk_sent(&k), 0);
  CHECK_EQ(xu_bulk_step(&k, 4), XU_BULK_SEND_STATUS);
  CHECK_EQ(k.status[3], 0x05);
  CHECK_EQ(xu_bulk_sent(&k), 1);
  xu_bulk_out_data(&k, 32);
  CHECK_EQ(k.remaining, 0);
}

static void test_timeout(void) {
  xu_bulk_t k;
  uint8_t b[32];
  xu_bulk_reset(&k);
  /* 10 ms at 15625 ticks/s is 157 ticks, rounded up */
  xu_bulk_command(&k, b, packet(b, 0x26, 64, 0, 10), &ready, 0xFFFFFF00u,
                  TICKS);
  CHECK_EQ(k.limit, 157);
  CHECK_EQ(xu_bulk_step(&k, 0xFFFFFF00u + 156), XU_BULK_NONE);
  CHECK_EQ(xu_bulk_step(&k, 0xFFFFFF00u + 157), XU_BULK_SEND_STATUS);
  CHECK_EQ(k.status[3], 0x01);
}

static void test_bad_header_clamps(void) {
  xu_bulk_t k;
  uint8_t b[32];
  xu_bulk_reset(&k);
  xu_bulk_command(&k, b, packet(b, 0x26, 4, 0, 0), &ready, 0, TICKS);
  CHECK_EQ(k.limit, 16);
  CHECK_EQ(k.code, 0x04);
  xu_bulk_command(&k, b, packet(b, 0x26, 4, 0, 0xFFFFFFFF), &ready, 0, TICKS);
  CHECK_EQ(k.limit, 3600UL * TICKS);
}

static void test_abort(void) {
  xu_bulk_t k;
  uint8_t b[32];
  uint8_t reply[8];
  xu_bulk_reset(&k);
  xu_bulk_abort(&k, reply);
  CHECK_EQ(reply[0] | reply[1] | reply[2] | reply[3], 0);
  xu_bulk_command(&k, b, packet(b, 0x27, 0, 32, 100), &ready, 0, TICKS);
  CHECK_EQ(k.state, XU_BULK_DISCARD);
  xu_bulk_abort(&k, reply);
  CHECK_EQ(reply[0], 7);
  CHECK_EQ(reply[2], 0x27);
  CHECK_EQ(reply[3], 1);
  CHECK_EQ(k.state, XU_BULK_IDLE);
}

void test_bulk(void) {
  test_no_data();
  test_discard_then_zlp();
  test_timeout();
  test_bad_header_clamps();
  test_abort();
}
