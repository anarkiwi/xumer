/* AVR-only parts of the hardware layer used by main.c. */
#ifndef XU_HW_AVR_H
#define XU_HW_AVR_H

#include <stdint.h>

/* Every IEC output released and the LED off; the first thing at start. */
void xu_hw_bus_init(void);

/* Every pin the firmware uses back to its reset state: input, no pull-up. */
void xu_hw_bus_release_all(void);

void xu_hw_timer_init(void);

/* Ticks of the coarse clock (XU_TICKS_PER_S). */
uint32_t xu_hw_now(void);

#endif
