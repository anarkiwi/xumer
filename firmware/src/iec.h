/* The ops that run on fine time: bus_reset, the raw ops and the IEC ops
 * (docs/spec/iec.md), with their active trace (docs/spec/trace.md). */
#ifndef XU_IEC_H
#define XU_IEC_H

#include <stdint.h>

#include "engine.h"

/* Whether an op runs on fine time and may be traced actively. */
uint8_t xu_line_op(uint8_t op);

/* Whether an op is an IEC op, which keeps a held role. */
uint8_t xu_iec_op(uint8_t op);

/* The adapter outputs a held IEC role keeps asserted. */
uint8_t xu_role_lines(uint8_t role);

/* Start an accepted line op: fine time, the trace's first records, and the
 * outputs it starts from. */
void xu_line_start(xu_engine_t *e);

/* Advance the running line op. */
void xu_line_run(xu_engine_t *e, uint32_t now);

#endif
