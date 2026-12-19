/* The hardware the command engine drives. The AVR build implements it in
 * hw_avr.c; the unit tests implement it with a simulated bus and endpoints. */
#ifndef XU_HW_H
#define XU_HW_H

#include <stdint.h>

#include "xumer_spec.h"

#define XU_SNIFF_END_NONE 0xFF

/* State of the sniff loop. The counts are 24 bits, low byte first. */
typedef struct {
  uint8_t budget[3];
  uint8_t duration[3];
  uint8_t bank;
  uint8_t end;
} xu_sniff_t;

/* Bus lines read now, [lines] bits, 1 = asserted. */
uint8_t xu_hw_lines(void);

/* Drive the adapter's outputs, [lines] bits, 1 = asserted. */
void xu_hw_outputs(uint8_t outputs);

/* Read one OUT packet into buf and free its bank; -1 when none is waiting. */
int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]);

/* Whether the current IN bank can take data. */
uint8_t xu_hw_in_free(void);

void xu_hw_in_put(const uint8_t *buf, uint8_t len);

/* Hand the current IN bank to USB; an empty bank goes as a zero-length
 * packet. */
void xu_hw_in_commit(void);

void xu_hw_led(uint8_t on);

/* release_time's timed part: release the line's output, then poll its input
 * every poll_clocks. Returns the polls up to and including the one that read
 * it released, or 0 when none did within the bound. */
uint16_t xu_hw_release(uint8_t line);

/* The sniff loop, from the IN bank position in s->bank (see timed.S). */
void xu_hw_sniff(xu_sniff_t *s);

#endif
