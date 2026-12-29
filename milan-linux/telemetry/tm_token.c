// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_token.c - see tm_token.h.

#include "tm_token.h"

#include <inttypes.h>
#include <stdio.h>

// CRC-16/CCITT-FALSE: polynomial 0x1021, initial value 0xFFFF, no reflection,
// no final XOR. "123456789" gives 0x29B1.
uint16_t tm_crc16(const uint8_t *data, size_t len)
{
	uint16_t crc = 0xFFFFu;
	for (size_t i = 0; i < len; ++i) {
		crc ^= (uint16_t)(data[i] << 8);
		for (int bit = 0; bit < 8; ++bit) {
			crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
		}
	}
	return crc;
}

void tm_identity_text(char out[TM_IDENTITY_TEXT], uint64_t value, bool full)
{
	if (full) {
		snprintf(out, TM_IDENTITY_TEXT, "%016" PRIx64, value);
		return;
	}
	uint8_t wire[8];
	for (int i = 0; i < 8; ++i) {
		wire[i] = (uint8_t)(value >> (56 - 8 * i));
	}
	snprintf(out, TM_IDENTITY_TEXT, "%04x", tm_crc16(wire, sizeof wire));
}
