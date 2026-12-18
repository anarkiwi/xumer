#include "command.h"

#include "guards.h"

#define HEADER_BYTES XU_USB_COMMAND_HEADER_BYTES

static uint16_t get16(const uint8_t *p) {
  return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t get32(const uint8_t *p) {
  return get16(p) | ((uint32_t)get16(p + 2) << 16);
}

static void put16(uint8_t *p, uint16_t v) {
  p[0] = (uint8_t)(v & 0xFF);
  p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v) {
  put16(p, (uint16_t)(v & 0xFFFF));
  put16(p + 2, (uint16_t)(v >> 16));
}

uint8_t xu_op_known(uint8_t op) {
#define XU_KNOWN(value)                                                        \
  if (op == (value)) {                                                         \
    return 1;                                                                  \
  }
  XU_OPS_FOREACH(XU_KNOWN)
#undef XU_KNOWN
  return 0;
}

uint8_t xu_cmd_decode(const uint8_t *buf, uint8_t len, xu_cmd_t *cmd) {
  xu_cmd_t c = {0};
  if (len >= 2) {
    c.magic = get16(buf);
  }
  if (len >= 3) {
    c.op = buf[2];
  }
  if (len >= 4) {
    c.flags = buf[3];
  }
  if (len >= 6) {
    c.tag = get16(buf + 4);
  }
  if (len >= 7) {
    c.plen = buf[6];
  }
  if (len >= 12) {
    c.out_len = get32(buf + 8);
  }
  if (len >= 16) {
    c.in_len = get32(buf + 12);
  }
  if (len >= HEADER_BYTES) {
    c.timeout_ms = get32(buf + 16);
  }
  *cmd = c;
  if (len < HEADER_BYTES || c.magic != XU_USB_COMMAND_MAGIC ||
      c.plen > XU_USB_PARAMS_MAX_BYTES || len != HEADER_BYTES + c.plen ||
      !xu_op_known(c.op) || c.timeout_ms == 0 ||
      c.timeout_ms > XU_TIMEOUT_MAX_MS ||
      (c.out_len != 0 && c.in_len != 0 && c.op != XU_OPS_ECHO)) {
    return XU_STATUS_BAD_REQUEST;
  }
  return XU_STATUS_OK;
}

uint8_t xu_cmd_verdict(const xu_cmd_t *cmd, uint8_t decoded,
                       const xu_session_t *session) {
  (void)cmd;
  if (!session->identified) {
    return XU_STATUS_NOT_IDENTIFIED;
  }
  if (!session->version_ok) {
    return XU_STATUS_VERSION;
  }
  if (decoded != XU_STATUS_OK) {
    return decoded;
  }
  return XU_STATUS_NOT_SUPPORTED;
}

void xu_status_pack(uint8_t out[XU_USB_STATUS_BYTES], const xu_cmd_t *cmd,
                    uint8_t code, uint32_t count, uint32_t detail) {
  put16(out, XU_USB_STATUS_MAGIC);
  out[2] = cmd->op;
  out[3] = code;
  put16(out + 4, cmd->tag);
  out[6] = 0;
  out[7] = 0;
  put32(out + 8, count);
  put32(out + 12, detail);
}

void xu_bulk_reset(xu_bulk_t *bulk) {
  xu_bulk_t idle = {0};
  *bulk = idle;
}

static uint32_t clamp_timeout(uint32_t ms) {
  if (ms == 0) {
    return 1;
  }
  return ms > XU_TIMEOUT_MAX_MS ? XU_TIMEOUT_MAX_MS : ms;
}

void xu_bulk_command(xu_bulk_t *bulk, const uint8_t *buf, uint8_t len,
                     const xu_session_t *session, uint32_t now,
                     uint32_t ticks_per_s) {
  uint8_t decoded = xu_cmd_decode(buf, len, &bulk->cmd);
  uint32_t ms = clamp_timeout(bulk->cmd.timeout_ms);
  bulk->code = xu_cmd_verdict(&bulk->cmd, decoded, session);
  bulk->remaining = bulk->cmd.out_len;
  bulk->start = now;
  bulk->limit = xu_ms_to_ticks(ms, ticks_per_s);
  bulk->state = XU_BULK_DISCARD;
}

void xu_bulk_out_data(xu_bulk_t *bulk, uint16_t len) {
  if (bulk->state != XU_BULK_DISCARD) {
    return;
  }
  bulk->remaining = len >= bulk->remaining ? 0 : bulk->remaining - len;
}

uint8_t xu_bulk_wants_out(const xu_bulk_t *bulk) {
  return bulk->state == XU_BULK_IDLE || bulk->state == XU_BULK_DISCARD;
}

static void finish(xu_bulk_t *bulk) {
  xu_status_pack(bulk->status, &bulk->cmd, bulk->code, 0, 0);
  bulk->state = bulk->cmd.in_len ? XU_BULK_TERMINATE : XU_BULK_STATUS;
}

xu_bulk_action_t xu_bulk_step(xu_bulk_t *bulk, uint32_t now) {
  if (bulk->state == XU_BULK_DISCARD) {
    if (bulk->remaining == 0) {
      finish(bulk);
    } else if (now - bulk->start >= bulk->limit) {
      bulk->code = XU_STATUS_TIMEOUT;
      finish(bulk);
    }
  }
  if (bulk->state == XU_BULK_TERMINATE) {
    return XU_BULK_SEND_ZLP;
  }
  if (bulk->state == XU_BULK_STATUS) {
    return XU_BULK_SEND_STATUS;
  }
  return XU_BULK_NONE;
}

uint8_t xu_bulk_sent(xu_bulk_t *bulk) {
  if (bulk->state == XU_BULK_TERMINATE) {
    bulk->state = XU_BULK_STATUS;
    return 0;
  }
  if (bulk->state == XU_BULK_STATUS) {
    bulk->state = XU_BULK_IDLE;
    return 1;
  }
  return 0;
}

void xu_bulk_abort(xu_bulk_t *bulk, uint8_t reply[XU_USB_ABORT_REPLY_BYTES]) {
  uint8_t running = bulk->state != XU_BULK_IDLE;
  put16(reply, running ? bulk->cmd.tag : 0);
  reply[2] = running ? bulk->cmd.op : 0;
  reply[3] = running;
  put32(reply + 4, 0);
  xu_bulk_reset(bulk);
}
