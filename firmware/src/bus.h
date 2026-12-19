/* IEC line mapping between the ZoomFloppy pins and [lines] bits
 * (docs/spec/hardware.md#pins, docs/spec/iec.md#lines). */
#ifndef XU_BUS_H
#define XU_BUS_H

#include <stdint.h>

#include "xumer_spec.h"

#define XU_LINE(name) (1U << XU_LINES_##name)
#define XU_LINES_ALL                                                           \
  (XU_LINE(ATN) | XU_LINE(CLK) | XU_LINE(DATA) | XU_LINE(SRQ) | XU_LINE(RESET))
#define XU_LINE_COUNT 5

#if XU_PINS_CLK_IN_PORT != 'D' || XU_PINS_DATA_IN_PORT != 'D' ||               \
    XU_PINS_SRQ_IN_PORT != 'D' || XU_PINS_RESET_IN_PORT != 'D' ||              \
    XU_PINS_ATN_IN_PORT != 'C'
#error the line inputs must be CLK, DATA, SRQ and RESET on port D, ATN on C
#endif
#if XU_PINS_CLK_OUT_PORT != 'D' || XU_PINS_DATA_OUT_PORT != 'D' ||             \
    XU_PINS_SRQ_OUT_PORT != 'D' || XU_PINS_RESET_OUT_PORT != 'D' ||            \
    XU_PINS_ATN_OUT_PORT != 'C' || XU_PINS_LED_PORT != 'C'
#error the line outputs must be CLK, DATA, SRQ and RESET on port D, ATN on C
#endif

#define XU_PIN(name) (1U << XU_PINS_##name##_BIT)
#define XU_PORTD_INPUTS                                                        \
  (XU_PIN(CLK_IN) | XU_PIN(DATA_IN) | XU_PIN(SRQ_IN) | XU_PIN(RESET_IN))
#define XU_PORTD_OUTPUTS                                                       \
  (XU_PIN(CLK_OUT) | XU_PIN(DATA_OUT) | XU_PIN(SRQ_OUT) | XU_PIN(RESET_OUT))
#define XU_PORTC_OUTPUTS XU_PIN(ATN_OUT)
#define XU_PORTC_ATN_IN XU_PIN(ATN_IN)

#if (XU_PORTD_INPUTS & XU_PORTC_ATN_IN) != 0 ||                                \
    (XU_PORTD_OUTPUTS & XU_PORTC_ATN_IN) == 0
#error the sniff index puts the ATN input into a port D output bit
#endif

/* Asserted lines from the two input port values (input low = asserted). */
uint8_t xu_lines_from_pins(uint8_t pind, uint8_t pinc);

/* Port D input bits of the given lines (ATN has none). */
uint8_t xu_portd_inputs_from_lines(uint8_t lines);

/* Port bits that assert the given lines (output high = asserted). */
uint8_t xu_portd_from_outputs(uint8_t outputs);
uint8_t xu_portc_from_outputs(uint8_t outputs);

/* The sniff loop's index is port D, read while every output is low, with
 * the ATN input bit added; the table maps it to [lines] bits. */
void xu_sniff_table_fill(uint8_t table[256]);

#endif
