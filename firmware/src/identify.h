/* The identify block (docs/spec/usb.md#negotiation). */
#ifndef XU_IDENTIFY_H
#define XU_IDENTIFY_H

#include <stdint.h>

#include "xu_platform.h"
#include "xumer_spec.h"

#define XU_IDENTIFY_RESET_CAUSE 59

extern const uint8_t xu_identify_template[XU_USB_IDENTIFY_BYTES] XU_PROGMEM;

/* Copy the block from program memory and add the reset cause. */
void xu_identify_fill(uint8_t out[XU_USB_IDENTIFY_BYTES], uint8_t reset_cause);

#endif
