#include <string.h>

#include "check.h"
#include "identify.h"

static uint32_t le32(const uint8_t *p) {
  return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
}

void test_identify(void) {
  static const uint8_t build_id[20] = {0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66,
                                       0x77, 0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd,
                                       0xee, 0xff, 0x01, 0x23, 0x45, 0x67};
  static const uint8_t digest[8] = {XU_SPEC_DIGEST_BYTES};
  uint8_t b[64];
  memset(b, 0xA5, sizeof(b));
  xu_identify_fill(b, 0x08);
  CHECK(memcmp(b, "XUMR", 4) == 0);
  CHECK_EQ(b[4], 0);
  CHECK_EQ(b[5], 1);
  CHECK_EQ(b[6] | b[7] << 8, 64);
  /* full image: dfu_entry, echo, bus_reset, raw, iec, xb, srq, stream,
   * trace_active, trace_sniff, release_time */
  CHECK_EQ(le32(b + 8), 0x7FF);
  CHECK_EQ(le32(b + 12), 0);
  CHECK_EQ(b[16], XU_FIRMWARE_VERSION_MAJOR);
  CHECK_EQ(b[17], XU_FIRMWARE_VERSION_MINOR);
  CHECK_EQ(b[18] | b[19] << 8, XU_FIRMWARE_VERSION_PATCH);
  CHECK_EQ(b[20], 1);
  CHECK_EQ(b[21], 1);
  CHECK_EQ(b[22] | b[23] << 8, 0);
  CHECK_EQ(le32(b + 24), 16000000);
  CHECK(memcmp(b + 28, build_id, 20) == 0);
  CHECK(memcmp(b + 48, digest, 8) == 0);
  CHECK_EQ(b[56], 32);
  CHECK_EQ(b[57], 32);
  CHECK_EQ(b[58], 2);
  CHECK_EQ(b[59], 0x08);
  CHECK_EQ(b[60], 1);
  CHECK_EQ(b[61] | b[62] | b[63], 0);
  xu_identify_fill(b, 0x01);
  CHECK_EQ(b[59], 0x01);
  CHECK_EQ(xu_identify_template[59], 0);
}
