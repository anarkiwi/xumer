#include "bus.h"

static uint8_t low(uint8_t port, uint8_t pin) { return !(port & pin); }

uint8_t xu_lines_from_pins(uint8_t pind, uint8_t pinc) {
  return (uint8_t)((low(pinc, XU_PIN(ATN_IN)) << XU_LINES_ATN) |
                   (low(pind, XU_PIN(CLK_IN)) << XU_LINES_CLK) |
                   (low(pind, XU_PIN(DATA_IN)) << XU_LINES_DATA) |
                   (low(pind, XU_PIN(SRQ_IN)) << XU_LINES_SRQ) |
                   (low(pind, XU_PIN(RESET_IN)) << XU_LINES_RESET));
}

static uint8_t pin_if(uint8_t outputs, uint8_t line, uint8_t pin) {
  return (outputs & line) ? pin : 0;
}

uint8_t xu_portd_inputs_from_lines(uint8_t lines) {
  return (uint8_t)(pin_if(lines, XU_LINE(CLK), XU_PIN(CLK_IN)) |
                   pin_if(lines, XU_LINE(DATA), XU_PIN(DATA_IN)) |
                   pin_if(lines, XU_LINE(SRQ), XU_PIN(SRQ_IN)) |
                   pin_if(lines, XU_LINE(RESET), XU_PIN(RESET_IN)));
}

uint8_t xu_portd_from_outputs(uint8_t outputs) {
  return (uint8_t)(pin_if(outputs, XU_LINE(CLK), XU_PIN(CLK_OUT)) |
                   pin_if(outputs, XU_LINE(DATA), XU_PIN(DATA_OUT)) |
                   pin_if(outputs, XU_LINE(SRQ), XU_PIN(SRQ_OUT)) |
                   pin_if(outputs, XU_LINE(RESET), XU_PIN(RESET_OUT)));
}

uint8_t xu_portc_from_outputs(uint8_t outputs) {
  return pin_if(outputs, XU_LINE(ATN), XU_PIN(ATN_OUT));
}

void xu_sniff_table_fill(uint8_t table[256]) {
  for (unsigned i = 0; i < 256; i++) {
    uint8_t index = (uint8_t)i;
    table[i] = xu_lines_from_pins((uint8_t)(index & XU_PORTD_INPUTS),
                                  (uint8_t)(index & XU_PORTC_ATN_IN));
  }
}
