/* The engine's hardware on the ZoomFloppy: IEC pins, LED, bulk endpoints,
 * the timer and the timed sections. An image without the raw capability never
 * touches an IEC pin or the LED. */
#include <avr/io.h>
#include <avr/wdt.h>

#include <LUFA/Drivers/USB/USB.h>

#include "bus.h"
#include "engine.h"
#include "guards.h"
#include "hw.h"
#include "hw_avr.h"
#include "timed.h"
#include "xu_image.h"

#define TIMER1_RUN ((1 << CS11) | (1 << CS10))
#define TIMER1_CPU_CLOCK (1 << CS10)
#define TIMER1_WRAP_CLOCKS 65536UL

_Static_assert(XU_TIMER_DIVIDER == 64, "timer 1 runs at clk/64 (CS11, CS10)");

static xu_clock_t clock;

void xu_hw_bus_init(void) {
#if XU_IMAGE_HAS_LINES
  PORTD = 0;
  DDRD = XU_PORTD_OUTPUTS;
  PORTC = 0;
  DDRC = XU_PORTC_OUTPUTS | XU_PIN(LED);
#endif
}

void xu_hw_bus_release_all(void) {
#if XU_IMAGE_HAS_LINES
  PORTD = 0;
  DDRD = 0;
  PORTC = 0;
  DDRC = 0;
#endif
}

void xu_hw_timer_init(void) {
  TCCR1A = 0;
  TCCR1B = TIMER1_RUN;
  xu_clock_init(&clock, TCNT1);
#if XU_IMAGE_HAS_LINES
  xu_sniff_table_fill(xu_sniff_table);
#endif
}

uint32_t xu_hw_now(void) { return xu_clock_advance(&clock, TCNT1); }

uint8_t xu_hw_lines(void) {
#if XU_IMAGE_HAS_LINES
  uint8_t pind = PIND;
  return xu_lines_from_pins(pind, PINC);
#else
  return 0;
#endif
}

void xu_hw_outputs(uint8_t outputs) {
#if XU_IMAGE_HAS_LINES
  PORTD = xu_portd_from_outputs(outputs);
  PORTC = (uint8_t)((PORTC & XU_PIN(LED)) | xu_portc_from_outputs(outputs));
#else
  (void)outputs;
#endif
}

void xu_hw_led(uint8_t on) {
#if XU_IMAGE_HAS_LINES
  if (on) {
    PORTC |= XU_PIN(LED);
  } else {
    PORTC &= (uint8_t)~XU_PIN(LED);
  }
#else
  (void)on;
#endif
}

int16_t xu_hw_out_packet(uint8_t buf[XU_USB_BANK_BYTES]) {
  int16_t n = -1;
  Endpoint_SelectEndpoint(XU_USB_EP_OUT);
  if (Endpoint_IsOUTReceived()) {
    uint16_t count = Endpoint_BytesInEndpoint();
    n = (int16_t)(count > XU_USB_BANK_BYTES ? XU_USB_BANK_BYTES : count);
    for (int16_t i = 0; i < n; i++) {
      buf[i] = Endpoint_Read_8();
    }
    Endpoint_ClearOUT();
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return n;
}

uint8_t xu_hw_in_free(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  uint8_t free = Endpoint_IsReadWriteAllowed();
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  return free;
}

void xu_hw_in_put(const uint8_t *buf, uint8_t len) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  for (uint8_t i = 0; i < len; i++) {
    Endpoint_Write_8(buf[i]);
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

void xu_hw_in_commit(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  Endpoint_ClearIN();
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

uint16_t xu_hw_release(uint8_t line) {
#if XU_IMAGE_HAS_LINES
  switch (line) {
  case XU_LINES_ATN:
    return xu_release_atn();
  case XU_LINES_CLK:
    return xu_release_clk();
  case XU_LINES_DATA:
    return xu_release_data();
  case XU_LINES_SRQ:
    return xu_release_srq();
  default:
    return xu_release_reset();
  }
#else
  (void)line;
  return 0;
#endif
}

void xu_hw_sniff(xu_sniff_t *s) {
#if XU_IMAGE_HAS_LINES
  uint32_t wraps = s->duration[0] | ((uint32_t)s->duration[1] << 8) |
                   ((uint32_t)s->duration[2] << 16);
  wdt_reset();
  xu_hw_now();
  Endpoint_SelectEndpoint(XU_USB_EP_IN);
  TCCR1B = 0;
  TCNT1 = 0;
  TIFR1 = 1 << TOV1;
  TCCR1B = TIMER1_CPU_CLOCK;
  xu_sniff_loop(s);
  TCCR1B = 0;
  uint8_t pending = (TIFR1 & (1 << TOV1)) != 0;
  uint16_t rest = TCNT1;
  wraps -= s->duration[0] | ((uint32_t)s->duration[1] << 8) |
           ((uint32_t)s->duration[2] << 16);
  wraps += pending;
  TIFR1 = 1 << TOV1;
  TCNT1 = 0;
  TCCR1B = TIMER1_RUN;
  xu_clock_jump(&clock,
                wraps * (TIMER1_WRAP_CLOCKS / XU_TIMER_DIVIDER) +
                    rest / XU_TIMER_DIVIDER,
                0);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
  wdt_reset();
#else
  s->end = XU_TRACE_END_DONE;
#endif
}
