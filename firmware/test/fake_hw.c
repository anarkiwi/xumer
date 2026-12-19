#include "fake_hw.h"

#include <string.h>

fake_hw_t fake;

void fake_reset(void) {
  memset(&fake, 0, sizeof(fake));
  fake.host_reads = 1;
}

void fake_send(const uint8_t *data, uint8_t len) {
  fake_packet_t *p = &fake.out[(fake.out_head + fake.out_count) % FAKE_PACKETS];
  memcpy(p->data, data, len);
  p->len = len;
  fake.out_count++;
}

uint8_t fake_bus(void) { return (uint8_t)(fake.lines | fake.outputs); }

uint8_t xu_hw_lines(void) { return fake_bus(); }

void xu_hw_outputs(uint8_t outputs) { fake.outputs = outputs; }

void xu_hw_led(uint8_t on) { fake.led = on; }

int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]) {
  if (!fake.out_count) {
    return -1;
  }
  fake_packet_t *p = &fake.out[fake.out_head];
  memcpy(buf, p->data, p->len);
  fake.out_head = (fake.out_head + 1) % FAKE_PACKETS;
  fake.out_count--;
  return p->len;
}

uint8_t xu_hw_in_free(void) {
  return fake.bank_len < 32 && (fake.host_reads || fake.busy < 2);
}

void xu_hw_in_put(const uint8_t *buf, uint8_t len) {
  memcpy(fake.bank + fake.bank_len, buf, len);
  fake.bank_len = (uint8_t)(fake.bank_len + len);
}

void xu_hw_in_commit(void) {
  fake_packet_t *p = &fake.in[fake.in_count++];
  memcpy(p->data, fake.bank, fake.bank_len);
  p->len = fake.bank_len;
  fake.bank_len = 0;
  if (!fake.host_reads) {
    fake.busy++;
  }
}

uint16_t xu_hw_release(uint8_t line) {
  fake.release_line = line;
  fake.outputs = 0;
  return fake.release_polls;
}

static uint32_t get24(const uint8_t *p) {
  return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16);
}

static void put24(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)v;
  p[1] = (uint8_t)(v >> 8);
  p[2] = (uint8_t)(v >> 16);
}

void xu_hw_sniff(xu_sniff_t *s) {
  uint32_t budget = get24(s->budget);
  uint32_t duration = get24(s->duration);
  uint32_t count = 0;
  unsigned i = 0;
  for (;;) {
    uint8_t ev = i < fake.event_count ? fake.events[i++] : FAKE_WRAP;
    uint8_t rec[4] = {0, 0, 0, 0};
    if (ev == FAKE_WRAP) {
      count++;
      if (--duration == 0) {
        s->end = XU_TRACE_END_DURATION;
        break;
      }
      put24(rec, count);
      rec[3] = 0x40;
    } else {
      rec[0] = (uint8_t)i;
      rec[2] = fake.edge_lines;
    }
    if (--budget == 0) {
      s->end = XU_TRACE_END_DONE;
      break;
    }
    uint8_t before = s->bank;
    s->bank = (uint8_t)(s->bank - 0x20);
    if (before < 0x20) {
      xu_hw_in_commit();
      if (!xu_hw_in_free()) {
        s->end = XU_TRACE_END_OVERRUN;
        break;
      }
    }
    xu_hw_in_put(rec, 4);
  }
  put24(s->budget, budget);
  put24(s->duration, duration);
}
