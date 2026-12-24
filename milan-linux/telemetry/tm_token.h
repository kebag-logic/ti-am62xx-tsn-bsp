// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_token.h - identities as tokens (design 7.3).
//
// The page never carries a grandmaster identity, a stream ID or a MAC by
// default. Where an identity helps a diagnosis ("same grandmaster on both
// boards", "the talker changed") it is shown as a 4-hex token, the
// CRC-16/CCITT-FALSE of its 8 bytes in network order. A private bench may set
// AVB_TELEMETRY_IDENTITY=1 to see the 16-hex value itself.

#ifndef MILAN_TM_TOKEN_H
#define MILAN_TM_TOKEN_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TM_IDENTITY_TEXT 17u            // 16 hex digits and the NUL

uint16_t tm_crc16(const uint8_t *data, size_t len);
// The label text for an identity: its token, or with full its 16 hex digits.
void tm_identity_text(char out[TM_IDENTITY_TEXT], uint64_t value, bool full);

#endif // MILAN_TM_TOKEN_H
