/* A simulated bus and bulk endpoints behind hw.h for the engine tests. */
#ifndef XU_FAKE_HW_H
#define XU_FAKE_HW_H

#include <stdint.h>

#include "hw.h"

#define FAKE_PACKETS 64
#define FAKE_EVENTS 64
#define FAKE_EDGE 1
#define FAKE_WRAP 2

typedef struct {
  uint8_t data[32];
  uint8_t len;
} fake_packet_t;

typedef struct {
  uint8_t lines;
  uint8_t outputs;
  uint8_t led;
  uint8_t pulls;
  fake_packet_t out[FAKE_PACKETS];
  unsigned out_head, out_count;
  fake_packet_t in[FAKE_PACKETS];
  unsigned in_count;
  uint8_t bank[32];
  uint8_t bank_len;
  uint8_t host_reads;
  uint8_t busy;
  uint16_t release_polls;
  uint8_t release_line;
  uint8_t events[FAKE_EVENTS];
  unsigned event_count;
  uint8_t edge_lines;
} fake_hw_t;

extern fake_hw_t fake;

void fake_reset(void);
void fake_send(const uint8_t *data, uint8_t len);
/* Bus lines as read: asserted by the adapter or by fake.lines. */
uint8_t fake_bus(void);

#endif
