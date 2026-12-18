/* xumer minimal image: USB identity, identify, enter_dfu, reboot, abort and
 * the two start-up guards. Every bulk command answers not_supported, and no
 * IEC pin is touched. Interrupts stay disabled; USB is polled. */
#include <avr/boot.h>
#include <avr/interrupt.h>
#include <avr/io.h>
#include <avr/power.h>
#include <avr/wdt.h>
#include <util/delay.h>

#include <LUFA/Drivers/USB/USB.h>

#include "command.h"
#include "control.h"
#include "descriptors.h"
#include "guards.h"
#include "identify.h"
#include "usb_poll.h"
#include "xu_image.h"
#include "xumer_spec.h"

/* Timer 1 runs from the CPU clock divided by 1024 (CS12 and CS10). */
#define TIMER1_DIVIDER 1024UL
#define TICKS_PER_S (XU_BOARD_CPU_HZ / TIMER1_DIVIDER)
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
_Static_assert(XU_BOARD_CPU_HZ % TIMER1_DIVIDER == 0,
               "timer ticks must be whole per second");

static xu_bootloop_t bootloop __attribute__((section(".noinit")));
static xu_serial_descriptor_t serial_descriptor;
static xu_session_t session;
static xu_bulk_t bulk;
static xu_clock_t clock;
static xu_enum_guard_t enum_guard;
static uint8_t reset_cause;
static uint8_t configured;

static uint32_t now(void) { return xu_clock_advance(&clock, TCNT1); }

static void bulk_endpoints_reset(void) {
  Endpoint_ResetEndpoint(XU_USB_EP_IN);
  Endpoint_ResetEndpoint(XU_USB_EP_OUT);
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

static void enter_bootloader(void) __attribute__((noreturn));
static void enter_bootloader(void) {
  cli();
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
  uint32_t start = now();
  uint32_t limit =
      xu_ms_to_ticks(XU_USB_TIMING_CONTROL_SERVICE_MAX_MS, TICKS_PER_S);
  while (!Endpoint_IsINReady() && now() - start < limit) {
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
    bulk_endpoints_reset();
    xu_bulk_reset(&bulk);
    enter_bootloader();
  case XU_CTL_IDENTIFY:
    session.identified = 1;
    session.version_ok = (setup.w_value >> 8) == XU_PROTOCOL_MAJOR;
    xu_identify_fill(buf, reset_cause);
    reply(buf, XU_USB_IDENTIFY_BYTES);
    return;
  case XU_CTL_ABORT:
    if (bulk.state != XU_BULK_IDLE) {
      bulk_endpoints_reset();
    }
    xu_bulk_abort(&bulk, buf);
    reply(buf, XU_USB_ABORT_REPLY_BYTES);
    return;
  case XU_CTL_REBOOT:
    finish_out_request();
    reboot();
  case XU_CTL_LINES:
  case XU_CTL_STALL:
  default:
    Endpoint_ClearSETUP();
    Endpoint_StallTransaction();
    return;
  }
}

static void session_reset(void) {
  session.identified = 0;
  session.version_ok = 0;
  xu_bulk_reset(&bulk);
}

void EVENT_USB_Device_Reset(void) { session_reset(); }

void EVENT_USB_Device_ConfigurationChanged(void) {
  session_reset();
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

static void bulk_read_out(void) {
  Endpoint_SelectEndpoint(XU_USB_EP_OUT);
  if (!Endpoint_IsOUTReceived()) {
    return;
  }
  uint16_t count = Endpoint_BytesInEndpoint();
  if (bulk.state == XU_BULK_IDLE) {
    uint8_t packet[XU_USB_BANK_BYTES];
    uint8_t len = count > sizeof(packet) ? sizeof(packet) : (uint8_t)count;
    for (uint8_t i = 0; i < len; i++) {
      packet[i] = Endpoint_Read_8();
    }
    Endpoint_ClearOUT();
    xu_bulk_command(&bulk, packet, len, &session, now(), TICKS_PER_S);
  } else {
    Endpoint_ClearOUT();
    xu_bulk_out_data(&bulk, count);
  }
}

static void bulk_service(void) {
  if (USB_DeviceState != DEVICE_STATE_Configured) {
    return;
  }
  if (xu_bulk_wants_out(&bulk)) {
    bulk_read_out();
  }
  xu_bulk_action_t action = xu_bulk_step(&bulk, now());
  if (action != XU_BULK_NONE) {
    Endpoint_SelectEndpoint(XU_USB_EP_IN);
    if (Endpoint_IsINReady()) {
      if (action == XU_BULK_SEND_STATUS) {
        for (uint8_t i = 0; i < XU_USB_STATUS_BYTES; i++) {
          Endpoint_Write_8(bulk.status[i]);
        }
      }
      Endpoint_ClearIN();
      if (xu_bulk_sent(&bulk)) {
        xu_bootloop_clear(&bootloop);
      }
    }
  }
  Endpoint_SelectEndpoint(ENDPOINT_CONTROLEP);
}

static void read_serial(void) {
  uint8_t serial[XU_SERIAL_BYTES];
  for (uint8_t i = 0; i < XU_SERIAL_BYTES; i++) {
    serial[i] = boot_signature_byte_get(SERIAL_SIGNATURE_ADDRESS + i);
  }
  xu_serial_build(&serial_descriptor, serial);
}

int main(void) {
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
  TCCR1A = 0;
  TCCR1B = (1 << CS12) | (1 << CS10);
  xu_clock_init(&clock, TCNT1);
  xu_enum_guard_init(
      &enum_guard, 0,
      xu_ms_to_ticks(XU_USB_TIMING_ENUMERATION_GUARD_MS, TICKS_PER_S));
  read_serial();
  session_reset();
  USB_Init();
  for (;;) {
    wdt_reset();
    xu_usb_poll();
    bulk_service();
    if (xu_enum_guard_update(&enum_guard, now(), configured)) {
      enter_bootloader();
    }
  }
}
