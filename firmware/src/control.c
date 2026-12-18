#include "control.h"

#include "xumer_spec.h"

static uint8_t is_out(const xu_setup_t *s, uint8_t request, uint16_t magic) {
  return s->bm_request_type == XU_REQTYPE_VENDOR_OUT &&
         s->b_request == request && s->w_value == magic && s->w_length == 0;
}

static uint8_t is_in(const xu_setup_t *s, uint8_t request, uint16_t length) {
  return s->bm_request_type == XU_REQTYPE_VENDOR_IN &&
         s->b_request == request && s->w_length == length;
}

xu_ctl_t xu_control_classify(const xu_setup_t *setup, uint8_t has_lines) {
  if (is_out(setup, XU_USB_REQUESTS_ENTER_DFU, XU_USB_REQUESTS_DFU_MAGIC)) {
    return XU_CTL_ENTER_DFU;
  }
  if ((setup->bm_request_type & XU_REQTYPE_TYPE_MASK) != XU_REQTYPE_VENDOR) {
    return XU_CTL_STANDARD;
  }
  if (is_in(setup, XU_USB_REQUESTS_IDENTIFY, XU_USB_IDENTIFY_BYTES)) {
    return XU_CTL_IDENTIFY;
  }
  if (is_in(setup, XU_USB_REQUESTS_ABORT, XU_USB_ABORT_REPLY_BYTES) &&
      setup->w_value == 0) {
    return XU_CTL_ABORT;
  }
  if (has_lines && is_in(setup, XU_USB_REQUESTS_LINES, XU_LINES_REPLY_BYTES) &&
      setup->w_value == 0) {
    return XU_CTL_LINES;
  }
  if (is_out(setup, XU_USB_REQUESTS_REBOOT, XU_USB_REQUESTS_REBOOT_MAGIC)) {
    return XU_CTL_REBOOT;
  }
  return XU_CTL_STALL;
}
