/* Drives the engine through the fake hardware, as the USB loop would. */
#ifndef XU_HARNESS_H
#define XU_HARNESS_H

#include <stdint.h>

#include "engine.h"
#include "xu_image.h"

#define HARNESS_FULL ((uint32_t)XU_CAPS_FULL_IMAGE_MASK)
#define HARNESS_PROTOCOL ((XU_PROTOCOL_MAJOR << 8) | XU_PROTOCOL_MINOR)
#define HARNESS_TAG 0x4321

extern xu_engine_t engine;
extern uint32_t now;

void command(uint8_t op, uint8_t flags, const uint8_t *params, uint8_t plen,
             uint32_t out_len, uint32_t in_len, uint32_t timeout_ms);
void setup(uint32_t caps);
/* Poll until a command completes; returns the polls taken, 0 if none did. */
unsigned run(unsigned limit);
/* As run, with the tick time following the fake's fine time, which the
 * command's waits advance. */
unsigned run_timed(unsigned limit);
const uint8_t *status(void);
uint32_t detail(void);
uint32_t count(void);

#endif
