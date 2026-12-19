#include <string.h>

#include "check.h"
#include "descriptors.h"
#include "xumer_spec.h"

static const uint8_t *bytes_of(xu_descriptor_t d) {
  return (const uint8_t *)d.addr;
}

static int string_is(xu_descriptor_t d, const char *ascii) {
  const uint8_t *p = bytes_of(d);
  size_t n = strlen(ascii);
  if (d.size != 2 + 2 * n || p[0] != d.size || p[1] != 3) {
    return 0;
  }
  for (size_t i = 0; i < n; i++) {
    if (p[2 + 2 * i] != (uint8_t)ascii[i] || p[3 + 2 * i] != 0) {
      return 0;
    }
  }
  return 1;
}

static void test_device(void) {
  xu_descriptor_t d = xu_descriptor_lookup(0x0100, 0);
  const uint8_t *p = bytes_of(d);
  CHECK_EQ(d.size, 18);
  CHECK(d.in_flash);
  CHECK_EQ(p[0], 18);
  CHECK_EQ(p[1], 1);
  CHECK_EQ(p[2] | p[3] << 8, 0x0200);
  CHECK_EQ(p[4], 0);
  CHECK_EQ(p[7], 32);
  CHECK_EQ(p[8] | p[9] << 8, 0x1209);
  CHECK_EQ(p[10] | p[11] << 8, 0x0001);
  /* bcdDevice: firmware.version major.minor in BCD */
  CHECK_EQ(p[12] | p[13] << 8,
           (XU_FIRMWARE_VERSION_MAJOR << 8) | XU_FIRMWARE_VERSION_MINOR);
  CHECK_EQ(p[14], 1);
  CHECK_EQ(p[15], 2);
  CHECK_EQ(p[16], 3);
  CHECK_EQ(p[17], 1);
}

static void test_config(void) {
  static const uint8_t expected[32] = {
      9, 2, 32, 0, 1,    1, 0,  0x80, 50, 9, 4, 0,    0, 2,  0xFF, 0,
      0, 0, 7,  5, 0x83, 2, 32, 0,    0,  7, 5, 0x04, 2, 32, 0,    0};
  xu_descriptor_t d = xu_descriptor_lookup(0x0200, 0);
  CHECK_EQ(d.size, 32);
  CHECK(memcmp(d.addr, expected, sizeof(expected)) == 0);
  CHECK(d.in_flash);
}

static void test_strings(void) {
  xu_descriptor_t lang = xu_descriptor_lookup(0x0300, 0);
  const uint8_t *p = bytes_of(lang);
  CHECK_EQ(lang.size, 4);
  CHECK_EQ(p[2] | p[3] << 8, 0x0409);
  CHECK(string_is(xu_descriptor_lookup(0x0301, 0), "xumer"));
  CHECK(string_is(xu_descriptor_lookup(0x0302, 0), "xumer ZoomFloppy"));
}

static void test_serial(void) {
  static const uint8_t serial[XU_SERIAL_BYTES] = {0x01, 0x23, 0x45, 0x67, 0x89,
                                                  0xAB, 0xCD, 0xEF, 0x0F, 0xF0};
  xu_serial_descriptor_t desc;
  xu_serial_build(&desc, serial);
  xu_descriptor_t d = xu_descriptor_lookup(0x0303, &desc);
  CHECK(!d.in_flash);
  CHECK(string_is(d, "0123456789ABCDEF0FF0"));
}

static void test_unknown(void) {
  CHECK_EQ(xu_descriptor_lookup(0x0304, 0).size, 0);
  CHECK_EQ(xu_descriptor_lookup(0x0101, 0).size, 0);
  CHECK_EQ(xu_descriptor_lookup(0x0201, 0).size, 0);
  CHECK_EQ(xu_descriptor_lookup(0x0600, 0).size, 0);
  CHECK_EQ(xu_descriptor_lookup(0x2100, 0).size, 0);
}

void test_descriptors(void) {
  test_device();
  test_config();
  test_strings();
  test_serial();
  test_unknown();
}
