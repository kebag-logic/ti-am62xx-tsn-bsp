// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_srp_holdoff.c - a withdrawn Talker's hold-off before its StreamID is
// declared with a changed destination (patches/milan-fpga/0009 and 0025), in
// the firmware's own srp_mbx.c as the board builds it:
//
//   bounds  the hold-off is 29.7 s; with this build's spread (a JoinTime and
//           THE TRANSMIT's MRPDU, CTRL_LOOP_TX_MS), the gap on the wire stays
//           between 29.4 s and two longest LeaveAll periods, 30 s, and over
//           two LeaveAllTime periods (IEEE 802.1Q-2018 35.2.2.8);
//   count   on lwSRP and the mailbox model: a destination change withdraws the
//           source and loads the count with the hold-off; it falls one a
//           centisecond, the source is not declared while it is above zero,
//           and is declared, at the new destination, once it reaches zero.
//
// Exit 0 = pass, 1 = fail.
#include <stdio.h>

#include "srp_mbx.c"
#include "mbx_hal.h"
#include "mbx_model.h"
#include "wire.h"

static int holdoff_failed;
#define CHECK(c, ...)                                         \
	do {                                                  \
		if (!(c))                                     \
			holdoff_failed++;                     \
		printf("%s ", (c) ? "ok  " : "FAIL");         \
		printf(__VA_ARGS__);                          \
		printf("\n");                                 \
	} while (0)

static struct mbx_model model;

uint32_t mbx_hal_read32(uint32_t byte_offset)
{
	return mbx_model_read(&model, byte_offset);
}

void mbx_hal_write32(uint32_t byte_offset, uint32_t value)
{
	mbx_model_write(&model, byte_offset, value, 0xFu);
}

void mbx_hal_wait(void)
{
}

static void licence(void *ctx, unsigned interface, unsigned source, bool active)
{
	(void)ctx; (void)interface; (void)source; (void)active;
}

#define BASE_A 0x91e0f000aa00ull
#define BASE_B 0x91e0f000bb00ull

static struct ctrl_loop loop;
static struct ctrl_pool pool;
static max_align_t arena[SRP_POOL_ARENA_BYTES / sizeof(max_align_t) + 1u];
static struct srp_mbx adapter;
static struct srp_source sources[MBX_N_IF][CTRL_SRP_SOURCES];
static struct srp_mbx_config config;

static bool settle(void)
{
	for (unsigned n = 0; n < 1000u; ++n) {
		if (ctrl_loop_service(&loop) == 0u) {
			return true;
		}
	}
	return false;
}

// one millisecond of the model's clock and the loop's passes it makes due
static bool step(void)
{
	mbx_model_advance_ms(&model, 1u);
	return settle();
}

static bool declared_at(uint64_t base)
{
	const struct srp_interface *i = &adapter.ifs[0];
	uint64_t dest = 0;
	for (unsigned b = 0; b < 6u; ++b) {
		dest = dest << 8 | i->sources[0].value.dest_mac[b];
	}
	return (i->talkers & 1u) != 0u && dest == base;
}

static void bounds(void)
{
	const unsigned hold = SRP_REDECLARE_CS, spread = SRP_REDECLARE_SPREAD_CS;
	CHECK(hold == 2970u, "the hold-off is %u cs, 29.7 s", hold);
	CHECK(spread == SRP_JOIN_CS + (CTRL_LOOP_TX_MS + 9u) / 10u && spread == 27u,
	      "this build's spread is %u cs: JoinTime %u cs and THE TRANSMIT %u ms", spread, (unsigned)SRP_JOIN_CS,
	      (unsigned)CTRL_LOOP_TX_MS);
	CHECK(hold + spread <= 2u * SRP_LEAVEALL_LONGEST_CS,
	      "the longest gap on the wire, %u cs, is at most two longest LeaveAll periods, %u cs", hold + spread,
	      2u * SRP_LEAVEALL_LONGEST_CS);
	CHECK(hold - spread >= 2940u, "the shortest gap on the wire, %u cs, is at least 29.4 s", hold - spread);
	CHECK(hold - spread >= 2u * SRP_LEAVEALL_CS,
	      "the shortest gap is at least two LeaveAllTime periods, %u cs (802.1Q 35.2.2.8)", 2u * SRP_LEAVEALL_CS);
}

