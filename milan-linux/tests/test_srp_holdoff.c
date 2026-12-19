// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// A withdrawn Talker's hold-off before its StreamID is declared with a changed
// destination (patches/milan-fpga/0009 and 0025), read from the firmware's own
// srp_mbx.c as the board builds it: 29.7 s. The gap on the wire is the hold-off
// within a JoinTime and THE TRANSMIT's MRPDU either way, so at every row of
// ctrl_loop.h's THE SHAPES and of the host platform's it stays at or under two
// longest LeaveAll periods, 30 s, and at or over 29.4 s: a Listener that notes
// the Leave and the new declaration up to 0.15 s apart from the wire still sees
// more than 29 s.
#include <stdio.h>

#include "srp_mbx.c"

static int holdoff_failed;
#define CHECK(c, ...)                                  \
	do {                                            \
		if (!(c))                               \
			holdoff_failed++;               \
		printf("%s ", (c) ? "ok  " : "FAIL");   \
		printf(__VA_ARGS__);                    \
		printf("\n");                           \
	} while (0)

// CTRL_LOOP_TX_MS of every row: THE SHAPES' (ctrl_loop.h) and the host
// platform's (ctrl_loop_host.h)
static const unsigned tx_rows_ms[] = {35u, 77u, 105u, 105u, 77u, 35u};

int main(void)
{
	unsigned widest = 0u;
	for (unsigned i = 0u; i < sizeof tx_rows_ms / sizeof tx_rows_ms[0]; i++) {
		unsigned spread = SRP_JOIN_CS + (tx_rows_ms[i] + 9u) / 10u;
		if (spread > widest)
			widest = spread;
	}
	CHECK(SRP_REDECLARE_CS == 2970u, "the hold-off is %u cs, 29.7 s", (unsigned)SRP_REDECLARE_CS);
	CHECK(CTRL_LOOP_TX_MS == 77u && SRP_REDECLARE_SPREAD_CS == 27u,
	      "the board's spread is %u cs (THE TRANSMIT %u ms)", (unsigned)SRP_REDECLARE_SPREAD_CS,
	      (unsigned)CTRL_LOOP_TX_MS);
	CHECK(SRP_REDECLARE_SPREAD_CS <= widest, "the board's spread is within the widest row's, %u cs", widest);
	CHECK(SRP_REDECLARE_CS + widest <= 2u * SRP_LEAVEALL_LONGEST_CS,
	      "the longest gap on the wire, %u cs, is at most two longest LeaveAll periods, %u cs",
	      (unsigned)SRP_REDECLARE_CS + widest, 2u * SRP_LEAVEALL_LONGEST_CS);
	CHECK(SRP_REDECLARE_CS - widest >= 2940u,
	      "the shortest gap on the wire, %u cs, is at least 29.4 s", (unsigned)SRP_REDECLARE_CS - widest);
	CHECK(SRP_REDECLARE_CS - widest - 15u > 2900u,
	      "the shortest gap less 0.15 s, %u cs, is over 29 s", (unsigned)SRP_REDECLARE_CS - widest - 15u);
	CHECK(SRP_REDECLARE_CS - widest >= 2u * SRP_LEAVEALL_CS,
	      "the shortest gap is at least two LeaveAllTime periods, %u cs (802.1Q 35.2.2.8)", 2u * SRP_LEAVEALL_CS);
	printf("test_srp_holdoff: %s\n", holdoff_failed ? "FAIL" : "PASS");
	return holdoff_failed != 0;
}
