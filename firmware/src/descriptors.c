#include "descriptors.h"

#include "xumer_spec.h"

typedef __CHAR16_TYPE__ char16_t;

#define DTYPE_DEVICE 1
#define DTYPE_CONFIG 2
#define DTYPE_STRING 3
#define DTYPE_INTERFACE 4
#define DTYPE_ENDPOINT 5
#define EP_TYPE_BULK 2
#define CONFIG_BUS_POWERED 0x80
#define USB_BCD_2_00 0x0200
#define LANGID_EN_US 0x0409

/* The array keeps the literal's terminating NUL; bLength leaves it out. */
#define STRING_DESCRIPTOR(name, literal)                                       \
  static const struct __attribute__((packed)) {                                \
    uint8_t length;                                                            \
    uint8_t type;                                                              \
    char16_t text[sizeof(u"" literal) / sizeof(char16_t)];                     \
  } name XU_PROGMEM = {sizeof(u"" literal) - sizeof(char16_t) + 2,             \
                       DTYPE_STRING, u"" literal}
#define STRING_BYTES(name) (sizeof(name) - sizeof(char16_t))

const uint8_t xu_device_descriptor[XU_DEVICE_DESCRIPTOR_BYTES] XU_PROGMEM = {
    XU_DEVICE_DESCRIPTOR_BYTES,
    DTYPE_DEVICE,
    XU_LE16(USB_BCD_2_00),
    0,
    0,
    0,
    XU_USB_EP0_SIZE,
    XU_LE16(XU_USB_VID),
    XU_LE16(XU_USB_PID),
    XU_BCD(XU_FIRMWARE_VERSION_MINOR),
    XU_BCD(XU_FIRMWARE_VERSION_MAJOR),
    XU_STRING_MANUFACTURER,
    XU_STRING_PRODUCT,
    XU_STRING_SERIAL,
    1,
};

const uint8_t xu_config_descriptor[XU_CONFIG_DESCRIPTOR_BYTES] XU_PROGMEM = {
    9,
    DTYPE_CONFIG,
    XU_LE16(XU_CONFIG_DESCRIPTOR_BYTES),
    1,
    1,
    0,
    CONFIG_BUS_POWERED,
    XU_USB_MAX_POWER_MA / 2,
    9,
    DTYPE_INTERFACE,
    0,
    0,
    2,
    XU_USB_INTERFACE_CLASS,
    0,
    0,
    0,
    7,
    DTYPE_ENDPOINT,
    XU_USB_EP_IN,
    EP_TYPE_BULK,
    XU_LE16(XU_USB_BANK_BYTES),
    0,
    7,
    DTYPE_ENDPOINT,
    XU_USB_EP_OUT,
    EP_TYPE_BULK,
    XU_LE16(XU_USB_BANK_BYTES),
    0,
};

static const uint8_t language_descriptor[4] XU_PROGMEM = {
    4, DTYPE_STRING, XU_LE16(LANGID_EN_US)};
STRING_DESCRIPTOR(manufacturer_descriptor, XU_USB_MANUFACTURER);
STRING_DESCRIPTOR(product_descriptor, XU_USB_PRODUCT);

static uint16_t hex_digit(uint8_t nibble) {
  return (uint16_t)(nibble < 10 ? '0' + nibble : 'A' + nibble - 10);
}

void xu_serial_build(xu_serial_descriptor_t *desc,
                     const uint8_t serial[XU_SERIAL_BYTES]) {
  desc->length = sizeof(*desc);
  desc->type = DTYPE_STRING;
  for (uint8_t i = 0; i < XU_SERIAL_BYTES; i++) {
    desc->text[2 * i] = hex_digit(serial[i] >> 4);
    desc->text[2 * i + 1] = hex_digit(serial[i] & 0x0F);
  }
}

static xu_descriptor_t found(const void *addr, uint16_t size,
                             uint8_t in_flash) {
  xu_descriptor_t out = {addr, size, in_flash};
  return out;
}

xu_descriptor_t xu_descriptor_lookup(uint16_t w_value,
                                     const xu_serial_descriptor_t *serial) {
  uint8_t type = (uint8_t)(w_value >> 8);
  uint8_t index = (uint8_t)(w_value & 0xFF);
  if (type == DTYPE_DEVICE && index == 0) {
    return found(xu_device_descriptor, sizeof(xu_device_descriptor), 1);
  }
  if (type == DTYPE_CONFIG && index == 0) {
    return found(xu_config_descriptor, sizeof(xu_config_descriptor), 1);
  }
  if (type == DTYPE_STRING) {
    switch (index) {
    case XU_STRING_LANGUAGE:
      return found(language_descriptor, sizeof(language_descriptor), 1);
    case XU_STRING_MANUFACTURER:
      return found(&manufacturer_descriptor,
                   STRING_BYTES(manufacturer_descriptor), 1);
    case XU_STRING_PRODUCT:
      return found(&product_descriptor, STRING_BYTES(product_descriptor), 1);
    case XU_STRING_SERIAL:
      return found(serial, sizeof(*serial), 0);
    default:
      break;
    }
  }
  return found(0, 0, 0);
}
