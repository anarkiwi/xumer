/* xumer firmware: USB identity, management requests, the start-up guards and
 * the bulk command engine. Interrupts stay disabled; USB is polled. */
#include <avr/boot.h>
#include <avr/interrupt.h>
#include <avr/io.h>
#include <avr/power.h>
#include <avr/wdt.h>
#include <util/delay.h>

#include <LUFA/Drivers/USB/USB.h>

#include "control.h"
#include "descriptors.h"
#include "engine.h"
#include "guards.h"
#include "hw_avr.h"
#include "identify.h"
#include "usb_poll.h"
#include "xu_image.h"
#include "xumer_spec.h"

/* Watchdog prescale WDP = 1: 4K oscillator cycles; the reset comes at the
 * second time-out, 64 ms typical (datasheet doc 7799, Tables 10-1, 10-3). */
#define WDT_PRESCALE 1
#define WDT_RESET_MS_AT_PRESCALE_0 32
#define WDT_SHORTEST 0
/* Signature row address of the first unique serial byte (doc 7799,
 * Table 23-6). */
#define SERIAL_SIGNATURE_ADDRESS 0x0E

_Static_assert((WDT_RESET_MS_AT_PRESCALE_0 << WDT_PRESCALE) ==
                   XU_USB_TIMING_WATCHDOG_MS,
               "watchdog prescale does not give usb.timing.watchdog_ms");
_Static_assert(XU_IMAGE_CAPS <= 0xFFFFFFFFULL, "the engine keeps 32 caps bits");

static xu_bootloop_t bootloop __attribute__((section(".noinit")));
static xu_serial_descriptor_t serial_descriptor;
static xu_engine_t engine;
static xu_enum_guard_t enum_guard;
static uint8_t reset_cause;
static uint8_t configured;

