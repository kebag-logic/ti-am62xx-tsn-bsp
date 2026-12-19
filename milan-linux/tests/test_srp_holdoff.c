// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_srp_holdoff.c - a withdrawn Talker's hold-off before its StreamID is
// declared with a changed destination (patches/milan-fpga/0009 and 0025), in
// the firmware's own srp_mbx.c as the board builds it:
//
//   bounds  the hold-off is 29.7 s; with this build's spread (a JoinTime and
//           THE TRANSMIT's MRPDU, CTRL_LOOP_TX_MS) and the count's first
//           centisecond, which can be short, the gap on the wire stays over
//           29.39 s, at or under two longest LeaveAll periods, 30 s, and over
//           two LeaveAllTime periods (IEEE 802.1Q-2018 35.2.2.8);
//   count   on lwSRP and the mailbox model, for the first and the last source
//           at each of the ten phases of the destination change against the
//           centisecond tick, with every MAD_Join and MAD_Leave request
//           srp_mbx.c makes seen on its way to lwSRP: the source is joined as
//           a Talker Advertise; a destination
//           change has lwSRP take the Leave of that Advertise and loads the
//           count with the hold-off in the same step (one down if that step
//           holds a tick); the count falls one a centisecond and reaches zero
//           29.69 to 29.7 s after the Leave (the step that takes it, then 2969
//           or 2970 ticks), no Join of the source (either type) succeeds while
//           it is above zero, and the next one carries the StreamID and the
//           new destination. Another source's gate changes at the count's half
//           and in its last three centiseconds, so srp_mbx.c declares there
//           too; a declaration pass at another time is not made.
//
// Exit 0 = pass, 1 = fail.
#include <stdio.h>

// srp_mbx.c's requests to lwSRP pass through the two below, which forward each and note the source under test's
#include "shish_lan/mrp.h"
static int holdoff_mad_join(struct mrp_app *app, uint8_t port_id, uint8_t attr_type, const void *attr_val,
			    bool is_new);
static int holdoff_mad_leave(struct mrp_app *app, uint8_t port_id, uint8_t attr_type, const void *attr_val);
#define mrp_mad_join holdoff_mad_join
#define mrp_mad_leave holdoff_mad_leave
#include "srp_mbx.c"
#undef mrp_mad_join
#undef mrp_mad_leave
#ifndef SRP_REDECLARE_FLOOR_CS
#define SRP_REDECLARE_FLOOR_CS 2939u // patch 0025's, so a tree without it is diagnosed, not left uncompiled
#endif
#include "mbx_hal.h"
#include "mbx_model.h"
#include "wire.h"

static int holdoff_failed;
#define CHECK(c, ...)                                       \
	do {                                                \
		int check_ok_ = (c);                        \
		holdoff_failed += !check_ok_;               \
		printf("%s ", check_ok_ ? "ok  " : "FAIL"); \
		printf(__VA_ARGS__);                        \
		printf("\n");                               \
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
static unsigned now_ms;
static unsigned src; // the source under test

// the Talker requests of the source under test that lwSRP took (returned 0), in order, with its count when each
// was made
struct request {
	unsigned ms;
	bool join;
	uint8_t type;
	unsigned held;
	uint8_t stream_id[8];
	uint64_t dest;
};
static struct request taken[16];
static unsigned n_taken;

static void note(bool join, uint8_t attr_type, const void *attr_val, int rc)
{
	const struct msrp_talker_adv *t = attr_val;
	if (rc != 0 || (attr_type != MSRP_ATTR_TYPE_TALKER_ADV && attr_type != MSRP_ATTR_TYPE_TALKER_FAILED) ||
	    memcmp(t->stream_id.bytes, sources[0][src].value.stream_id.bytes, 8u) != 0 || n_taken == 16u) {
		return;
	}
	struct request *r = &taken[n_taken++];
	r->ms = now_ms;
	r->join = join;
	r->type = attr_type;
	r->held = adapter.held_cs[src];
	memcpy(r->stream_id, t->stream_id.bytes, 8u);
	r->dest = 0;
	for (unsigned b = 0; b < 6u; ++b) {
		r->dest = r->dest << 8 | t->dest_mac[b];
	}
}

static int holdoff_mad_join(struct mrp_app *app, uint8_t port_id, uint8_t attr_type, const void *attr_val,
			    bool is_new)
{
	const int rc = mrp_mad_join(app, port_id, attr_type, attr_val, is_new);
	note(true, attr_type, attr_val, rc);
	return rc;
}

static int holdoff_mad_leave(struct mrp_app *app, uint8_t port_id, uint8_t attr_type, const void *attr_val)
{
	const int rc = mrp_mad_leave(app, port_id, attr_type, attr_val);
	note(false, attr_type, attr_val, rc);
	return rc;
}

// the first request lwSRP took at or after index *from: a Join or a Leave
static const struct request *next_taken(unsigned *from, bool join)
{
	for (; *from < n_taken; ++*from) {
		if (taken[*from].join == join) {
			return &taken[(*from)++];
		}
	}
	return NULL;
}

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
	++now_ms;
	return settle();
}

