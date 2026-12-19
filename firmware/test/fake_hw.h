/* A simulated bus and bulk endpoints behind hw.h for the engine tests. */
#ifndef XU_FAKE_HW_H
#define XU_FAKE_HW_H

#include <stdint.h>

#include "hw.h"

#define FAKE_PACKETS 1024
#define FAKE_EVENTS 64
#define FAKE_EDGE 1
#define FAKE_WRAP 2

typedef struct {
  uint8_t data[32];
  uint8_t len;
} fake_packet_t;

#define FAKE_BYTES 64

/* A simulated IEC device, stepped every microsecond of fine time: it answers
 * ATN, listens and talks with the bus timing of docs/spec/iec.md. */
typedef struct {
  uint8_t present;
  uint8_t addr;
  uint8_t lines;
  uint8_t state;
  uint32_t timer;
  uint8_t bit;
  uint8_t shift;
  uint8_t atn;
  uint8_t eoi;
  uint8_t listening;
  uint8_t talking;
  uint8_t rx[FAKE_BYTES];
  uint8_t rx_atn[FAKE_BYTES];
  uint8_t rx_eoi[FAKE_BYTES];
  unsigned n_rx;
  uint8_t tx[FAKE_BYTES];
  unsigned n_tx;
  unsigned tx_i;
  uint32_t holdoff_us;
  uint8_t no_frame_ack;
  uint8_t no_turnaround;
  uint8_t deaf;
  uint8_t stall_bits;
  uint8_t silent_talker;
} fake_dev_t;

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
  uint8_t fine_on;
  uint32_t fine;
  unsigned waits;
  uint8_t wait_lost;
  fake_dev_t dev;
} fake_hw_t;

extern fake_hw_t fake;

void fake_reset(void);
void fake_send(const uint8_t *data, uint8_t len);
/* Bus lines as read: asserted by the adapter, fake.lines or the device. */
uint8_t fake_bus(void);

/* A present device at addr with bytes to talk. */
void fake_device(uint8_t addr, const uint8_t *tx, unsigned n_tx);

#endif
