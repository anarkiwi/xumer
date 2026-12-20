/* Start-up guards (docs/spec/usb.md#guarded-boot,
 * docs/spec/usb.md#boot-loop-guard) and the tick clock they use. */
#ifndef XU_GUARDS_H
#define XU_GUARDS_H

#include <stdint.h>

/* MCUSR bit WDRF (datasheet doc 7799, MCUSR). */
#define XU_MCUSR_WDRF (1 << 3)
#define XU_BOOTLOOP_MAGIC 0xB7

/* Kept in memory that start-up does not clear. */
typedef struct {
  uint8_t magic;
  uint8_t count;
  uint8_t reboot;
  uint8_t check;
} xu_bootloop_t;

typedef enum {
  XU_START_RUN,
  XU_START_BOOTLOADER,
} xu_start_t;

/* A 32-bit tick count kept from a free-running 16-bit timer that is read at
 * least once per wrap. */
typedef struct {
  uint32_t ticks;
  uint16_t last;
} xu_clock_t;

typedef struct {
  uint32_t start;
  uint32_t limit;
  uint8_t armed;
} xu_enum_guard_t;

xu_start_t xu_bootloop_start(xu_bootloop_t *state, uint8_t mcusr,
                             uint8_t limit);

/* A bulk command completed. */
void xu_bootloop_clear(xu_bootloop_t *state);

/* The next watchdog reset is a requested reboot and is not counted. */
void xu_bootloop_mark_reboot(xu_bootloop_t *state);

void xu_clock_init(xu_clock_t *clock, uint16_t counter);
uint32_t xu_clock_advance(xu_clock_t *clock, uint16_t counter);

/* The counter was used for something else: add ticks and restart from it. */
void xu_clock_jump(xu_clock_t *clock, uint32_t ticks, uint16_t counter);

/* Ticks in ms, rounded up. */
uint32_t xu_ms_to_ticks(uint32_t ms, uint32_t ticks_per_s);

/* Ticks of fine time: wraps of the 16-bit fine counter, then its count, at
 * XU_FINE_CLOCKS_PER_TICK counter clocks a tick. */
#define XU_FINE_CLOCKS_PER_TICK 64U
uint32_t xu_fine_ticks(uint32_t wraps, uint16_t counter);

/* Extend a receive stamp within 2^32 clocks of the last timer sample. */
static inline uint32_t xu_extend_wraps(uint32_t wraps, uint32_t stamp) {
  return wraps + (uint16_t)((stamp >> 16) - wraps);
}

void xu_enum_guard_init(xu_enum_guard_t *guard, uint32_t now, uint32_t limit);

/* Returns 1 when the guard fires: limit ticks passed since start and the
 * device has not been configured. A configuration disarms it for good. */
uint8_t xu_enum_guard_update(xu_enum_guard_t *guard, uint32_t now,
                             uint8_t configured);

#endif
