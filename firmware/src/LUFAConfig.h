/* LUFA compile-time options for xumer: device only, polled, fixed control
 * endpoint, descriptors from flash or RAM chosen per descriptor. */
#ifndef XU_LUFA_CONFIG_H
#define XU_LUFA_CONFIG_H

#include "xumer_spec.h"

#define USB_DEVICE_ONLY
#define USE_STATIC_OPTIONS                                                     \
  (USB_DEVICE_OPT_FULLSPEED | USB_OPT_REG_ENABLED | USB_OPT_AUTO_PLL)
#define FIXED_CONTROL_ENDPOINT_SIZE XU_USB_EP0_SIZE
#define FIXED_NUM_CONFIGURATIONS 1
#define NO_SOF_EVENTS
#define NO_INTERNAL_SERIAL
#define NO_DEVICE_REMOTE_WAKEUP
#define NO_DEVICE_SELF_POWER

#endif
