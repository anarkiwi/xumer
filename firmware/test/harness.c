#include "harness.h"

#include <string.h>

#include "bus.h"
#include "fake_hw.h"
#include "guards.h"

xu_engine_t engine;
uint32_t now;

void command(uint8_t op, uint8_t flags, const uint8_t *params, uint8_t plen,
             uint32_t out_len, uint32_t in_len, uint32_t timeout_ms) {
  uint8_t b[32] = {'X',  'C', op, flags, HARNESS_TAG & 0xFF, HARNESS_TAG >> 8,
                   plen, 0};
  xu_put32(b + 8, out_len);
  xu_put32(b + 12, in_len);
  xu_put32(b + 16, timeout_ms);
  if (plen) {
    memcpy(b + 20, params, plen);
  }
  fake_send(b, (uint8_t)(20 + plen));
}

void setup(uint32_t caps) {
  fake_reset();
  xu_engine_init(&engine, caps);
  xu_engine_identify(&engine, HARNESS_PROTOCOL);
  now = 1000;
}

unsigned run(unsigned limit) {
  for (unsigned i = 1; i <= limit; i++) {
    now++;
    if (xu_engine_poll(&engine, now)) {
      return i;
    }
  }
  return 0;
}

unsigned run_timed(unsigned limit) {
  uint32_t base = now;
  uint64_t begin = fake.clock;
  for (unsigned i = 1; i <= limit; i++) {
    uint64_t fine = fake.clock - begin;
    now = base + xu_fine_ticks((uint32_t)(fine >> 16), (uint16_t)fine);
    if (xu_engine_poll(&engine, now)) {
      return i;
    }
  }
  return 0;
}

const uint8_t *status(void) { return fake.in[fake.in_count - 1].data; }

uint32_t detail(void) { return xu_get32(status() + 12); }

uint32_t count(void) { return xu_get32(status() + 8); }
