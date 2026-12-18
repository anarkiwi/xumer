/* USB descriptors of the xumer device (docs/spec/usb.md#identity). */
#ifndef XU_DESCRIPTORS_H
#define XU_DESCRIPTORS_H

#include <stdint.h>

#include "xu_platform.h"

#define XU_SERIAL_BYTES 10
#define XU_SERIAL_DIGITS (2 * XU_SERIAL_BYTES)
#define XU_DEVICE_DESCRIPTOR_BYTES 18
#define XU_CONFIG_DESCRIPTOR_BYTES 32

#define XU_STRING_LANGUAGE 0
#define XU_STRING_MANUFACTURER 1
#define XU_STRING_PRODUCT 2
#define XU_STRING_SERIAL 3

typedef struct __attribute__((packed)) {
  uint8_t length;
  uint8_t type;
  uint16_t text[XU_SERIAL_DIGITS];
} xu_serial_descriptor_t;

typedef struct {
  const void *addr;
  uint16_t size;
  uint8_t in_flash;
} xu_descriptor_t;

extern const uint8_t
    xu_device_descriptor[XU_DEVICE_DESCRIPTOR_BYTES] XU_PROGMEM;
extern const uint8_t
    xu_config_descriptor[XU_CONFIG_DESCRIPTOR_BYTES] XU_PROGMEM;

/* Fill the serial string descriptor from the signature row's serial bytes. */
void xu_serial_build(xu_serial_descriptor_t *desc,
                     const uint8_t serial[XU_SERIAL_BYTES]);

/* Find the descriptor for a GET_DESCRIPTOR wValue. size 0: none. */
xu_descriptor_t xu_descriptor_lookup(uint16_t w_value,
                                     const xu_serial_descriptor_t *serial);

#endif
