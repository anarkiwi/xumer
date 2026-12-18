/* Classification of control requests (docs/spec/usb.md#management-requests).
 */
#ifndef XU_CONTROL_H
#define XU_CONTROL_H

#include <stdint.h>

typedef struct {
  uint8_t bm_request_type;
  uint8_t b_request;
  uint16_t w_value;
  uint16_t w_index;
  uint16_t w_length;
} xu_setup_t;

typedef enum {
  XU_CTL_STANDARD,
  XU_CTL_STALL,
  XU_CTL_ENTER_DFU,
  XU_CTL_IDENTIFY,
  XU_CTL_LINES,
  XU_CTL_ABORT,
  XU_CTL_REBOOT,
} xu_ctl_t;

#define XU_REQTYPE_VENDOR_IN 0xC0
#define XU_REQTYPE_VENDOR_OUT 0x40
#define XU_REQTYPE_TYPE_MASK 0x60
#define XU_REQTYPE_VENDOR 0x40
#define XU_LINES_REPLY_BYTES 2

/* What to do with a setup packet. enter_dfu is decided before anything else;
 * requests that are not vendor requests go to the standard handler. */
xu_ctl_t xu_control_classify(const xu_setup_t *setup, uint8_t has_lines);

#endif
