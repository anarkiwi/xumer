/* The UEINTX value that hands the current IN bank to USB
 * (docs/spec/usb.md#in-banks). FIFOCON and TXINI are written 0. KILLBK,
 * the IN meaning of the RXOUTI bit, is written 0: 1 kills the last loaded
 * bank. The other flags are written 1, which leaves them as they are. */
#ifndef XU_IN_BANK_H
#define XU_IN_BANK_H
#include <avr/io.h>

#define XU_UEINTX_SEND (0xFF & ~((1 << FIFOCON) | (1 << TXINI) | (1 << RXOUTI)))

#endif
