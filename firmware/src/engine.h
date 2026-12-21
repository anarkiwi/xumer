/* The bulk command engine (docs/spec/usb.md#bulk-framing) and the ops of the
 * image's capability bits (docs/spec/iec.md, docs/spec/trace.md). */
#ifndef XU_ENGINE_H
#define XU_ENGINE_H

#include <stdint.h>

#include "command.h"
#include "timed.h"
#include "xumer_spec.h"

#define XU_TIMER_DIVIDER 64UL
#define XU_TICKS_PER_S (XU_BOARD_CPU_HZ / XU_TIMER_DIVIDER)
#define XU_US_PER_TICK (1000000UL / XU_TICKS_PER_S)
#define XU_TICKS_PER_MS (XU_TICKS_PER_S / 1000UL)
#define XU_CLOCKS_PER_US (XU_BOARD_CPU_HZ / 1000000UL)
/* Timer 1 at the CPU clock wraps every 65536 clocks; the duration counts
 * wraps: ms * 16000 / 65536 = ms * 125 / 512. */
#define XU_SNIFF_WRAP_NUM 125UL
#define XU_SNIFF_WRAP_DEN 512UL
#define XU_SNIFF_BUDGET_MAX 0xFFFFFFUL

#define XU_IEC_PROG 8
#define XU_IEC_CMD 4

typedef enum {
  XU_ROLE_NONE,
  XU_ROLE_TALKER,
  XU_ROLE_LISTENER,
} xu_role_t;

/* Active trace state (docs/spec/trace.md#active-trace). */
typedef struct {
  uint8_t on;
  uint8_t end;
  uint8_t pending;
  uint8_t lines;
  uint8_t outputs;
  uint32_t wraps;
  uint32_t left;
} xu_trace_t;

/* A running IEC op: its segments, command bytes, OUT bytes and byte state. */
typedef struct {
  uint8_t prog[XU_IEC_PROG];
  uint8_t pc;
  uint8_t cmd[XU_IEC_CMD];
  uint8_t cmd_i;
  uint8_t seg_left;
  uint8_t buf[XU_USB_BANK_BYTES];
  uint8_t buf_len;
  uint8_t buf_i;
  uint8_t holdoff;
  uint8_t byte;
  uint8_t eoi;
  uint8_t seen;
  uint32_t t_seen;
  uint32_t t_mark;
  uint32_t t_rise;
  uint8_t rising;
} xu_iec_t;

/* The capture stream. The loop's state: in, the data units it may send;
 * out, the data units left, the unit's bitmap, seq and position, the
 * metadata count and the last byte's metadata bit (counts low byte first).
 * Then the tail: end code, ATN stop state, unit drain position and counts. */
typedef struct xu_stream {
  uint8_t units[3];
  uint8_t bitmap[XU_STREAM_BITMAP_BYTES];
  uint8_t seq;
  uint8_t pos;
  uint8_t meta[4];
  uint8_t last;
  uint8_t end;
  uint8_t atn;
  uint8_t tail;
  uint8_t terminal;
  uint32_t payload;
  uint32_t metas;
  uint32_t sent;
  uint32_t atn_start;
  uint32_t quiet_start;
} xu_stream_t;

typedef enum {
  XU_ENG_IDLE,
  XU_ENG_DISCARD,
  XU_ENG_RUN,
  XU_ENG_FLUSH,
  XU_ENG_ZLP,
  XU_ENG_STATUS,
} xu_eng_state_t;

typedef struct {
  xu_eng_state_t state;
  uint8_t phase;
  xu_cmd_t cmd;
  uint8_t code;
  uint8_t outputs;
  uint8_t flags;
  uint8_t bank_fill;
  uint32_t caps;
  uint32_t out_left;
  uint32_t drop;
  uint32_t in_sent;
  uint32_t count;
  uint32_t detail;
  uint32_t start;
  uint32_t limit;
  uint32_t mark;
  uint32_t aux;
  xu_session_t session;
  uint8_t role;
  uint8_t bus_ended;
  uint32_t bus_end;
  /* Packet staging, traced line operations and fast transports are exclusive.
   */
  union {
    uint8_t packet[XU_USB_BANK_BYTES];
    struct {
      xu_trace_t trace;
      xu_iec_t iec;
    };
    struct {
      uint8_t burst[XU_BUDGETS_BURST_BYTES];
      uint8_t staged;
      xu_stream_t stream;
    };
  };
  uint8_t status[XU_USB_STATUS_BYTES];
} xu_engine_t;

/* A new engine with every output released. */
void xu_engine_init(xu_engine_t *e, uint32_t caps);

/* USB reset or configuration change: forget identify, drop the command and
 * release every output. */
void xu_engine_session_reset(xu_engine_t *e);

void xu_engine_identify(xu_engine_t *e, uint16_t w_value);

/* Advance the engine at tick now. Returns 1 when a command's status block
 * went out. */
uint8_t xu_engine_poll(xu_engine_t *e, uint32_t now);

/* Abort: release every output, fill the reply and go idle. Returns 1 when a
 * command was running (its endpoints need a reset). */
uint8_t xu_engine_abort(xu_engine_t *e,
                        uint8_t reply[XU_USB_ABORT_REPLY_BYTES]);

/* The lines request's reply: bus lines and adapter outputs. */
void xu_engine_lines(const xu_engine_t *e, uint8_t reply[2]);

/* End the running command with its status block: release the outputs (an
 * accepted lines_set and a held IEC role keep theirs), end fine time. */
void xu_engine_finish(xu_engine_t *e, uint8_t code);

/* Drive the adapter's outputs and remember them. */
void xu_engine_outputs(xu_engine_t *e, uint8_t outputs);

/* Write one trace record into the current IN bank. */
void xu_engine_put_record(xu_engine_t *e, uint32_t record);

/* Sniff wraps for a duration in ms, rounded up. */
uint32_t xu_sniff_wraps(uint32_t ms);

/* Bank position code of the sniff loop for a bank holding fill bytes, and
 * the fill a code stands for. */
uint8_t xu_sniff_bank_code(uint8_t fill);
uint8_t xu_sniff_bank_fill(uint8_t code);

#endif
