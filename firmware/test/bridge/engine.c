#include "engine.h"
#include "fake_hw.h"
#include <string.h>

static xu_engine_t engine;

void bridge_init(uint32_t caps, uint8_t (*sample)(uint64_t, uint8_t, uint8_t)) {
  fake_reset();
  fake.host_reads = 0;
  fake.sample = sample;
  xu_engine_init(&engine, caps);
}

void bridge_identify(uint16_t value) { xu_engine_identify(&engine, value); }

void bridge_lines(uint8_t *reply) { xu_engine_lines(&engine, reply); }

void bridge_abort(uint8_t *reply) {
  if (xu_engine_abort(&engine, reply)) {
    fake.out_pos = fake.out_count = fake.in_count = fake.busy = fake.bank_len =
        0;
  }
}

int bridge_out(const uint8_t *data, unsigned len) {
  if (len > XU_USB_BANK_BYTES || fake.out_count >= XU_USB_BANKS)
    return 0;
  fake_send(data, len);
  return 1;
}

int bridge_in(uint8_t *data) {
  if (!fake.in_count)
    return -1;
  int len = fake.in[0].len;
  memcpy(data, fake.in[0].data, len);
  fake.busy--;
  fake.in_count--;
  memmove(fake.in, fake.in + 1, fake.in_count * sizeof(*fake.in));
  return len;
}

uint64_t bridge_poll(uint64_t now) {
  uint64_t next = fake.clock + XU_TIMER_DIVIDER;
  if (now > next)
    next = now;
  fake.fine += next - fake.clock;
  fake.clock = next;
  xu_engine_poll(&engine, fake.clock / XU_TIMER_DIVIDER);
  return fake.clock;
}
