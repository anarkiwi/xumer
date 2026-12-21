#include <string.h>

#include "check.h"
#include "command.h"
#include "xu_image.h"

static uint8_t header(uint8_t *b, uint8_t op, uint8_t plen, uint32_t out_len,
                      uint32_t in_len, uint32_t timeout_ms) {
  memset(b, 0, 32);
  b[0] = 'X';
  b[1] = 'C';
  b[2] = op;
  b[3] = 0;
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
  b[3] = 0x80;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  CHECK_EQ(c.op, 0x01);
  CHECK_EQ(c.flags, 0x80);
  CHECK_EQ(c.tag, 0x1234);
  CHECK_EQ(c.out_len, 5);
  CHECK_EQ(c.in_len, 5);
  CHECK_EQ(c.timeout_ms, 1000);
  n = header(b, 0x02, 4, 0, 0, XU_USB_TIMEOUT_MAX_MS);
  b[20] = 0x64;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  CHECK_EQ(c.plen, 4);
  CHECK_EQ(c.params[0], 0x64);
  CHECK_EQ(xu_cmd_timeout_ms(&c), XU_USB_TIMEOUT_MAX_MS);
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
  n = header(b, 0x26, 0, 4, 0, XU_USB_TIMEOUT_MAX_MS + 1);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  CHECK_EQ(xu_cmd_timeout_ms(&c), XU_USB_TIMEOUT_MAX_MS);
  /* params: each op's length, no OUT data where the op takes none */
  n = header(b, 0x10, 1, 0, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x10, 2, 4, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x10, 2, 0, 4, 1000);
  b[20] = 0x1F;
  b[21] = 0x20;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  b[21] = 0x1F;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  n = header(b, 0x12, 3, 0, 0, 1000);
  b[20] = 4;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  b[20] = 5;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x50, 4, 0, 12, 1000);
  b[20] = 1;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  n = header(b, 0x50, 4, 0, 11, 1000);
  b[20] = 1;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x24, 2, 3, 0, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  n = header(b, 0x24, 2, 3, 3, 1000);
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  CHECK_EQ(xu_cmd_timeout_ms(&(xu_cmd_t){0}), XU_USB_TIMEOUT_MIN_MS);
  /* traced: records need at least 12 bytes; OUT and IN together are fine */
  n = header(b, 0x24, 2, 3, 12, 1000);
  b[3] = 0x80;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  n = header(b, 0x24, 2, 3, 11, 1000);
  b[3] = 0x80;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x04);
  n = header(b, 0x01, 0, 3, 3, 1000);
  b[3] = 0x80;
  CHECK_EQ(xu_cmd_decode(b, n, &c), 0x00);
  /* IEC params: device 0-30, secondary 0-31 or none, channel 0-15, after */
  static const uint8_t iec[][4] = {
      {0x20, 30, 31, 0x00},  {0x20, 31, 0, 0x04}, {0x20, 4, 0xFF, 0x00},
      {0x21, 8, 32, 0x04},   {0x24, 8, 15, 0x00}, {0x24, 8, 16, 0x04},
      {0x25, 8, 0xFF, 0x04}, {0x25, 31, 2, 0x04},
  };
  for (unsigned i = 0; i < sizeof(iec) / sizeof(iec[0]); i++) {
    n = header(b, iec[i][0], 2, 0, 0, 1000);
    b[20] = iec[i][1];
    b[21] = iec[i][2];
    CHECK_EQ(xu_cmd_decode(b, n, &c), iec[i][3]);
  }
  for (uint8_t after = 0; after < 4; after++) {
    n = header(b, 0x28, 1, 0, 0, 1000);
    b[20] = after;
    CHECK_EQ(xu_cmd_decode(b, n, &c), after < 3 ? 0x00 : 0x04);
  }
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
  static const uint8_t ops[] = {
#define XU_OP_LIST(value) value,
      XU_OPS_FOREACH(XU_OP_LIST)
#undef XU_OP_LIST
  };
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
  uint32_t full = (uint32_t)XU_CAPS_FULL_IMAGE_MASK;
  uint32_t all = 0x7FF;
  c.op = 0xFF;
  CHECK_EQ(xu_cmd_verdict(&c, XU_STATUS_OK, &ok, all), XU_STATUS_BAD_REQUEST);
  c.op = 0x01;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &none, full), 0x09);
  CHECK_EQ(xu_cmd_verdict(&c, 0x04, &none, full), 0x09);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &old, full), 0x0A);
  CHECK_EQ(xu_cmd_verdict(&c, 0x04, &ok, full), 0x04);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, 1), 0x05);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, full), 0x00);
  /* the trace flag needs trace_active and a traceable op */
  c.flags = 0x80;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, all), 0x05);
  c.op = 0x10;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, full & ~(1UL << 8)), 0x05);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, all), 0x00);
  /* clk2: required on srq_stream, refused on XB */
  c.flags = 0;
  c.op = 0x42;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, all), 0x05);
  c.flags = 0x01;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, all), 0x00);
  c.op = 0x32;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, all), 0x05);
  c.op = 0x30;
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, 1U << 6), 0x00);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, full), 0x00);
  CHECK_EQ(xu_cmd_verdict(&c, 0x00, &ok, full & ~(3UL << 5)), 0x05);
  CHECK(xu_version_matches((XU_PROTOCOL_MAJOR << 8) | XU_PROTOCOL_MINOR));
  CHECK(
      !xu_version_matches((XU_PROTOCOL_MAJOR << 8) | (XU_PROTOCOL_MINOR + 1)));
  CHECK(
      !xu_version_matches(((XU_PROTOCOL_MAJOR + 1) << 8) | XU_PROTOCOL_MINOR));
}

static void test_status(void) {
  static const uint8_t expected[16] = {'X',  'S',  0x26, 0x05, 0x34, 0x12,
                                       0x02, 0x07, 0x04, 0x03, 0x02, 0x01,
                                       0x08, 0x07, 0x06, 0x05};
  xu_cmd_t c = {0};
  uint8_t out[16];
  c.op = 0x26;
  c.tag = 0x1234;
  xu_status_pack(out, &c, 0x05, 0x02, 0x07, 0x01020304, 0x05060708);
  CHECK(memcmp(out, expected, 16) == 0);
}

void test_command(void) {
  test_decode();
  test_known_ops();
  test_verdict();
  test_status();
}
