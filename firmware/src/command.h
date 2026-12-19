/* Bulk command framing (docs/spec/usb.md#bulk-framing): header decoding, the
 * status precedence and the status block. */
#ifndef XU_COMMAND_H
#define XU_COMMAND_H

#include <stdint.h>

#include "xumer_spec.h"

#define XU_FLAG(name) (1U << XU_FLAGS_##name)

typedef struct {
  uint16_t magic;
  uint8_t op;
  uint8_t flags;
  uint16_t tag;
  uint8_t plen;
  uint32_t out_len;
  uint32_t in_len;
  uint32_t timeout_ms;
  uint8_t params[XU_USB_PARAMS_MAX_BYTES];
} xu_cmd_t;

typedef struct {
  uint8_t identified;
  uint8_t version_ok;
} xu_session_t;

/* Whether identify's wValue names exactly this protocol version. */
uint8_t xu_version_matches(uint16_t w_value);

/* Decode a command packet. Returns ok or bad_request; fields that the
 * packet holds are filled either way, others are 0. */
uint8_t xu_cmd_decode(const uint8_t *buf, uint8_t len, xu_cmd_t *cmd);

uint8_t xu_op_known(uint8_t op);

/* The status code for a decoded command in an image with these caps. */
uint8_t xu_cmd_verdict(const xu_cmd_t *cmd, uint8_t decoded,
                       const xu_session_t *session, uint32_t caps);

/* The command's timeout in ms, clamped into the header's range. */
uint32_t xu_cmd_timeout_ms(const xu_cmd_t *cmd);

uint16_t xu_get16(const uint8_t *p);
uint32_t xu_get32(const uint8_t *p);
void xu_put16(uint8_t *p, uint16_t v);
void xu_put32(uint8_t *p, uint32_t v);

void xu_status_pack(uint8_t out[XU_USB_STATUS_BYTES], const xu_cmd_t *cmd,
                    uint8_t code, uint8_t flags, uint8_t lines, uint32_t count,
                    uint32_t detail);

#endif
