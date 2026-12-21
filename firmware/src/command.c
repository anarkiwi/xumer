#include "command.h"

#include "bus.h"
#include "xu_platform.h"

#define HEADER_BYTES XU_USB_COMMAND_HEADER_BYTES

_Static_assert(HEADER_BYTES == 16 + sizeof(uint32_t),
               "header ends with timeout");
_Static_assert(HEADER_BYTES + XU_USB_PARAMS_MAX_BYTES <= XU_USB_BANK_BYTES,
               "command must fit one OUT bank");
_Static_assert(XU_USB_STATUS_BYTES == 12 + sizeof(uint32_t),
               "status ends with detail");
_Static_assert(XU_USB_STATUS_BYTES <= XU_USB_BANK_BYTES,
               "status must fit one IN bank");

#define TAKES_OUT 1
#define GIVES_IN 2
#define TRACEABLE 4
#define CAP(name) (1UL << XU_CAPS_##name)
#define SNIFF_IN_MIN (3 * XU_TRACE_RECORD_BYTES)
#define XU_IEC_SA_NONE 0xFF
/* Device numbers fit LISTEN and TALK below UNLISTEN and UNTALK; a secondary
 * address fits 0x60 + sa, a channel fits OPEN and CLOSE. */
#define XU_IEC_DEVICE_MAX (XU_IEC_UNLISTEN - XU_IEC_LISTEN - 1)
#define XU_IEC_SECOND_MAX (0x7F - XU_IEC_SECOND)
#define XU_IEC_CHANNEL_MAX (0xFF - XU_IEC_OPEN)
#define XU_IEC_AFTER_MAX 2

typedef struct {
  uint8_t op;
  uint8_t plen;
  uint8_t dirs;
  uint32_t caps;
} xu_op_info_t;

static const xu_op_info_t op_table[] XU_PROGMEM = {
    {XU_OPS_ECHO, 0, TAKES_OUT | GIVES_IN, CAP(ECHO)},
    {XU_OPS_BUS_RESET, 4, TRACEABLE, CAP(BUS_RESET)},
    {XU_OPS_LINES_SET, 2, TRACEABLE, CAP(RAW)},
    {XU_OPS_LINES_WAIT, 2, TRACEABLE, CAP(RAW)},
    {XU_OPS_RELEASE_TIME, 3, TRACEABLE, CAP(RELEASE_TIME)},
    {XU_OPS_IEC_LISTEN, 2, TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_TALK, 2, TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_UNLISTEN, 0, TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_UNTALK, 0, TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_OPEN, 2, TAKES_OUT | TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_CLOSE, 2, TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_WRITE, 0, TAKES_OUT | TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_READ, 0, GIVES_IN | TRACEABLE, CAP(IEC)},
    {XU_OPS_IEC_ATN, 1, TAKES_OUT | TRACEABLE, CAP(IEC)},
    {XU_OPS_FAST_OPEN, 0, TRACEABLE, CAP(XB) | CAP(SRQ)},
    {XU_OPS_FAST_CLOSE, 0, TRACEABLE, CAP(XB) | CAP(SRQ)},
    {XU_OPS_XB_READ, 0, GIVES_IN, CAP(XB)},
    {XU_OPS_XB_WRITE, 0, TAKES_OUT, CAP(XB)},
    {XU_OPS_SRQ_READ, 0, GIVES_IN, CAP(SRQ)},
    {XU_OPS_SRQ_WRITE, 0, TAKES_OUT, CAP(SRQ)},
    {XU_OPS_SRQ_STREAM, 0, GIVES_IN, CAP(STREAM)},
    {XU_OPS_SNIFF, 4, GIVES_IN, CAP(TRACE_SNIFF)},
};

#define OP_COUNT (sizeof(op_table) / sizeof(op_table[0]))

