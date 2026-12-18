#include "check.h"
#include "control.h"

static xu_ctl_t classify(uint8_t type, uint8_t request, uint16_t value,
                         uint16_t length, uint8_t has_lines) {
  xu_setup_t s = {type, request, value, 0, length};
  return xu_control_classify(&s, has_lines);
}

void test_control(void) {
  CHECK_EQ(classify(0x40, 0xAF, 0x4446, 0, 0), XU_CTL_ENTER_DFU);
  CHECK_EQ(classify(0x40, 0xAF, 0x4447, 0, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0x40, 0xAF, 0x4446, 1, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xAF, 0x4446, 0, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xA0, 0x0001, 64, 0), XU_CTL_IDENTIFY);
  CHECK_EQ(classify(0xC0, 0xA0, 0x0700, 64, 0), XU_CTL_IDENTIFY);
  CHECK_EQ(classify(0xC0, 0xA0, 0x0001, 63, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0x40, 0xA0, 0x0001, 0, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xA2, 0, 8, 0), XU_CTL_ABORT);
  CHECK_EQ(classify(0xC0, 0xA2, 1, 8, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xA2, 0, 7, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xA1, 0, 2, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0xA1, 0, 2, 1), XU_CTL_LINES);
  CHECK_EQ(classify(0xC0, 0xA1, 1, 2, 1), XU_CTL_STALL);
  CHECK_EQ(classify(0x40, 0xA3, 0x5242, 0, 0), XU_CTL_REBOOT);
  CHECK_EQ(classify(0x40, 0xA3, 0x4446, 0, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC0, 0x00, 0, 0, 0), XU_CTL_STALL);
  CHECK_EQ(classify(0xC1, 0xA0, 1, 64, 0), XU_CTL_STALL);
  /* standard and class requests go to the standard handler */
  CHECK_EQ(classify(0x80, 0x06, 0x0100, 18, 0), XU_CTL_STANDARD);
  CHECK_EQ(classify(0x00, 0x09, 1, 0, 0), XU_CTL_STANDARD);
  CHECK_EQ(classify(0x21, 0x01, 0, 0, 0), XU_CTL_STANDARD);
}
