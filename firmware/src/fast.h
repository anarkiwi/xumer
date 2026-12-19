/* The fast transports (docs/spec/transports.md): constants shared by the timed
 * sections (fast.S) and the C side, and the engine's XB and SRQ ops. */
#ifndef XU_FAST_H
#define XU_FAST_H

#include "xumer_spec.h"

#define XU_FAST_F16 (XU_BOARD_CPU_HZ / 1000000)
#define XU_FAST_SLICE_CLOCKS (XU_BUDGETS_SLICE_MS * (XU_BOARD_CPU_HZ / 1000))
#define XU_FAST_SLICE_POLLS                                                    \
  ((XU_FAST_SLICE_CLOCKS + XU_BUDGETS_POLL_CLOCKS - 1) / XU_BUDGETS_POLL_CLOCKS)
#define XU_FAST_GRACE_POLLS(f)                                                 \
  ((XU_BUDGETS_GRACE_CYCLES * (f) + XU_BUDGETS_POLL_CLOCKS - 1) /              \
   XU_BUDGETS_POLL_CLOCKS)
#define XU_FAST_GRACE_POLLS_F16 XU_FAST_GRACE_POLLS(XU_FAST_F16)
#define XU_FAST_GRACE_POLLS_F8 XU_FAST_GRACE_POLLS(XU_FAST_F16 / 2)

#ifndef __ASSEMBLER__
#include <stdint.h>

#include "engine.h"

uint8_t xu_xb_read_loop(uint8_t n);
uint8_t xu_xb_write_loop(const uint8_t *buf, uint8_t n);
uint8_t xu_srq_read_f16_loop(uint8_t n);
uint8_t xu_srq_read_f8_loop(uint8_t n);
uint8_t xu_srq_write_f16_loop(const uint8_t *buf, uint8_t n);
uint8_t xu_srq_write_f8_loop(const uint8_t *buf, uint8_t n);

/* Whether the engine runs op here. */
uint8_t xu_fast_op(uint8_t op);

/* Advance the running fast op. */
void xu_fast_run(xu_engine_t *e, uint32_t now);
#endif

#endif
