/* Polled handling of the USB general events, so that the firmware runs with
 * interrupts disabled. The event handling follows LUFA's USB_GEN_vect
 * service routine for a device-only USB_SERIES_2_AVR part (LUFA 210130,
 * LUFA/Drivers/USB/Core/AVR8/USBInterrupt_AVR8.c, MIT licence,
 * Copyright (C) Dean Camera); it replaces that file in the build. */
#define __INCLUDE_FROM_USB_DRIVER
#include <LUFA/Drivers/USB/USB.h>

#include "usb_poll.h"

void USB_INT_DisableAllInterrupts(void) { UDIEN = 0; }

void USB_INT_ClearAllInterrupts(void) { UDINT = 0; }

static uint8_t pending(const uint8_t interrupt) {
  return USB_INT_HasOccurred(interrupt) && USB_INT_IsEnabled(interrupt);
}

static void pll_on(void) {
  USB_PLL_On();
  while (!USB_PLL_IsReady()) {
  }
}

void xu_usb_poll(void) {
  if (pending(USB_INT_SUSPI)) {
    USB_INT_Disable(USB_INT_SUSPI);
    USB_INT_Enable(USB_INT_WAKEUPI);
    USB_CLK_Freeze();
    USB_PLL_Off();
    USB_DeviceState = DEVICE_STATE_Unattached;
    EVENT_USB_Device_Disconnect();
  }
  if (pending(USB_INT_WAKEUPI)) {
    pll_on();
    USB_CLK_Unfreeze();
    USB_INT_Clear(USB_INT_WAKEUPI);
    USB_INT_Disable(USB_INT_WAKEUPI);
    USB_INT_Enable(USB_INT_SUSPI);
    if (USB_Device_ConfigurationNumber) {
      USB_DeviceState = DEVICE_STATE_Configured;
    } else {
      USB_DeviceState = USB_Device_IsAddressSet() ? DEVICE_STATE_Addressed
                                                  : DEVICE_STATE_Powered;
    }
    EVENT_USB_Device_Connect();
  }
  if (pending(USB_INT_EORSTI)) {
    USB_INT_Clear(USB_INT_EORSTI);
    USB_DeviceState = DEVICE_STATE_Default;
    USB_Device_ConfigurationNumber = 0;
    USB_INT_Clear(USB_INT_SUSPI);
    USB_INT_Disable(USB_INT_SUSPI);
    USB_INT_Enable(USB_INT_WAKEUPI);
    Endpoint_ConfigureEndpoint(ENDPOINT_CONTROLEP, EP_TYPE_CONTROL,
                               USB_Device_ControlEndpointSize, 1);
    EVENT_USB_Device_Reset();
  }
  USB_USBTask();
}