uint16_t xu_get16(const uint8_t *p) {
  return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

uint32_t xu_get32(const uint8_t *p) {
  return xu_get16(p) | ((uint32_t)xu_get16(p + 2) << 16);
}

void xu_put16(uint8_t *p, uint16_t v) {
  p[0] = (uint8_t)(v & 0xFF);
  p[1] = (uint8_t)(v >> 8);
}

void xu_put32(uint8_t *p, uint32_t v) {
  xu_put16(p, (uint16_t)(v & 0xFFFF));
  xu_put16(p + 2, (uint16_t)(v >> 16));
}

uint8_t xu_version_matches(uint16_t w_value) {
  return w_value == ((XU_PROTOCOL_MAJOR << 8) | XU_PROTOCOL_MINOR);
}

static const xu_op_info_t *op_info(uint8_t op) {
  for (uint8_t i = 0; i < OP_COUNT; i++) {
    if (XU_PGM_BYTE(&op_table[i].op) == op) {
      return &op_table[i];
    }
  }
  return 0;
}

uint8_t xu_op_known(uint8_t op) { return op_info(op) != 0; }

static uint8_t lines_params_ok(const xu_cmd_t *c) {
  return !(c->params[0] & ~XU_LINES_ALL) && !(c->params[1] & ~XU_LINES_ALL);
}

static uint8_t sa_ok(uint8_t sa, uint8_t max, uint8_t none_ok) {
  return sa <= max || (none_ok && sa == XU_IEC_SA_NONE);
}

static uint8_t params_ok(const xu_cmd_t *c) {
  switch (c->op) {
  case XU_OPS_IEC_LISTEN:
  case XU_OPS_IEC_TALK:
    return c->params[0] <= XU_IEC_DEVICE_MAX &&
           sa_ok(c->params[1], XU_IEC_SECOND_MAX, 1);
  case XU_OPS_IEC_OPEN:
  case XU_OPS_IEC_CLOSE:
    return c->params[0] <= XU_IEC_DEVICE_MAX &&
           sa_ok(c->params[1], XU_IEC_CHANNEL_MAX, 0);
  case XU_OPS_IEC_ATN:
    return c->params[0] <= XU_IEC_AFTER_MAX;
  case XU_OPS_LINES_SET:
  case XU_OPS_LINES_WAIT:
    return lines_params_ok(c);
  case XU_OPS_RELEASE_TIME:
    return c->params[0] < XU_LINE_COUNT;
  case XU_OPS_SNIFF: {
    uint32_t ms = xu_get32(c->params);
    return ms >= 1 && ms <= XU_TRACE_SNIFF_DURATION_MAX_MS &&
           c->in_len >= SNIFF_IN_MIN;
  }
  default:
    return 1;
  }
}

uint8_t xu_cmd_decode(const uint8_t *buf, uint8_t len, xu_cmd_t *cmd) {
  xu_cmd_t c = {0};
  if (len >= 2) {
    c.magic = xu_get16(buf);
  }
  if (len >= 3) {
    c.op = buf[2];
  }
  if (len >= 4) {
    c.flags = buf[3];
  }
  if (len >= 6) {
    c.tag = xu_get16(buf + 4);
  }
  if (len >= 7) {
    c.plen = buf[6];
  }
  if (len >= 12) {
    c.out_len = xu_get32(buf + 8);
  }
  if (len >= 16) {
    c.in_len = xu_get32(buf + 12);
  }
  if (len >= HEADER_BYTES) {
    c.timeout_ms = xu_get32(buf + 16);
  }
  for (uint8_t i = 0; i < XU_USB_PARAMS_MAX_BYTES && HEADER_BYTES + i < len;
       i++) {
    c.params[i] = buf[HEADER_BYTES + i];
  }
  *cmd = c;
  const xu_op_info_t *info = op_info(c.op);
  if (len < HEADER_BYTES || c.magic != XU_USB_COMMAND_MAGIC ||
      c.plen > XU_USB_PARAMS_MAX_BYTES || len != HEADER_BYTES + c.plen ||
      !info || c.timeout_ms < XU_USB_TIMEOUT_MIN_MS ||
      c.timeout_ms > XU_USB_TIMEOUT_MAX_MS ||
      (c.out_len != 0 && c.in_len != 0 && c.op != XU_OPS_ECHO &&
       !(c.flags & XU_FLAG(TRACE)))) {
    return XU_STATUS_BAD_REQUEST;
  }
  if (c.plen != XU_PGM_BYTE(&info->plen) ||
      (c.out_len && !(XU_PGM_BYTE(&info->dirs) & TAKES_OUT)) ||
      !params_ok(&c)) {
    return XU_STATUS_BAD_REQUEST;
  }
  if ((c.flags & XU_FLAG(TRACE)) && (XU_PGM_BYTE(&info->dirs) & TRACEABLE) &&
      c.in_len < SNIFF_IN_MIN) {
    return XU_STATUS_BAD_REQUEST;
  }
  return XU_STATUS_OK;
}

uint8_t xu_cmd_verdict(const xu_cmd_t *cmd, uint8_t decoded,
                       const xu_session_t *session, uint32_t caps) {
  if (!session->identified) {
    return XU_STATUS_NOT_IDENTIFIED;
  }
  if (!session->version_ok) {
    return XU_STATUS_VERSION;
  }
  if (decoded != XU_STATUS_OK) {
    return decoded;
  }
  const xu_op_info_t *info = op_info(cmd->op);
  if (!info) {
    return XU_STATUS_BAD_REQUEST;
  }
  if (!(XU_PGM_DWORD(&info->caps) & caps)) {
    return XU_STATUS_NOT_SUPPORTED;
  }
  if ((cmd->flags & XU_FLAG(TRACE)) &&
      (!(XU_PGM_BYTE(&info->dirs) & TRACEABLE) ||
       !(caps & CAP(TRACE_ACTIVE)))) {
    return XU_STATUS_NOT_SUPPORTED;
  }
  uint8_t clk2 = (cmd->flags & XU_FLAG(CLK2)) != 0;
  if ((cmd->op == XU_OPS_SRQ_STREAM && !clk2) ||
      ((cmd->op == XU_OPS_XB_READ || cmd->op == XU_OPS_XB_WRITE) && clk2)) {
    return XU_STATUS_NOT_SUPPORTED;
  }
  return XU_STATUS_OK;
}

uint32_t xu_cmd_timeout_ms(const xu_cmd_t *cmd) {
  if (cmd->timeout_ms < XU_USB_TIMEOUT_MIN_MS) {
    return XU_USB_TIMEOUT_MIN_MS;
  }
  return cmd->timeout_ms > XU_USB_TIMEOUT_MAX_MS ? XU_USB_TIMEOUT_MAX_MS
                                                 : cmd->timeout_ms;
}

void xu_status_pack(uint8_t out[XU_USB_STATUS_BYTES], const xu_cmd_t *cmd,
                    uint8_t code, uint8_t flags, uint8_t lines, uint32_t count,
                    uint32_t detail) {
  xu_put16(out, XU_USB_STATUS_MAGIC);
  out[2] = cmd->op;
  out[3] = code;
  xu_put16(out + 4, cmd->tag);
  out[6] = flags;
  out[7] = lines;
  xu_put32(out + 8, count);
  xu_put32(out + 12, detail);
}
