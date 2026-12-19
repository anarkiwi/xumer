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
#define XU_FAST_GAP_POLLS                                                      \
  ((XU_BUDGETS_STREAM_GAP_US * XU_FAST_F16 +                                   \
    XU_BUDGETS_STREAM_FALL_POLL_CLOCKS - 1) /                                  \
   XU_BUDGETS_STREAM_FALL_POLL_CLOCKS)
#define XU_FAST_MISS 0xFF
#define XU_FAST_UNITS_MAX 0xFFFFFFUL

/* Offsets in xu_stream_t, for the stream loop. */
#define XU_STREAM_ST_UNITS 0
#define XU_STREAM_ST_BITMAP 3
#define XU_STREAM_ST_SEQ 10
#define XU_STREAM_ST_POS 11
#define XU_STREAM_ST_META 12
#define XU_STREAM_ST_LAST 16

#ifndef __ASSEMBLER__
#include <stdint.h>

#include "engine.h"

uint8_t xu_xb_read_loop(uint8_t n);
uint8_t xu_xb_write_loop(const uint8_t *buf, uint8_t n);
uint8_t xu_srq_read_f16_loop(uint8_t n);
uint8_t xu_srq_read_f8_loop(uint8_t n);
uint8_t xu_srq_write_f16_loop(const uint8_t *buf, uint8_t n);
uint8_t xu_srq_write_f8_loop(const uint8_t *buf, uint8_t n);

uint8_t xu_srq_stream_loop(xu_stream_t *s);

/* Whether the engine runs op here. */
uint8_t xu_fast_op(uint8_t op);

/* Advance the running fast op. */
void xu_fast_run(xu_engine_t *e, uint32_t now);
#endif

#endif
