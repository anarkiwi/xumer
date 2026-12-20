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
 * ATN, listens and talks with the bus timing of docs/spec/iec.md. As a
 * listener it keeps how long each bit held CLK asserted, in clocks; with
 * free_sample_us it first sees DATA released (every listener ready) only
 * from that long after releasing it. As talker it holds each bit's CLK
 * CLK asserted 2 x bit_step_us per bit when set. */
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
  uint32_t free_sample_us;
  uint8_t no_frame_ack;
  uint8_t no_turnaround;
  uint8_t deaf;
  uint8_t stall_bits;
  uint32_t bit_step_us;
  uint8_t no_eoi_ack;
  uint8_t eoi_ack_stuck;
  uint8_t silent_talker;
  uint8_t fast;
  uint32_t clk_at;
  unsigned holds;
  uint32_t hold_min;
  uint32_t hold_max;
} fake_dev_t;

/* The device's fast_open and fast_close side (docs/spec/transports.md). */
enum {
  FAKE_FAST_OFF,
  FAKE_FAST_CLK,
  FAKE_FAST_RELEASED,
};

#define FAKE_DRIVE_BYTES 256
#define FAKE_DRIVE_BURSTS 16

/* Drive code answering XB and SRQ go with SYNC: misses slices see no SYNC
 * first, after stop_after bursts (0: never) it stops answering, and an SRQ
 * read burst loses SYNC after lose_after bytes (0: never). A stream sends
 * stream_n bytes of tx (meta flags metadata), the byte at framing_at - 1
 * with SRQ still low at the framing check (0: none), then no more. */
typedef struct {
  uint8_t present;
  uint8_t misses;
  uint8_t stop_after;
  uint8_t lose_after;
  uint8_t clk2;
  uint8_t tx[FAKE_DRIVE_BYTES];
  unsigned tx_i;
  uint8_t rx[FAKE_DRIVE_BYTES];
  unsigned n_rx;
  uint8_t meta[FAKE_DRIVE_BYTES];
  unsigned stream_n;
  unsigned framing_at;
  uint8_t burst[FAKE_DRIVE_BURSTS];
  unsigned bursts;
  unsigned slices;
} fake_drive_t;

typedef struct {
  uint8_t lines;
  uint8_t outputs;
  /* outputs seen by every line read and transport burst since cleared */
  uint8_t read_outputs;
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
  uint32_t fine_setup_ticks;
  uint32_t fine;
  uint64_t clock;
  uint8_t (*sample)(uint64_t clock, uint8_t outputs, uint8_t read);
  uint64_t fine_start;
  uint64_t change_at;
  uint8_t change_lines;
  unsigned waits;
  unsigned sends;
  unsigned recvs;
  uint8_t wait_lost;
  uint8_t out_pos;
  fake_dev_t dev;
  fake_drive_t drive;
} fake_hw_t;

extern fake_hw_t fake;

void fake_reset(void);
void fake_send(const uint8_t *data, uint8_t len);
/* Bus lines as read: asserted by the adapter, fake.lines or the device. */
uint8_t fake_bus(void);

/* A present device at addr with bytes to talk. */
void fake_device(uint8_t addr, const uint8_t *tx, unsigned n_tx);

#endif
