#include <string.h>

#include "check.h"
#include "guards.h"

#define WDRF 0x08
#define PORF 0x01
#define EXTRF 0x02

static void test_bootloop(void) {
  xu_bootloop_t s;
  memset(&s, 0x5A, sizeof(s));
  /* garbage memory reads as count 0 */
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  CHECK_EQ(s.count, 1);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_BOOTLOADER);
  CHECK_EQ(s.count, 0);
  /* a completed command clears it */
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  xu_bootloop_clear(&s);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  /* a reset that is not a watchdog reset clears it */
  CHECK_EQ(xu_bootloop_start(&s, EXTRF, 2), XU_START_RUN);
  CHECK_EQ(s.count, 0);
  CHECK_EQ(xu_bootloop_start(&s, 0, 2), XU_START_RUN);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  CHECK_EQ(xu_bootloop_start(&s, PORF, 2), XU_START_RUN);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  /* a requested reboot is not counted, once */
  xu_bootloop_mark_reboot(&s);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  CHECK_EQ(s.count, 1);
  CHECK_EQ(s.reboot, 0);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_BOOTLOADER);
  /* a corrupted record does not count */
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  s.count ^= 0x10;
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  CHECK_EQ(s.count, 1);
  memset(&s, 0, sizeof(s));
  xu_bootloop_mark_reboot(&s);
  CHECK_EQ(s.count, 0);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 2), XU_START_RUN);
  CHECK_EQ(s.count, 0);
  s.count = 0xFF;
  s.check = (uint8_t)~(s.magic ^ s.count ^ s.reboot);
  CHECK_EQ(xu_bootloop_start(&s, WDRF, 0xFF), XU_START_BOOTLOADER);
}

static void test_clock(void) {
  xu_clock_t c;
  xu_clock_init(&c, 0xFFF0);
  CHECK_EQ(xu_clock_advance(&c, 0xFFF0), 0);
  CHECK_EQ(xu_clock_advance(&c, 0x0010), 0x20);
  CHECK_EQ(xu_clock_advance(&c, 0x8010), 0x8020);
  CHECK_EQ(xu_clock_advance(&c, 0x0000), 0x10010);
  xu_clock_jump(&c, 0x100, 0x0005);
  CHECK_EQ(xu_clock_advance(&c, 0x0005), 0x10110);
  CHECK_EQ(xu_clock_advance(&c, 0x0006), 0x10111);
  CHECK_EQ(xu_ms_to_ticks(20000, 15625), 312500);
  CHECK_EQ(xu_ms_to_ticks(25, 15625), 391);
  CHECK_EQ(xu_ms_to_ticks(1, 15625), 16);
  CHECK_EQ(xu_ms_to_ticks(0, 15625), 0);
}

static void test_enum_guard(void) {
  xu_enum_guard_t g;
  xu_enum_guard_init(&g, 100, 312500);
  CHECK_EQ(xu_enum_guard_update(&g, 100 + 312499, 0), 0);
  CHECK_EQ(xu_enum_guard_update(&g, 100 + 312500, 0), 1);
  CHECK_EQ(xu_enum_guard_update(&g, 100 + 400000, 0), 0);
  xu_enum_guard_init(&g, 0, 312500);
  CHECK_EQ(xu_enum_guard_update(&g, 1000, 1), 0);
  CHECK_EQ(xu_enum_guard_update(&g, 400000, 0), 0);
}

void test_guards(void) {
  test_bootloop();
  test_clock();
  test_enum_guard();
}
