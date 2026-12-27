// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// milan-ctrld -n and the edges of its talker's time (milan_ctrld.c, WITHOUT
// SRP) that a wire test cannot place to the millisecond: an ENTITY_AVAILABLE
// around the end of valid_time, and a binding that changes in the same pass.
// The real ACMP core on a clock of ours. As acmp_mbx.c does, a pass hands the
// core its frames first and the expired timer after them.
#define main ctrld_main
#include "../src/milan_ctrld.c"
#undef main
#include <assert.h>

enum { TALKER = 99, GRANDMASTER = 11, LAST_INDEX = 5, VALID_MS = 20000 };

static uint32_t clock_ms;
static struct acmp *const core = &app.acmp.acmp;
static struct acmp_sink *const sink = &app.acmp.acmp.sinks[0];

static bool transmit(void *ctx, unsigned interface, const uint8_t *frame, size_t len)
{
	(void)ctx;
	(void)interface;
	(void)frame;
	(void)len;
	return true;
}
static uint32_t now_ms(void *ctx)
{
	(void)ctx;
	return clock_ms;
}
static void timer(void *ctx, unsigned interface, bool armed, uint32_t delay_ms)
{
	(void)ctx;
	(void)interface;
	(void)armed;
	(void)delay_ms;
}
static void gptp(void *ctx, unsigned interface, uint64_t *id, uint8_t *domain)
{
	(void)ctx;
	(void)interface;
	*id = GRANDMASTER;
	*domain = 0;
}
static void admit(void *ctx, unsigned interface, unsigned k, bool bound, uint64_t talker)
{
	(void)ctx;
	(void)interface;
	(void)k;
	(void)bound;
	(void)talker;
}
static void publish(void *ctx, unsigned interface, unsigned k, bool bound, bool on, uint64_t stream, bool moved)
{
	(void)ctx;
	(void)interface;
	(void)k;
	(void)bound;
	(void)on;
	(void)stream;
	(void)moved;
}
static void nothing(void *ctx, unsigned k)
{
	(void)ctx;
	(void)k;
}
static void to_core(void *ctx, const struct mbx_frame *f)
{
	(void)ctx;
	acmp_adp_rx(core, f->interface, f->bytes, f->len);
}

// One settled input, its talker discovered, valid_time ending at `deadline`
static void settle_until(uint32_t deadline)
{
	static const struct acmp_ports ports = {.send = transmit, .now_ms = now_ms, .timer = timer, .gptp = gptp,
						.seed = now_ms, .admit = admit, .publish = publish};
	static const struct acmp_env env = {.srp = env_srp, .changed = nothing, .persist = nothing};

	clock_ms = deadline - VALID_MS;
	memset(talker_watch, 0, sizeof talker_watch);
	memset(core, 0, sizeof *core);
	core->cfg = acmp_cfg;
	core->ports = &ports;
	core->env = &env;
	sink->state = ACMP_SETTLED_RSV_OK;
	sink->bound = sink->started = sink->disc_running = true;
	sink->binding.talker_entity_id = TALKER;
	sink->discovered = sink->adp_armed = true;
	sink->disc_available_index = LAST_INDEX;
	sink->adp_deadline = deadline;
	assert(watch_talkers() == 0);
}

static struct mbx_frame available(uint32_t index)
{
	struct mbx_frame f = {.len = ACMP_ADP_FRAME_BYTES, .arrival_ms = clock_ms};
	wire_put_be(f.bytes + 12, ACMP_ETHERTYPE, 2);
	f.bytes[ADP_HEADER_BYTES] = ACMP_ADP_SUBTYPE;
	f.bytes[ADP_FRAME_MESSAGE] = ADP_MSG_ENTITY_AVAILABLE;
	wire_put_be(f.bytes + ADP_HEADER_BYTES + 2, 10u << 11 | 56u, 2);        // valid_time 20 s, the length
	wire_put_be(f.bytes + ADP_FRAME_ENTITY_ID, TALKER, 8);
	wire_put_be(f.bytes + ADP_FRAME_AVAILABLE_INDEX, index, 4);
	wire_put_be(f.bytes + ADP_HEADER_BYTES + 40, GRANDMASTER, 8);
	return f;
}

// One pass: the frame, the timer, then the main loop's look. The inputs told.
static unsigned pass(const struct mbx_frame *f)
{
	on_adp(NULL, f);
	acmp_timer_expired(core, 0);
	return watch_talkers();
}

// The talker's next ENTITY_AVAILABLE, `late` ms after the deadline
static void renewal(uint32_t deadline, int late, unsigned told)
{
	settle_until(deadline);
	clock_ms = deadline + (uint32_t)late;
	struct mbx_frame f = available(LAST_INDEX + 1);
	assert(pass(&f) == told);
	assert(sink->discovered && sink->disc_available_index == LAST_INDEX + 1);
	assert(talker_watch[0].stream_kept == (told != 0));
	// once: the next one, in time, shows nothing
	clock_ms += 1000;
	f = available(LAST_INDEX + 2);
	assert(pass(&f) == 0);
}

static void renewals(void)
{
	// the second deadline lies just past the clock's wrap
	static const uint32_t deadlines[] = {21000u, 0u};
	for (unsigned k = 0; k < 2; ++k) {
		renewal(deadlines[k], -1, 0);
		renewal(deadlines[k], 0, 1);
		renewal(deadlines[k], 1, 1);
	}
	puts("PASS a renewal 1 ms before the end of valid_time shows nothing; at it and 1 ms after, the input is told once");

	settle_until(21000u);
	struct mbx_frame f = available(LAST_INDEX + 1);
	clock_ms = 21001u;              // the pass runs late, the frame did not
	assert(pass(&f) == 0 && sink->discovered);
	puts("PASS a renewal that came in time and is taken after the deadline shows nothing");

	settle_until(21000u);
	clock_ms = 21001u;
	f = available(LAST_INDEX + 1);
	f.bytes[ADP_HEADER_BYTES + 1] |= 0x10u;         // another AVTP version
	on_adp(NULL, &f);
	assert(!talker_watch[0].left);
	acmp_timer_expired(core, 0);
	assert(!sink->discovered && watch_talkers() == 1);
	puts("PASS a late frame ACMP ignores leaves the expiry to the timer");
}

static void bindings(void)
{
	// another output, answered in the pass that binds it, its talker not heard yet
	settle_until(21000u);
	sink->binding.talker_unique_id = 1;
	sink->discovered = false;
	watch_binding(0);
	assert(watch_talkers() == 0);
	struct mbx_frame f = available(LAST_INDEX + 1);
	assert(pass(&f) == 0 && sink->discovered);
	puts("PASS another output's binding inherits no departure");

	// new flags for the same output: the talker that left is still news
	settle_until(21000u);
	watch_binding(0);
	sink->discovered = false;
	assert(watch_talkers() == 1);
	settle_until(21000u);
	sink->discovered = false;
	watch_binding(0);
	assert(watch_talkers() == 1);
	puts("PASS new flags for the same output keep what was seen of its talker");
}

int main(void)
{
	static struct milan_dp block;
	dp = &block;
	opt.no_srp = true;
	acmp_cfg.n_interfaces = 1;
	acmp_cfg.n_sinks = 1;
	adp_next.fn = to_core;
	renewals();
	bindings();
	return 0;
}
