#include <string.h>

#include "check.h"
#include "command.h"

static uint8_t header(uint8_t *b, uint8_t op, uint8_t plen, uint32_t out_len,
                      uint32_t in_len, uint32_t timeout_ms) {
  memset(b, 0, 32);
  b[0] = 'X';
  b[1] = 'C';
  b[2] = op;
  b[3] = 0x80;
  b[4] = 0x34;
  b[5] = 0x12;
  b[6] = plen;
  memcpy(b + 8, &out_len, 4);
  memcpy(b + 12, &in_len, 4);
  memcpy(b + 16, &timeout_ms, 4);
  return (uint8_t)(20 + plen);
}

static void test_decode(void) {
  uint8_t b[32];
  xu_cmd_t c;
  uint8_t n = header(b, 0x01, 0, 5, 5, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  CHECK_EQ(c.op, 0x01);
  CHECK_EQ(c.flags, 0x80);
  CHECK_EQ(c.tag, 0x1234);
  CHECK_EQ(c.out_len, 5);
  CHECK_EQ(c.in_len, 5);
  CHECK_EQ(c.timeout_ms, 1000);
  n = header(b, 0x02, 4, 0, 0, 3600000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  CHECK_EQ(c.plen, 4);
  /* malformed: each gets bad_request */
  n = header(b, 0x02, 4, 0, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n - 1, &c), 0x04);
  b[0] = 'Y';
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x02, 9, 0, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x03, 0, 0, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x26, 0, 4, 4, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x26, 0, 4, 0, 0);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x26, 0, 4, 0, 3600001);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  /* a short packet fills what it holds */
  header(b, 0x60, 0, 77, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, 12, &c), 0x04);
  CHECK_EQ(c.out_len, 77);
  CHECK_EQ(c.in_len, 0);
  CHECK_EQ(xu_cmd_decode(b, 0, &c), 0x04);
  CHECK_EQ(c.magic, 0);
  CHECK_EQ(c.out_len, 0);
}

static void test_known_ops(void) {
  static const uint8_t ops[] = {0x01, 0x02, 0x10, 0x11, 0x12, 0x20, 0x21,
                                0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
                                0x30, 0x31, 0x32, 0x33, 0x40, 0x41, 0x42,
                                0x43, 0x50, 0x51, 0x52, 0x60};
  int known = 0;
  for (int op = 0; op < 256; op++) {
    known += xu_op_known((uint8_t)op);
  }
  CHECK_EQ(known, sizeof(ops));
  for (unsigned i = 0; i < sizeof(ops); i++) {
    CHECK(xu_op_known(ops[i]));
  }
}

static void test_verdict(void) {
  xu_cmd_t c = {0};
  xu_session_t none = {0, 0};
  xu_session_t old = {1, 0};
  xu_session_t ok = {1, 1};
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &none), 0x09);
  CHECK_EQ(xu_cmd_verdict(&c, 0x04, &none), 0x09);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &old), 0x0A);
  CHECK_EQ(xu_cmd_verdict(&c, 0x04, &ok), 0x04);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok), 0x05);
}

static void test_status(void) {
  static const uint8_t expected[16] = {'X',  'S',  0x26, 0x05, 0x34, 0x12,
                                       0,    0,    0x04, 0x03, 0x02, 0x01,
                                       0x08, 0x07, 0x06, 0x05};
  xu_cmd_t c = {0};
  uint8_t out[16];
  c.op = 0x26;
  c.tag = 0x1234;
  xu_status_pack(out, &c, 0x05, 0x01020304, 0x05060708);
  CHECK(memcmp(out, expected, 16) == 0);
}

void test_command(void) {
  test_decode();
  test_known_ops();
  test_verdict();
  test_status();
}
