/* Constants shared by the timed sections (timed.S) and the C code. */
#ifndef XU_TIMED_H
#define XU_TIMED_H

#include "xumer_spec.h"

/* release_time's bound is one 16-bit span of clocks (docs/spec/iec.md). */
#define XU_RELEASE_MAX_CLOCKS 65536
#define XU_RELEASE_POLLS                                                       \
  ((XU_RELEASE_MAX_CLOCKS + XU_BUDGETS_POLL_CLOCKS - 1) /                      \
   XU_BUDGETS_POLL_CLOCKS)

#ifndef __ASSEMBLER__
#include <stdint.h>

uint16_t xu_release_atn(void);
uint16_t xu_release_clk(void);
uint16_t xu_release_data(void);
uint16_t xu_release_srq(void);
uint16_t xu_release_reset(void);
void xu_sniff_loop(void *state);

/* The sniff loop's index to [lines] table, at a 256-byte boundary. */
extern uint8_t xu_sniff_table[256];
#endif

#endif
