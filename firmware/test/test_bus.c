#include "bus.h"
#include "check.h"

void test_bus(void) {
  uint8_t table[256];
  /* every input high: nothing asserted */
  CHECK_EQ(xu_lines_from_pins(0xFF, 0xFF), 0);
  CHECK_EQ(xu_lines_from_pins(0x00, 0x00), XU_LINES_ALL);
  /* CLK PD1, DATA PD2, SRQ PD5, RESET PD7, ATN PC6; low = asserted */
  CHECK_EQ(xu_lines_from_pins((uint8_t)~0x02, 0xFF), XU_LINE(CLK));
  CHECK_EQ(xu_lines_from_pins((uint8_t)~0x04, 0xFF), XU_LINE(DATA));
  CHECK_EQ(xu_lines_from_pins((uint8_t)~0x20, 0xFF), XU_LINE(SRQ));
  CHECK_EQ(xu_lines_from_pins((uint8_t)~0x80, 0xFF), XU_LINE(RESET));
  CHECK_EQ(xu_lines_from_pins(0xFF, (uint8_t)~0x40), XU_LINE(ATN));
  CHECK_EQ(xu_portd_inputs_from_lines(XU_LINES_ALL), 0x02 | 0x04 | 0x20 | 0x80);
  CHECK_EQ(xu_portd_inputs_from_lines(XU_LINE(ATN)), 0);
  CHECK_EQ(xu_portd_inputs_from_lines(XU_LINE(DATA)), 0x04);
  /* outputs: CLK PD0, DATA PD3, SRQ PD4, RESET PD6, ATN PC7; high asserts */
  CHECK_EQ(xu_portd_from_outputs(XU_LINE(CLK)), 0x01);
  CHECK_EQ(xu_portd_from_outputs(XU_LINE(DATA)), 0x08);
  CHECK_EQ(xu_portd_from_outputs(XU_LINE(SRQ)), 0x10);
  CHECK_EQ(xu_portd_from_outputs(XU_LINE(RESET)), 0x40);
  CHECK_EQ(xu_portd_from_outputs(XU_LINE(ATN)), 0);
  CHECK_EQ(xu_portc_from_outputs(XU_LINE(ATN)), 0x80);
  CHECK_EQ(xu_portc_from_outputs(XU_LINES_ALL & ~XU_LINE(ATN)), 0);
  xu_sniff_table_fill(table);
  /* index: port D with outputs low, bit 6 set when ATN reads high */
  CHECK_EQ(table[0xE6 | 0x40], 0);
  CHECK_EQ(table[0x00], XU_LINES_ALL);
  CHECK_EQ(table[0xE6 & ~0x02], XU_LINE(CLK));
  CHECK_EQ(table[0xA6], XU_LINE(ATN));
  CHECK_EQ(table[(0xE6 | 0x40) & ~0x80], XU_LINE(RESET));
}
