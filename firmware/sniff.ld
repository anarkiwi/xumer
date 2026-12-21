ASSERT(xu_sniff_table == ADDR(.sniff_table) && (xu_sniff_table & 255) == 0,
       "sniff lookup needs a page-aligned table")
ASSERT(SIZEOF(.sniff_table) == 256 && xu_sniff_table >= ORIGIN(data) &&
       xu_sniff_table + 256 <= ADDR(.data),
       "reserve one SRAM page before .data for the sniff table")
