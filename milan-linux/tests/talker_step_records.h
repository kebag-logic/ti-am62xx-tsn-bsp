// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// talker_step_records.h - test_talker_step.c with MEDIA_TM: what the simulated
// send saw of each slot, and the talker's record of it (media_tm_thread.h).

// What a slot's record must hold
static struct expected {
	int64_t wake;                   // gPTP time at the send, of the model the wake read
	uint32_t t;                     // the slot's time, the low half, from its first PDU's stamp
	uint32_t jumps;
	long level;
	int64_t read;                   // frames the slot took from the host, dropped ones too
	unsigned pdus, sent;
	bool tu;
	bool other_model;               // the model was measured between the wake and the send: neither time nor jumps
} expected[MTM_RING];

static uint64_t first_record;
static char records_name[64];
// Over all cases, or a check that never applied would pass
static unsigned skips_seen, tu_seen, refused_seen, plays_seen, level_seen, drops_seen, jumps_seen, idle_seen;

static void records_map(void)
{
	const struct mtm_settings set = {.talks = true};
	snprintf(records_name, sizeof records_name, "/milan-talker-step-%d", (int)getpid());
	if (!media_tm_start(records_name, &set, NULL)) {
		perror("the ring");
		exit(1);
	}
}

static void records_begin(void)
{
	first_record = atomic_load(&mtm_slots->head);
	memset(expected, 0, sizeof expected);
#ifdef TALKER_BUSY
	memset(busy.bins, 0, sizeof busy.bins);
#endif
}

// The slot's first PDU is an AAF one. The record comes after the send
static void expect_slot(const struct mmsghdr *msgs, unsigned made, unsigned sent)
{
	const uint8_t *pdu = (const uint8_t *)msgs[0].msg_hdr.msg_iov[0].iov_base + 18;
	expected[atomic_load(&mtm_slots->head) - first_record] = (struct expected){
		.wake = gptp_at(&sim.clk, sim.mono), .t = (uint32_t)be(pdu + 12, 4) - (uint32_t)PTO_NS,
		.jumps = gptp_time_jumps(&sim.clk), .level = sim.level, .read = sim.read - sim.read_before, .pdus = made,
		.sent = sent, .tu = (pdu[3] & 1u) != 0, .other_model = sim.mono - sim.measured < 40 * READ_NS};
}

// As fail(), of a slot
static void fail_slot(const char *what, unsigned k, long long value)
{
	if (sim.failures++ < 10u) {
		printf("  %s: slot %u: %lld\n", what, k, value);
	}
}

static void check_times(unsigned k, const struct mtm_slot *s, const struct expected *e)
{
	// lead_ns and the fixed delay are the same here: the stamp less the PTO is the slot's time
	if ((uint32_t)s->t != e->t) {
		fail_slot("a record's slot time", k, (int32_t)((uint32_t)s->t - e->t));
	}
	if (e->other_model) {
		return;
	}
	// the wake after the time the slot sent was due: just before the send
	const int64_t due = s->t - 125000;
	if (e->wake - (due + s->woke) < 0 || e->wake - (due + s->woke) > 60 * READ_NS) {
		fail_slot("a record's wake", k, e->wake - (due + s->woke));
	}
	if (s->jumps != (uint8_t)e->jumps) {
		fail_slot("a record's jumps", k, s->jumps);
	}
}

static void check_level(unsigned k, const struct mtm_slot *s, const struct expected *e)
{
	const bool plays = (s->flags & MTM_SLOT_PLAYS) != 0u;
	const bool drops = e->read > 6;
	if (plays != (e->read != 0)) {
		fail_slot("a record's host", k, e->read);
	}
	if (drops ? s->level != 96u : s->woke < 20000 && s->level != e->level) {
		fail_slot("a record's level", k, s->level);
	}
	plays_seen += plays;
	level_seen += s->level != 0u;
	drops_seen += drops;
}

static void check_records(uint64_t talker_skipped)
{
	struct mtm_slot s, last = {0};
	const uint64_t n = atomic_load(&mtm_slots->head) - first_record;
#ifdef TALKER_BUSY
	uint32_t bins[LOOP_BINS] = {0};
	const bool loops = true;
#else
	const bool loops = false;
#endif
	unsigned with_pdus = 0;
	uint64_t skipped = 0, first_skipped = 0;
	for (unsigned k = 0; k < n; ++k) {
		const struct expected *e = &expected[k];
		if (!mtm_take_slot(mtm_slots, first_record + k, &s) || s.serial != (uint32_t)(first_record + k)) {
			fail_slot("a record's number", k, s.serial);
			return;
		}
		if (s.pdus != e->pdus || s.sent != e->sent) {
			fail_slot("a record's PDUs", k, s.pdus * 100 + s.sent);
		}
		if (((s.flags & MTM_SLOT_LOOPS) != 0u) != loops || ((s.flags & MTM_SLOT_OUTPUT) != 0u) != (e->pdus != 0u)) {
			fail_slot("a record's flags", k, s.flags);
		}
		if (((s.flags & MTM_SLOT_FIRST) != 0u) != (k == 0u)) {  // each phase is a run of its own on the one ring
			fail_slot("the first record of a run", k, s.flags);
		}
		first_skipped = k == 0u ? s.skipped : first_skipped;
		idle_seen += (s.flags & MTM_SLOT_OUTPUT) == 0u && k != 0u;
#ifdef TALKER_BUSY
		bins[(uint64_t)s.work / LOOP_BIN_NS < LOOP_BINS ? (uint64_t)s.work / LOOP_BIN_NS : LOOP_BINS - 1u]++;
#else
		if (s.work != 0) {
			fail_slot("a record's work, where the loop sleeps", k, s.work);
		}
#endif
		if (e->pdus != 0u && k != 0u) {
			with_pdus++;
			check_times(k, &s, e);
			check_level(k, &s, e);
			if (((s.flags & MTM_SLOT_TU) != 0u) != e->tu) {
				fail_slot("a record's tu", k, s.flags);
			}
			skips_seen += s.skipped != 0u;
			tu_seen += e->tu;
			refused_seen += s.sent < s.pdus;
			jumps_seen += s.jumps != last.jumps;
		}
		skipped += s.skipped;
		last = s;
	}
	if (skipped != talker_skipped || (sim.s->held_ns != 0) != (first_skipped > UINT16_MAX)) {
		fail_slot("the slots skipped, against the talker's own count", 0, (long long)(skipped - talker_skipped));
	}
	if (with_pdus + 1u != sim.sends) {
		fail_slot("records of the slots sent", 0, with_pdus);
	}
#ifdef TALKER_BUSY
	for (unsigned b = 0; b < LOOP_BINS; ++b) {
		if (bins[b] != atomic_load(&busy.bins[b])) {
			fail_slot("the records' work, against the loop's own", b, bins[b]);
		}
	}
#endif
}

static bool records_seen(void)
{
	const bool all = skips_seen != 0u && tu_seen != 0u && refused_seen != 0u && plays_seen != 0u && level_seen != 0u &&
			 drops_seen != 0u && jumps_seen != 0u && idle_seen > 1000u;
	media_tm_remove(records_name);
	printf("%s the records: %u slots after skipped ones, %u with tu, %u with a PDU refused, %u of a host that plays, %u "
	       "that dropped frames, %u steps, %u without an output\n", all ? "[PASS]" : "[FAIL]", skips_seen, tu_seen, refused_seen,
	       plays_seen, drops_seen, jumps_seen, idle_seen);
	return all;
}