static void bulk_endpoints_reset(void) {
  Endpoint_ResetEndpoint(XU_USB_EP_IN);
  Endpoint_ResetEndpoint(XU_USB_EP_OUT);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

static void enter_bootloader(void) __attribute__((noreturn));
static void enter_bootloader(void) {
  cli();
  xu_hw_bus_release_all();
  wdt_disable();
  TCCR1B = 0;
  TCCR1A = 0;
  TIMSK1 = 0;
  TIFR1 = 0xFF;
  TCNT1 = 0;
  TCCR0B = 0;
  TIMSK0 = 0;
  TIFR0 = 0xFF;
  USB_Detach();
  _delay_ms(XU_USB_TIMING_DETACH_HOLD_MS);
  USB_Disable();
  __asm__ volatile("jmp %0" ::"i"(XU_BOOTLOADER_BOOT_BYTE_ADDRESS));
  __builtin_unreachable();
}

static void reboot(void) __attribute__((noreturn));
static void reboot(void) {
  xu_hw_bus_release_all();
  xu_bootloop_mark_reboot(&bootloop);
  wdt_enable(WDT_SHORTEST);
  for (;;) {
  }
}

/* Complete the status stage of a request without data and wait, within the
 * control service bound, until the host has taken it. */
static void finish_out_request(void) {
  Endpoint_ClearSETUP();
  Endpoint_ClearStatusStage();
  uint32_t start = xu_hw_now();
  uint32_t limit =
      xu_ms_to_ticks(XU_USB_TIMING_CONTROL_SERVICE_MAX_MS, XU_TICKS_PER_S);
  while (!Endpoint_IsINReady() && xu_hw_now() - start < limit) {
    wdt_reset();
  }
}

static void reply(const void *data, uint16_t len) {
  Endpoint_ClearSETUP();
  Endpoint_Write_Control_Stream_LE(data, len);
  Endpoint_ClearOUT();
}

void EVENT_USB_Device_ControlRequest(void) {
  xu_setup_t setup = {USB_ControlRequest.bmRequestType,
                      USB_ControlRequest.bRequest, USB_ControlRequest.wValue,
                      USB_ControlRequest.wIndex, USB_ControlRequest.wLength};
  uint8_t buf[XU_USB_IDENTIFY_BYTES];
  switch (xu_control_classify(&setup, XU_IMAGE_HAS_LINES)) {
  case XU_CTL_STANDARD:
    return;
  case XU_CTL_ENTER_DFU:
    finish_out_request();
    xu_engine_abort(&engine, buf);
    bulk_endpoints_reset();
    enter_bootloader();
  case XU_CTL_IDENTIFY:
    xu_engine_identify(&engine, setup.w_value);
    xu_identify_fill(buf, reset_cause);
    reply(buf, XU_USB_IDENTIFY_BYTES);
    return;
  case XU_CTL_ABORT:
    if (xu_engine_abort(&engine, buf)) {
      bulk_endpoints_reset();
    }
    reply(buf, XU_USB_ABORT_REPLY_BYTES);
    return;
  case XU_CTL_LINES:
    xu_engine_lines(&engine, buf);
    reply(buf, XU_LINES_REPLY_BYTES);
    return;
  case XU_CTL_REBOOT:
    finish_out_request();
    xu_engine_abort(&engine, buf);
    reboot();
  case XU_CTL_STALL:
  default:
    Endpoint_ClearSETUP();
    Endpoint_StallTransaction();
    return;
  }
}

void EVENT_USB_Device_Reset(void) { xu_engine_session_reset(&engine); }

void EVENT_USB_Device_ConfigurationChanged(void) {
  xu_engine_session_reset(&engine);
  if (USB_Device_ConfigurationNumber) {
    configured = 1;
  }
  Endpoint_ConfigureEndpoint(XU_USB_EP_IN, EP_TYPE_BULK, XU_USB_BANK_BYTES,
                             XU_USB_BANKS);
  Endpoint_ConfigureEndpoint(XU_USB_EP_OUT, EP_TYPE_BULK, XU_USB_BANK_BYTES,
                             XU_USB_BANKS);
}

uint16_t CALLBACK_USB_GetDescriptor(const uint16_t wValue,
                                    const uint16_t wIndex,
                                    const void **const DescriptorAddress,
                                    uint8_t *const DescriptorMemorySpace) {
  (void)wIndex;
  xu_descriptor_t desc = xu_descriptor_lookup(wValue, &serial_descriptor);
  *DescriptorAddress = desc.addr;
  *DescriptorMemorySpace = desc.in_flash ? MEMSPACE_FLASH : MEMSPACE_RAM;
  return desc.size;
}

static void read_serial(void) {
  uint8_t serial[XU_SERIAL_BYTES];
  for (uint8_t i = 0; i < XU_SERIAL_BYTES; i++) {
    serial[i] = boot_signature_byte_get(SERIAL_SIGNATURE_ADDRESS + i);
  }
  xu_serial_build(&serial_descriptor, serial);
}

int main(void) {
  xu_hw_bus_init();
  clock_prescale_set(clock_div_1);
  /* After the bootloader's jump the vectors may still select the boot
   * section: move them back to 0. Interrupts stay off. */
  cli();
  MCUCR = (1 << IVCE);
  MCUCR = 0;
  reset_cause = MCUSR;
  MCUSR = 0;
  wdt_disable();
  if (xu_bootloop_start(&bootloop, reset_cause, XU_USB_TIMING_BOOTLOOP_LIMIT) ==
      XU_START_BOOTLOADER) {
    enter_bootloader();
  }
  wdt_enable(WDT_PRESCALE);
  xu_hw_timer_init();
  xu_engine_init(&engine, (uint32_t)XU_IMAGE_CAPS);
  xu_enum_guard_init(
      &enum_guard, 0,
      xu_ms_to_ticks(XU_USB_TIMING_ENUMERATION_GUARD_MS, XU_TICKS_PER_S));
  read_serial();
  USB_Init();
  for (;;) {
    wdt_reset();
    xu_usb_poll();
    if (USB_DeviceState == DEVICE_STATE_Configured &&
        xu_engine_poll(&engine, xu_hw_now())) {
      xu_bootloop_clear(&bootloop);
    }
    if (xu_enum_guard_update(&enum_guard, xu_hw_now(), configured)) {
      enter_bootloader();
    }
  }
}