static void bounds(void)
{
	const unsigned hold = SRP_REDECLARE_CS, spread = SRP_REDECLARE_SPREAD_CS;
	CHECK(hold == 2970u, "the hold-off is %u cs, 2970 (29.7 s) wanted", hold);
	CHECK(spread == SRP_JOIN_CS + (CTRL_LOOP_TX_MS + 9u) / 10u && spread == 27u,
	      "this build's spread is %u cs, 27 at (1, 5, 5): JoinTime %u cs and THE TRANSMIT %u ms", spread,
	      (unsigned)SRP_JOIN_CS, (unsigned)CTRL_LOOP_TX_MS);
	CHECK(hold + spread <= 2u * SRP_LEAVEALL_LONGEST_CS,
	      "the longest gap on the wire, %u cs, is at most two longest LeaveAll periods, %u cs", hold + spread,
	      2u * SRP_LEAVEALL_LONGEST_CS);
	CHECK(hold - 1u - spread >= SRP_REDECLARE_FLOOR_CS,
	      "the shortest gap on the wire, over %u cs (the count's first centisecond can be short), is over %u cs",
	      hold - 1u - spread, (unsigned)SRP_REDECLARE_FLOOR_CS);
	CHECK(hold - 1u - spread >= 2u * SRP_LEAVEALL_CS,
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

// phase: the milliseconds after the first 400 that the destination change comes, so each of the ten phases
// against the centisecond tick is run; source: the source whose destination changes (interface 0)
static void count(unsigned phase, unsigned source)
{
	n_taken = 0;
	now_ms = 0;
	src = source;
	const uint32_t bit = 1u << src, other = 1u << (src + 1u) % CTRL_SRP_SOURCES;
	printf("source %u, phase %u ms\n", src, phase);
	if (!open_adapter()) {
		CHECK(false, "the adapter opens on lwSRP and the mailbox model");
		return;
	}
	bool ok = srp_mbx_gate(&adapter, 0u, bit, BASE_A);
	for (unsigned ms = 0; ok && ms < 400u + phase; ++ms) {
		ok = step();
	}
	unsigned at = 0;
	const struct request *first = next_taken(&at, true);
	CHECK(ok && first && first->type == MSRP_ATTR_TYPE_TALKER_ADV && first->dest == BASE_A + src &&
		      next_taken(&at, true) == NULL,
	      "lwSRP takes one Join of source %u, a Talker Advertise at its first destination", src);
	// MAAP's new range: the same StreamID, a changed destination
	ok = ok && srp_mbx_gate(&adapter, 0u, bit, BASE_B);
	const unsigned before = n_taken;
	unsigned loaded_ms = 0;
	for (unsigned waited = 0; ok && adapter.held_cs[src] == 0u && waited < 1000u; ++waited) {
		ok = step();
		loaded_ms = now_ms;
	}
	const unsigned loaded = adapter.held_cs[src];
	at = before;
	const struct request *leave = next_taken(&at, false);
	// lwSRP finds the Talker it leaves by its type and StreamID, and takes a Leave of a type not declared too: the
	// Leave's type must be the Join's. The step that takes the Leave may also hold a centisecond tick, and the
	// count is then one down already.
	CHECK(ok && first && leave && leave->type == first->type && leave->ms == loaded_ms &&
		      loaded + 1u >= SRP_REDECLARE_CS && loaded <= SRP_REDECLARE_CS && next_taken(&at, false) == NULL,
	      "lwSRP takes one Leave of source %u's Talker Advertise and the count loads %u cs in the same step (%u ms)",
	      src, loaded, loaded_ms);
	// one centisecond at a time to zero; another source's gate changes at the half and in the last three, so
	// srp_mbx.c makes a declaration pass there
	unsigned last = loaded, falls = 0, ms = 0, uneven = 0;
	uint32_t poked = 0;
	for (; ok && adapter.held_cs[src] != 0u && ms < 40000u; ++ms) {
		ok = step();
		const unsigned now = adapter.held_cs[src];
		if (now != last && (now == SRP_REDECLARE_CS / 2u || (now != 0u && now <= 3u))) {
			poked ^= other;
			ok = ok && srp_mbx_gate(&adapter, 0u, bit | poked, BASE_B);
		}
		if (now != last) {
			uneven += now + 1u != last;
			++falls;
			last = now;
		}
	}
	const unsigned zero_ms = now_ms, held_ms = leave ? zero_ms - leave->ms : 0u;
	CHECK(ok && leave && falls + (SRP_REDECLARE_CS - loaded) == SRP_REDECLARE_CS && uneven == 0u &&
		      held_ms >= 10u * (SRP_REDECLARE_CS - 1u) && held_ms < 10u * SRP_REDECLARE_CS,
	      "the count falls %u times after its load, one a centisecond, and reaches zero %u ms after the Leave's step",
	      falls, held_ms);
	at = before;
	const struct request *join = next_taken(&at, true);
	CHECK(join == NULL || (join->ms >= zero_ms && join->held == 0u),
	      "lwSRP takes no Join of source %u while the count is above zero (%u ms early, the count at %u)", src,
	      join && join->ms < zero_ms ? zero_ms - join->ms : 0u, join ? join->held : 0u);
	for (unsigned after = 0; ok && join == NULL && after < 1000u; ++after) {
		ok = step();
		at = before;
		join = next_taken(&at, true);
	}
	CHECK(ok && join && join->ms >= zero_ms && join->held == 0u &&
		      join->ms - zero_ms <= 10u * SRP_REDECLARE_SPREAD_CS && join->dest == BASE_B + src &&
		      memcmp(join->stream_id, sources[0][src].value.stream_id.bytes, 8u) == 0,
	      "lwSRP's next Join of source %u carries its StreamID and the new destination, %d ms after the count "
	      "reaches zero", src, join ? (int)join->ms - (int)zero_ms : 0);
	srp_mbx_destroy(&adapter);
	CHECK(ctrl_pool_in_use(&pool) == 0u, "the adapter gives back every block");
	shlan_port_bind_pool(NULL);
}

int main(void)
{
	bounds();
	for (unsigned phase = 0; phase < 10u; ++phase) {
		count(phase, 0u);
		count(phase, CTRL_SRP_SOURCES - 1u);
	}
	printf("test_srp_holdoff: %s\n", holdoff_failed ? "FAIL" : "PASS");
	return holdoff_failed != 0;
}
