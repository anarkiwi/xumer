#include "identify.h"

#include "buildinfo.h"
#include "xu_image.h"

#define CAPS_LO ((uint32_t)(XU_IMAGE_CAPS & 0xFFFFFFFFULL))
#define CAPS_HI ((uint32_t)((XU_IMAGE_CAPS >> 32) & 0xFFFFFFFFULL))

const uint8_t xu_identify_template[XU_USB_IDENTIFY_BYTES] XU_PROGMEM = {
    XU_USB_IDENTIFY_MAGIC_CHARS,
    XU_PROTOCOL_MAJOR,
    XU_PROTOCOL_MINOR,
    XU_LE16(XU_USB_IDENTIFY_BYTES),
    XU_LE32(CAPS_LO),
    XU_LE32(CAPS_HI),
    XU_FIRMWARE_VERSION_MAJOR,
    XU_FIRMWARE_VERSION_MINOR,
    XU_LE16(XU_FIRMWARE_VERSION_PATCH),
    XU_IMAGE_KIND,
    XU_BOARD_ID,
    XU_LE16(0),
    XU_LE32(XU_BOARD_CPU_HZ),
    XU_BUILD_ID_BYTES,
    XU_SPEC_DIGEST_BYTES,
    XU_USB_BANK_BYTES,
    XU_USB_BANK_BYTES,
    XU_USB_BANKS,
    0,
    XU_BUILD_DIRTY,
    0,
    0,
    0,
};

void xu_identify_fill(uint8_t out[XU_USB_IDENTIFY_BYTES], uint8_t reset_cause) {
  for (uint8_t i = 0; i < XU_USB_IDENTIFY_BYTES; i++) {
    out[i] = XU_PGM_BYTE(&xu_identify_template[i]);
  }
  out[XU_IDENTIFY_RESET_CAUSE] = reset_cause;
}