static bool open_adapter(void)
{
	mbx_model_reset(&model);
	if (!ctrl_pool_init(&pool, arena, sizeof arena, srp_pool_classes, SRP_POOL_N_CLASSES)) {
		return false;
	}
	shlan_port_bind_pool(&pool);
	ctrl_loop_init(&loop);
	config.licence = licence;
	config.link_rate_bps = 1000000000u;
	config.sources_valid = false;           // a MAAP gate drives each source (srp_mbx_gate)
	for (unsigned i = 0; i < MBX_N_IF; ++i) {
		config.mac[i] = 0x020304050600ull + i;
		config.sources[i] = sources[i];
		for (unsigned n = 0; n < CTRL_SRP_SOURCES; ++n) {
			struct srp_source *s = &sources[i][n];
			for (unsigned b = 0; b < 6u; ++b) {
				s->value.stream_id.bytes[b] = (uint8_t)(config.mac[i] >> (40u - 8u * b));
			}
			s->value.stream_id.bytes[6] = (uint8_t)(n >> 8);
			s->value.stream_id.bytes[7] = (uint8_t)n;
			s->value.vlan_id = 2u;
			s->value.priority_and_rank = 0x60u;
			s->value.max_frame_size = 224u;
			s->value.max_interval_frames = 1u;
		}
	}
	if (!srp_mbx_init(&adapter, &config) || !srp_mbx_attach(&adapter, &loop) ||
	    !ctrl_loop_open(&loop, 0x020304fffe050600ull, config.mac)) {
		return false;
	}
	for (unsigned i = 0; i < MBX_N_IF; ++i) {
		mbx_model_set_link(&model, i, true);
	}
	return settle();
}

static void count(void)
{
	if (!open_adapter()) {
		CHECK(false, "the adapter opens on lwSRP and the mailbox model");
		return;
	}
	bool ok = srp_mbx_gate(&adapter, 0u, 1u, BASE_A);
	for (unsigned ms = 0; ok && ms < 400u; ++ms) {
		ok = step();
	}
	CHECK(ok && declared_at(BASE_A), "source 0 is declared at its first destination");
	// MAAP's new range: the same StreamID, a changed destination
	ok = ok && srp_mbx_gate(&adapter, 0u, 1u, BASE_B);
	unsigned waited = 0;
	for (; ok && adapter.held_cs[0] == 0u && waited < 1000u; ++waited) {
		ok = step();
	}
	const unsigned loaded = adapter.held_cs[0];
	CHECK(ok && loaded == SRP_REDECLARE_CS && (adapter.ifs[0].talkers & 1u) == 0u,
	      "the change withdraws source 0 and loads its count with %u cs (after %u ms)", loaded, waited);
	// one centisecond at a time to zero, and no declaration before it
	unsigned last = loaded, falls = 0, ms = 0, early = 0, uneven = 0;
	for (; ok && adapter.held_cs[0] != 0u && ms < 40000u; ++ms) {
		ok = step();
		const unsigned now = adapter.held_cs[0];
		if (now != last) {
			uneven += now + 1u != last;
			++falls;
			last = now;
		}
		early += now != 0u && (adapter.ifs[0].talkers & 1u) != 0u;
	}
	CHECK(ok && falls == SRP_REDECLARE_CS && uneven == 0u && ms > 10u * (SRP_REDECLARE_CS - 1u) &&
		      ms <= 10u * SRP_REDECLARE_CS,
	      "the count falls %u times, one a centisecond, in %u ms", falls, ms);
	CHECK(early == 0u, "source 0 is not declared while its count is above zero (%u ms declared early)", early);
	unsigned after = 0;
	for (; ok && !declared_at(BASE_B) && after < 1000u; ++after) {
		ok = step();
	}
	CHECK(ok && declared_at(BASE_B) && after <= 10u * SRP_REDECLARE_SPREAD_CS,
	      "source 0 is declared at its new destination %u ms after the count reaches zero", after);
	srp_mbx_destroy(&adapter);
	CHECK(ctrl_pool_in_use(&pool) == 0u, "the adapter gives back every block");
	shlan_port_bind_pool(NULL);
}

int main(void)
{
	bounds();
	count();
	printf("test_srp_holdoff: %s\n", holdoff_failed ? "FAIL" : "PASS");
	return holdoff_failed != 0;
}
