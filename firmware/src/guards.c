#include "guards.h"

#define MS_PER_S 1000UL

static uint8_t check_of(const xu_bootloop_t *s) {
  return (uint8_t)~(s->magic ^ s->count ^ s->reboot);
}

static void store(xu_bootloop_t *s, uint8_t count, uint8_t reboot) {
  s->magic = XU_BOOTLOOP_MAGIC;
  s->count = count;
  s->reboot = reboot;
  s->check = check_of(s);
}

xu_start_t xu_bootloop_start(xu_bootloop_t *state, uint8_t mcusr,
                             uint8_t limit) {
  uint8_t valid =
      state->magic == XU_BOOTLOOP_MAGIC && state->check == check_of(state);
  uint8_t count = valid ? state->count : 0;
  uint8_t reboot = valid && state->reboot;
  if (!(mcusr & XU_MCUSR_WDRF)) {
    count = 0;
  } else if (!reboot && count < 0xFF) {
    count++;
  }
  if (count >= limit) {
    store(state, 0, 0);
    return XU_START_BOOTLOADER;
  }
  store(state, count, 0);
  return XU_START_RUN;
}

void xu_bootloop_clear(xu_bootloop_t *state) { store(state, 0, 0); }

void xu_bootloop_mark_reboot(xu_bootloop_t *state) {
  uint8_t valid =
      state->magic == XU_BOOTLOOP_MAGIC && state->check == check_of(state);
  store(state, valid ? state->count : 0, 1);
}

void xu_clock_init(xu_clock_t *clock, uint16_t counter) {
  clock->ticks = 0;
  clock->last = counter;
}

uint32_t xu_clock_advance(xu_clock_t *clock, uint16_t counter) {
  clock->ticks += (uint16_t)(counter - clock->last);
  clock->last = counter;
  return clock->ticks;
}

void xu_clock_jump(xu_clock_t *clock, uint32_t ticks, uint16_t counter) {
  clock->ticks += ticks;
  clock->last = counter;
}

uint32_t xu_fine_ticks(uint32_t wraps, uint16_t counter) {
  return wraps * (0x10000UL / XU_FINE_CLOCKS_PER_TICK) +
         counter / XU_FINE_CLOCKS_PER_TICK;
}

uint32_t xu_ms_to_ticks(uint32_t ms, uint32_t ticks_per_s) {
  return (ms / MS_PER_S) * ticks_per_s +
         ((ms % MS_PER_S) * ticks_per_s + MS_PER_S - 1) / MS_PER_S;
}

void xu_enum_guard_init(xu_enum_guard_t *guard, uint32_t now, uint32_t limit) {
  guard->start = now;
  guard->limit = limit;
  guard->armed = 1;
}

uint8_t xu_enum_guard_update(xu_enum_guard_t *guard, uint32_t now,
                             uint8_t configured) {
  if (!guard->armed) {
    return 0;
  }
  if (configured) {
    guard->armed = 0;
    return 0;
  }
  if (now - guard->start >= guard->limit) {
    guard->armed = 0;
    return 1;
  }
  return 0;
}
