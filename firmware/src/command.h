/* Bulk command framing (docs/spec/usb.md#bulk-framing) and the command
 * engine of an image whose ops are all unsupported. */
#ifndef XU_COMMAND_H
#define XU_COMMAND_H

#include <stdint.h>

#include "xumer_spec.h"

/* timeout_ms range of the command header (docs/spec/usb.md#command). */
#define XU_TIMEOUT_MAX_MS 3600000UL

typedef struct {
  uint16_t magic;
  uint8_t op;
  uint8_t flags;
  uint16_t tag;
  uint8_t plen;
  uint32_t out_len;
  uint32_t in_len;
  uint32_t timeout_ms;
} xu_cmd_t;

typedef struct {
  uint8_t identified;
  uint8_t version_ok;
} xu_session_t;

typedef enum {
  XU_BULK_IDLE,
  XU_BULK_DISCARD,
  XU_BULK_TERMINATE,
  XU_BULK_STATUS,
} xu_bulk_state_t;

typedef enum {
  XU_BULK_NONE,
  XU_BULK_SEND_ZLP,
  XU_BULK_SEND_STATUS,
} xu_bulk_action_t;

typedef struct {
  xu_bulk_state_t state;
  xu_cmd_t cmd;
  uint8_t code;
  uint32_t remaining;
  uint32_t start;
  uint32_t limit;
  uint8_t status[XU_USB_STATUS_BYTES];
} xu_bulk_t;

/* Decode a command packet. Returns ok or bad_request; fields that the
 * packet holds are filled either way, others are 0. */
uint8_t xu_cmd_decode(const uint8_t *buf, uint8_t len, xu_cmd_t *cmd);

uint8_t xu_op_known(uint8_t op);

/* The status code for a decoded command in this image. */
uint8_t xu_cmd_verdict(const xu_cmd_t *cmd, uint8_t decoded,
                       const xu_session_t *session);

void xu_status_pack(uint8_t out[XU_USB_STATUS_BYTES], const xu_cmd_t *cmd,
                    uint8_t code, uint32_t count, uint32_t detail);

void xu_bulk_reset(xu_bulk_t *bulk);

/* A command packet arrived while idle. now is in clock ticks. */
void xu_bulk_command(xu_bulk_t *bulk, const uint8_t *buf, uint8_t len,
                     const xu_session_t *session, uint32_t now,
                     uint32_t ticks_per_s);

/* OUT data of len bytes arrived while discarding. */
void xu_bulk_out_data(xu_bulk_t *bulk, uint16_t len);

/* Whether the engine reads the OUT endpoint in its current state. */
uint8_t xu_bulk_wants_out(const xu_bulk_t *bulk);

xu_bulk_action_t xu_bulk_step(xu_bulk_t *bulk, uint32_t now);

/* The packet asked for by the last step was sent. Returns 1 when that
 * completed the command (its status block went out). */
uint8_t xu_bulk_sent(xu_bulk_t *bulk);

/* Abort: fill the abort reply and return to idle. */
void xu_bulk_abort(xu_bulk_t *bulk, uint8_t reply[XU_USB_ABORT_REPLY_BYTES]);

#endif
