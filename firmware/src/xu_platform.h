/* Program-memory access that also compiles for the host unit tests. */
#ifndef XU_PLATFORM_H
#define XU_PLATFORM_H

#include <stdint.h>

#ifdef __AVR__
#include <avr/pgmspace.h>
#define XU_PROGMEM PROGMEM
#define XU_PGM_BYTE(addr) pgm_read_byte(addr)
#define XU_PGM_DWORD(addr) pgm_read_dword(addr)
#else
#define XU_PROGMEM
#define XU_PGM_BYTE(addr) (*(const uint8_t *)(addr))
#define XU_PGM_DWORD(addr) (*(const uint32_t *)(addr))
#endif

#define XU_LE16(v) (uint8_t)((v) & 0xFF), (uint8_t)(((v) >> 8) & 0xFF)
#define XU_LE32(v) XU_LE16((v) & 0xFFFF), XU_LE16(((v) >> 16) & 0xFFFF)
#define XU_BCD(v) (uint8_t)((((v) / 10) << 4) | ((v) % 10))

#endif
