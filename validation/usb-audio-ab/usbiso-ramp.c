// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// usbiso-ramp: the host's view of the bridge's USB audio, packet by packet, read-only.
//
// What it answers: did every frame of the bridge's IN stream reach the host, in ramp order, and did the host's
// playback reach the bridge's OUT endpoint? When a frame is missing, what did the host report in the gap?
//
// Input:  --live BUS   the usbmon binary ring of one bus (/dev/usbmonBUS, mmap API, needs root), or
//         --pcap FILE  a capture in LINKTYPE_USB_LINUX_MMAPPED (220) form: tshark/dumpcap -i usbmonN,
//                      or this tool's own evidence.pcap (what grade.py replays);
//                      --pcap-drops FILE gives its usbmon drops, a line "T N" for each record's second T.
// Device: --dev N (the device number on that bus), --ep 0x82 (the audio IN endpoint), --ep-out 0x01 (OUT),
//         --ppu-in 8 (the packets of each IN URB), --ppu-out 8 (the most of an OUT URB, at least 1): a URB of
//         another count is malformed.
// Ramp:   a counting ramp on --ch-first/--ch-n of --channels x --ssize byte frames (default 8,8 of 32 x 4):
//         frame n, ramp channel c carries (n mod 2^(32 - B)) * 2^B + c, little endian, B = --ramp-bits.
//         B = 5 (default) is a test ramp of step 32; B = 3 is milan-mediad -S on 8 channels (step 8).
//
// The accounting. The ramp and the pairing of submissions with completions run from the device's first event.
// The records start at the first whole second at least 0.5 s after it (by then every URB queued before the
// capture has completed): the lead record, t = t0, covers [t0 - 1, t0). The plan's seconds follow, the last
// one t = end, then the tail record, t = end + 1, covers [end, end + 1). The tail is written once every URB
// submitted before it closed has ended or was lost: a URB submitted before end and not ended by then is lost in
// the tail, and so is one submitted in the tail that a later URB's end shows lost. The end: live, a TERM at host
// time x makes end = floor(x); --pcap needs --end E. --t0 T starts the records at T.
//
// A URB that ends with an unlinked status (-ENOENT, -ECONNRESET, -ESHUTDOWN: the host stopped its stream) is
// counted as stopped, apart from the failed ones. A run stops no stream while the reader runs: both are failures.
//
// Output in --out DIR (EVIDENCE.md has every key):
//   sec.jsonl       a header (t0, the device, the ramp, the packets per URB, this reader's source hash); one record
//                   per second [t - 1, t):
//                   each endpoint's URBs and packets, every packet and every IN frame in exactly one bucket;
//                   then a footer with end, the sums and rc, once the capture ends.
//   slips.jsonl     every ramp slip, never rate-limited: its step, where its gap began, and the host's
//                   evidence in the gap since the last frame that continued the ramp.
//   evidence.pcap   every event of the device, as LINKTYPE 220 pcap, <= --evidence-mb, and evidence.drops,
//                   the drops of each record: grade.py reads them again and requires the same two files.
//   events.jsonl    diagnostics, bounded, read by no verdict: start; each slip with its packet lengths;
//                   error, empty and odd packets; URB errors; completions that leave the host with no URB
//                   queued ("ringlow"); completion gaps > --cgap-ms; usbmon drops; off-ramp frames; silent
//                   runs; each second's completion gap, URBs in flight and bytes per device on the bus; end.
//
// Exit status, also the footer's rc: 0 read to the end; 1 stopped early (a signal in --pcap, no event after
// the tail live); 2 usage or I/O; 3 the capture is malformed (a cut pcap record, to the file's end, a number out
// of range, a URB of another packet count, time going back, a bad drop line) or ends before its tail; 4 the
// evidence reached --evidence-mb, so the grader cannot read it again.
//
// Build: cc -O2 -Wall -Wextra -DREADER_SRC="\"$(sha256sum usbiso-ramp.c | cut -c1-16)\"" -o usbiso-ramp usbiso-ramp.c
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

// ---- usbmon binary API (drivers/usb/mon/mon_bin.c; no uapi header exists) ----
struct mon_hdr {                 // the 64-byte header of the mmap API (MON_IOCX_GETX / mmap), = pcap linktype 220
	uint64_t id;
	uint8_t type;            // 'S' submit, 'C' complete, 'E' submission error, '@' ring filler
	uint8_t xfer_type;       // 0 iso, 1 interrupt, 2 control, 3 bulk
	uint8_t epnum;           // bit 7 = IN
	uint8_t devnum;
	uint16_t busnum;
	int8_t flag_setup;
	int8_t flag_data;        // 0 = data follows
	int64_t ts_sec;
	int32_t ts_usec;
	int32_t status;
	uint32_t len_urb;        // S: transfer_buffer_length, C: actual_length
	uint32_t len_cap;        // bytes after the header: iso descriptors + data
	union {
		uint8_t setup[8];
		struct { int32_t error_count; int32_t numdesc; } iso;
	} s;
	int32_t interval;
	int32_t start_frame;
	uint32_t xfer_flags;
	uint32_t ndesc;          // iso descriptors that follow the header
};
_Static_assert(sizeof(struct mon_hdr) == 64, "usbmon mmap header is 64 bytes");
struct mon_isodesc { int32_t status; uint32_t offset; uint32_t length; uint32_t pad; };
_Static_assert(sizeof(struct mon_isodesc) == 16, "usbmon iso descriptor is 16 bytes");
struct mon_stats { uint32_t queued, dropped; };
struct mon_mfetch { uint32_t *offvec; uint32_t nfetch; uint32_t nflush; };
#define MON_IOC_MAGIC 0x92
#define MON_IOCG_STATS _IOR(MON_IOC_MAGIC, 3, struct mon_stats)
#define MON_IOCT_RING_SIZE _IO(MON_IOC_MAGIC, 4)
#define MON_IOCQ_RING_SIZE _IO(MON_IOC_MAGIC, 5)
#define MON_IOCX_MFETCH _IOWR(MON_IOC_MAGIC, 7, struct mon_mfetch)
#define ISODESC_MAX 128          // mon_bin copies at most this many iso descriptors
#define PKT_MAX 3072             // a high-speed iso packet: at most 3 transactions of 1024 bytes
#define NUMDESC_MAX 1024
#define REC_MAX (64 + ISODESC_MAX * 16 + ISODESC_MAX * PKT_MAX)
#ifndef READER_SRC
#define READER_SRC "unknown"     // the build's hash of this file (Build above), in the header
#endif

// ---- options ----
static int o_bus = -1, o_dev = -1, o_ep = 0x82, o_ep_out = 0x01, o_chans = 32, o_ssize = 4, o_chf = 8, o_chn = 8;
static int o_ppu_in = 8, o_ppu_out = 8, o_no_evid;
static double o_secs = 0, o_cgap_ms = 2.0;
static int64_t o_t0 = -1, o_end = -1;               // --t0, --end
static const char *o_pcap, *o_out = ".";
static unsigned o_ring_mb = 128, o_evid_mb = 16384;
static volatile sig_atomic_t stop_sig;
static void on_sig(int s) { (void)s; stop_sig = 1; }

static FILE *fev, *fsec, *fslip, *fpcap, *fdrops;
static const char *o_drops;                       // --pcap-drops: the capture's usbmon drops by second
static int64_t *drop_t; static uint32_t *drop_n; static size_t drop_len;
static int mon_fd = -1;                           // live mode: the usbmon file (drop statistics)
static uint64_t evid_bytes;
static int evid_full;
static double now_t(const struct mon_hdr *h) { return (double)h->ts_sec + h->ts_usec / 1e6; }
static int64_t ifloor(double x) { int64_t i = (int64_t)x; return i - (x < (double)i); }
static double wall(void) { struct timespec w; clock_gettime(CLOCK_REALTIME, &w); return w.tv_sec + w.tv_nsec / 1e9; }

// ---- the evidence: per endpoint direction, every packet and every IN frame in one bucket ----
struct dir {
	uint64_t urbs, urb_err, urb_stopped, urb_lost, sub_lost;   // URBs ended; failed; stopped; never completed;
	                                                           // never submitted
	uint64_t pkts, pkt_5, pkt_6, pkt_7, pkt_empty, pkt_err, pkt_odd, pkt_stopped, pkt_unread;
	uint64_t frames, frames_odd;
};
struct ramp { uint64_t checked, silent, offramp, unread, slips, sf_skip; };
struct rec {                                      // one record [t - 1, t)
	int64_t t;
	struct dir in, out;
	struct ramp rp;
	uint64_t other, other_stall, stalls, other_stopped, dropped;
	int stats_read;
	double out_first, out_last;                   // its OUT URBs' earliest and latest submission or end, 0: none
	char *slips; size_t slen, scap;               // its lines of slips.jsonl
};
static struct rec cur, held, tot;
static int have_held, tail_done;
static int64_t t0 = -1, sec_t;                    // the record being filled ends at sec_t
static int64_t stop_end = -1;                     // the last planned second, once known
static int done, rc;

// ---- per-device bus accounting (one second, diagnostics) ----
struct devsec { uint64_t iso_in, iso_out, bulk_in, bulk_out, int_in, int_out; uint32_t iso_errpk, urb_err; };
static struct devsec dsec[128];

// ---- the IN endpoint's ramp and schedule state ----
static unsigned o_rbits = 5;                       // --ramp-bits: low bits that carry the channel
#define RAMP_WRAP (1u << (32 - o_rbits))
static struct {
	int started;                 // a ramp frame was seen since the start or the last resync
	int resync;                  // frames went unread or a URB was lost: the next ramp frame starts the ramp again
	uint32_t expect;             // the next ramp counter
	// the gap since the last frame that continued the ramp: what a slip at its end reports
	unsigned g_silent, g_empty, g_host, g_flags;
	double g_from;
	uint64_t silent_run, slips, silent_frames;
	double silent_t;
	int dry_next;                // the host's ring ran dry: the next completion is the first after it
	double last_c;               // last completion time
	int have_sf; int32_t last_sf;
	int sf_failed;               // URBs failed since the last good one: each took its packets' slots
	int sf_step;                 // the start-frame step seen most (learned from the first URBs)
	int sf_learn[4]; int sf_learn_n;
	uint32_t prev_lens[64]; uint32_t prev_n;
	uint64_t c_urbs;
	uint64_t s_lines, s_supp;    // diagnostic event lines written / suppressed this second (EV_LINES_PER_S)
	double s_maxgap;
	int64_t inflight, s_inflight_max, s_inflight_min;
	double dry_since;            // the completion that left the host with no URB queued (0 = none)
} E;
#define FLAG_URB_ERR 2
#define FLAG_SF_GAP 4
#define FLAG_DRY 8
#define FLAG_NO_SCHEDULE 16      // the start-frame step is not known yet: a skip could not be seen
#define FLAG_CONTRADICTS 32      // a URB's own fields contradict its descriptors: its packets' fate is not known

// at most EV_LINES_PER_S diagnostic lines a second (a stopped stream can make every packet an anomaly)
#define EV_LINES_PER_S 200
static int ev_ok(void)
{
	if (E.s_lines < EV_LINES_PER_S) { E.s_lines++; return 1; }
	E.s_supp++; return 0;
}

static void jstr_lens(FILE *f, const uint32_t *l, uint32_t n)
{
	fputc('[', f);
	for (uint32_t i = 0; i < n; i++) fprintf(f, "%s%u", i ? "," : "", l[i]);
	fputc(']', f);
}

// the capture is not what usbmon writes: stop, rc 3
static void malformed(const char *why, double t)
{
	if (rc == 0) {
		rc = 3;
		fprintf(stderr, "usbiso-ramp: malformed capture at %.6f: %s\n", t, why);
		fprintf(fev, "{\"ev\":\"malformed\",\"t\":%.6f,\"why\":\"%s\"}\n", t, why);
	}
	done = 1;
}

// ---- the evidence pcap: every event of the device, counted in the footer ----
static uint64_t events;
static void pcap_rec(const uint8_t *b, uint32_t len)
{
	if (!fpcap || evid_full) return;
	if (evid_bytes + len + 16 > (uint64_t)o_evid_mb << 20) {
		evid_full = 1;
		fprintf(fev, "{\"ev\":\"evidence_full\",\"bytes\":%" PRIu64 "}\n", evid_bytes);
		return;
	}
	const struct mon_hdr *h = (const void *)b;
	uint32_t r[4] = {(uint32_t)h->ts_sec, (uint32_t)h->ts_usec, len, len};
	fwrite(r, sizeof r, 1, fpcap); fwrite(b, len, 1, fpcap); evid_bytes += len + 16;
}

// ---- submissions and completions paired, per endpoint: a URB the capture lost shows ----
// The pending URBs, oldest first. Once the tail closed, its first WAIT entries are the URBs submitted before
// that: each one lost is the tail's (WAIT_INTO), and the tail is written when none of them is pending any more.
#define PEND_N 256
struct pairing {
	uint64_t id[PEND_N]; uint32_t npk[PEND_N]; double ts[PEND_N]; unsigned head, n;
	unsigned wait; struct dir *wait_into;
	double last_end;                              // its last URB's end, 0: none
};
static struct pairing pr_in, pr_out;
static void lost(struct dir *d, uint32_t npk)
{
	d->urb_lost++; d->pkts += npk; d->pkt_unread += npk;
}
// the K oldest pending URBs leave the queue: lost, but for the last one when ENDED (it ended)
static void pair_pop(struct pairing *p, struct dir *d, unsigned k, int ended)
{
	for (unsigned j = 0; j < k; j++)
		if (!ended || j + 1 < k) lost(j < p->wait ? p->wait_into : d, p->npk[(p->head + j) % PEND_N]);
	p->wait -= p->wait < k ? p->wait : k;
	p->head = (p->head + k) % PEND_N; p->n -= k;
}
static void pair_submit(struct pairing *p, struct dir *d, uint64_t id, uint32_t npk, double t)
{
	if (p->n == PEND_N)                       // the oldest never completed
		pair_pop(p, d, 1, 0);
	unsigned i = (p->head + p->n++) % PEND_N;
	p->id[i] = id; p->npk[i] = npk; p->ts[i] = t;
}
// A URB ends (a completion or a submission error). The URBs submitted before it and still pending are lost
// (they end in order). Returns those lost, with *NPK its submission's packets; -1 when it has no submission. A
// submission of another packet count than *NPK (0: not known) is an earlier URB's, whose end was lost: the host uses
// an ID again.
static int pair_end(struct pairing *p, struct dir *d, uint64_t id, uint32_t *npk)
{
	unsigned k, i = 0;
	for (k = 0; k < p->n; k++) {
		i = (p->head + k) % PEND_N;
		if (p->id[i] == id && (!*npk || p->npk[i] == *npk)) break;
	}
	if (k == p->n)
		return -1;
	*npk = p->npk[i];
	pair_pop(p, d, k + 1, 1);
	return (int)k;
}
// pending URBs submitted before T, oldest first
static unsigned pending_before(const struct pairing *p, double t)
{
	unsigned j = 0;
	while (j < p->n && p->ts[(p->head + j) % PEND_N] < t) j++;
	return j;
}

// --pcap-drops: "T N" lines, T ascending; 1 with N for second T, 0 when the file has no line for it
static int drops_at(int64_t t, uint32_t *n)
{
	size_t lo = 0, hi = drop_len;
	while (lo < hi) {
		size_t m = (lo + hi) / 2;
		if (drop_t[m] < t) lo = m + 1; else hi = m;
	}
	if (lo == drop_len || drop_t[lo] != t) return 0;
	*n = drop_n[lo];
	return 1;
}
// a decimal number of at most MAX, digits only, ending at END: 0 with *V and *REST after END, else -1
static int number(const char *s, uint64_t max, char end, uint64_t *v, const char **rest)
{
	const char *p = s;
	for (*v = 0; *p >= '0' && *p <= '9'; p++) {
		if (*v > (max - (uint64_t)(*p - '0')) / 10) return -1;
		*v = *v * 10 + (uint64_t)(*p - '0');
	}
	if (p == s || *p != end) return -1;
	*rest = p + 1;
	return 0;
}
static int drops_load(const char *path)
{
	FILE *f = fopen(path, "r");
	if (!f) { perror(path); return -1; }
	char line[64]; size_t cap = 0; int n = 0;
	while (fgets(line, sizeof line, f)) {
		n++;
		const char *p = line;
		uint64_t t, k;
		if (number(p, INT64_MAX, ' ', &t, &p) < 0 || number(p, UINT32_MAX, '\n', &k, &p) < 0 || *p ||
		    (drop_len && (int64_t)t <= drop_t[drop_len - 1])) {
			fprintf(stderr, "%s:%d: not a \"T N\" line with T ascending and N < 2^32\n", path, n);
			fclose(f);
			return -1;
		}
		if (drop_len == cap) {
			cap = cap ? 2 * cap : 1024;
			drop_t = realloc(drop_t, cap * sizeof *drop_t); drop_n = realloc(drop_n, cap * sizeof *drop_n);
		}
		drop_t[drop_len] = (int64_t)t; drop_n[drop_len++] = (uint32_t)k;
	}
	int bad = ferror(f);
	fclose(f);
	if (bad) { perror(path); return -1; }
	return 0;
}

static void put_dir(FILE *f, const struct dir *d)
{
	fprintf(f, "\"urbs\":%" PRIu64 ",\"urb_err\":%" PRIu64 ",\"urb_stopped\":%" PRIu64 ",\"urb_lost\":%" PRIu64
		",\"sub_lost\":%" PRIu64 ",\"pkts\":%" PRIu64 ",\"pkt_5\":%" PRIu64 ",\"pkt_6\":%" PRIu64 ",\"pkt_7\":%" PRIu64
		",\"pkt_empty\":%" PRIu64 ",\"pkt_err\":%" PRIu64 ",\"pkt_odd\":%" PRIu64 ",\"pkt_stopped\":%" PRIu64
		",\"pkt_unread\":%" PRIu64 ",\"frames\":%" PRIu64 ",\"frames_odd\":%" PRIu64, d->urbs, d->urb_err,
		d->urb_stopped, d->urb_lost, d->sub_lost, d->pkts, d->pkt_5, d->pkt_6, d->pkt_7, d->pkt_empty, d->pkt_err,
		d->pkt_odd, d->pkt_stopped, d->pkt_unread, d->frames, d->frames_odd);
}
static void put_counts(FILE *f, const struct rec *r)
{
	fputs("\"in\":{", f); put_dir(f, &r->in);
	fprintf(f, ",\"checked\":%" PRIu64 ",\"silent\":%" PRIu64 ",\"offramp\":%" PRIu64 ",\"unread\":%" PRIu64
		",\"slips\":%" PRIu64 ",\"sf_skip\":%" PRIu64 "},", r->rp.checked, r->rp.silent, r->rp.offramp, r->rp.unread,
		r->rp.slips, r->rp.sf_skip);
	fputs("\"out\":{", f); put_dir(f, &r->out);
	fprintf(f, "},\"other_ep_err\":%" PRIu64 ",\"other_ep_stall\":%" PRIu64 ",\"host_stalls\":%" PRIu64
		",\"other_ep_stopped\":%" PRIu64 ",\"usbmon_dropped\":%" PRIu64, r->other, r->other_stall, r->stalls,
		r->other_stopped, r->dropped);
}
static void add_rec(struct rec *a, const struct rec *b)
{
	uint64_t *x = (uint64_t *)&a->in; const uint64_t *y = (const uint64_t *)&b->in;
	for (size_t i = 0; i < sizeof a->in / sizeof *x; i++) x[i] += y[i];
	x = (uint64_t *)&a->out; y = (const uint64_t *)&b->out;
	for (size_t i = 0; i < sizeof a->out / sizeof *x; i++) x[i] += y[i];
	x = (uint64_t *)&a->rp; y = (const uint64_t *)&b->rp;
	for (size_t i = 0; i < sizeof a->rp / sizeof *x; i++) x[i] += y[i];
	a->other += b->other; a->other_stall += b->other_stall; a->stalls += b->stalls;
	a->other_stopped += b->other_stopped; a->dropped += b->dropped;
}

// a record is written once the next one closed (or as the tail, once settled): its slips, then its line
static void write_rec(struct rec *r)
{
	fwrite(r->slips, 1, r->slen, fslip);
	fprintf(fsec, "{\"rec\":\"sec\",\"t\":%" PRId64 ",", r->t);
	put_counts(fsec, r);
	fprintf(fsec, ",\"out_first\":%.6f,\"out_last\":%.6f,\"usbmon_stats\":\"%s\"}\n", r->out_first, r->out_last,
		r->stats_read ? "read" : "none");
	add_rec(&tot, r);
}

// The tail closed at T: the URBs submitted before T - 1 and still pending are lost in it; those submitted before T
// are waited for. Once none of them is pending (or the capture ends, or a second passes, or no URB of theirs ended for
// TAIL_GAP seconds: the clock stepped or the stream stopped), it is written.
#define TAIL_GAP 0.010                             // C4's tolerance: 1 % of a second
static int tail_waiting;
static void tail_settle(int64_t t)
{
	struct pairing *ps[2] = {&pr_in, &pr_out};
	struct dir *ds[2] = {&held.in, &held.out};
	for (int k = 0; k < 2; k++) {
		ps[k]->wait = 0;
		pair_pop(ps[k], ds[k], pending_before(ps[k], (double)(t - 1)), 0);
		ps[k]->wait = pending_before(ps[k], (double)t);
		ps[k]->wait_into = ds[k];
	}
	tail_waiting = 1;
}
static void tail_write(int lose_waiting)
{
	if (lose_waiting) {
		pair_pop(&pr_in, &held.in, pr_in.wait, 0);
		pair_pop(&pr_out, &held.out, pr_out.wait, 0);
	}
	if (pr_in.wait || pr_out.wait) return;
	write_rec(&held);
	have_held = tail_waiting = 0; tail_done = 1; done = 1;
}
static int tail_broken(const struct pairing *p, double t) { return tail_waiting && p->wait && t - p->last_end >= TAIL_GAP; }

static void clear_rec(struct rec *r, int64_t t)
{
	char *s = r->slips; size_t scap = r->scap;
	memset(r, 0, sizeof *r);
	r->slips = s; r->scap = scap; r->t = t;
}

// the record that ends at T closes: its drops and pending URBs; the one before it is written
static void close_record(int64_t t)
{
	struct mon_stats st = {0, 0};
	int read = 0;
	if (mon_fd >= 0)
		read = ioctl(mon_fd, MON_IOCG_STATS, &st) == 0;   // the kernel clears the count on each read
	else if (o_drops)
		read = drops_at(t, &st.dropped);
	if (t < t0) {                                 // before the lead: the ramp and the pairing only
		clear_rec(&cur, t + 1);
		return;
	}
	if (tail_waiting) {                           // a second after the tail: what it still waits for is lost
		tail_write(1);
		return;
	}
	if (read && fdrops) fprintf(fdrops, "%" PRId64 " %u\n", t, st.dropped);
	if (st.dropped)
		fprintf(fev, "{\"ev\":\"usbmon_drop\",\"t\":%" PRId64 ",\"dropped\":%u}\n", t, st.dropped);
	cur.t = t; cur.dropped = st.dropped; cur.stats_read = read;
	fprintf(fev, "{\"ev\":\"second\",\"t\":%" PRId64 ",\"maxgap_ms\":%.3f,\"inflight_max\":%" PRId64 ",\"inflight_min\":%" PRId64
		",\"suppressed\":%" PRIu64 ",\"devs\":{", t, E.s_maxgap * 1e3, E.s_inflight_max,
		E.s_inflight_min == INT64_MAX ? -1 : E.s_inflight_min, E.s_supp);
	int first = 1;
	for (int d = 0; d < 128; d++) {
		struct devsec *x = &dsec[d];
		if (!(x->iso_in | x->iso_out | x->bulk_in | x->bulk_out | x->int_in | x->int_out | x->iso_errpk | x->urb_err)) continue;
		fprintf(fev, "%s\"%d\":[%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%u,%u]",
			first ? "" : ",", d, x->iso_in, x->iso_out, x->bulk_in, x->bulk_out, x->int_in, x->int_out, x->iso_errpk, x->urb_err);
		first = 0;
	}
	fputs("}}\n", fev);
	memset(dsec, 0, sizeof dsec);
	E.s_maxgap = 0; E.s_inflight_max = E.inflight; E.s_inflight_min = INT64_MAX; E.s_lines = E.s_supp = 0;
	if (have_held) write_rec(&held);
	struct rec x = held; held = cur; cur = x; have_held = 1;
	clear_rec(&cur, t + 1);
	if (stop_end >= 0 && t == stop_end + 1) {    // the tail
		tail_settle(t);
		tail_write(0);
	}
}

static void slip_line(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void slip_line(const char *fmt, ...)
{
	char line[256];
	va_list ap; va_start(ap, fmt);
	int n = vsnprintf(line, sizeof line, fmt, ap);
	va_end(ap);
	if (n < 0 || (size_t)n >= sizeof line) return;
	if (cur.slen + (size_t)n > cur.scap) {
		cur.scap = cur.scap ? 2 * cur.scap + (size_t)n : 4096;
		cur.slips = realloc(cur.slips, cur.scap);
	}
	memcpy(cur.slips + cur.slen, line, (size_t)n); cur.slen += (size_t)n;
}

static inline uint32_t le32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }

static void gap_retire(double t)
{
	E.g_silent = E.g_empty = E.g_host = E.g_flags = 0; E.g_from = t;
	if (!E.sf_step) E.g_flags = FLAG_NO_SCHEDULE;
}

// one packet's whole frames through the ramp check: each is checked, silent or off-ramp
static void ramp_packet(const struct mon_hdr *h, const uint8_t *p, unsigned nfr, unsigned pk, const uint32_t *lens, uint32_t nd)
{
	const unsigned fsz = (unsigned)(o_chans * o_ssize);
	double t = now_t(h);
	for (unsigned f = 0; f < nfr; f++) {
		const uint8_t *q = p + (size_t)f * fsz + (size_t)o_chf * o_ssize;
		uint32_t v0 = le32(q), any = 0; int ok = (v0 & ((1u << o_rbits) - 1)) == 0;
		for (int c = 0; c < o_chn; c++) {
			uint32_t v = le32(q + (size_t)c * o_ssize);
			any |= v;
			if (v != v0 + (uint32_t)c) ok = 0;
		}
		if (!any) {                                   // silence: before the ramp, or a hole inside it
			cur.rp.silent++; E.g_silent++;
			if (E.started && !E.silent_run) {
				E.silent_t = t;
				fprintf(fev, "{\"ev\":\"silent_start\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"pkt\":%u,\"frame\":%u}\n", t, h->id, pk, f);
			}
			if (E.started) E.silent_run++;        // the counter is not advanced: the frames after it show the hole
			continue;
		}
		if (E.silent_run) {
			fprintf(fev, "{\"ev\":\"silent\",\"t\":%.6f,\"t_end\":%.6f,\"frames\":%" PRIu64 ",\"urb\":%" PRIu64 ",\"pkt\":%u}\n",
				E.silent_t, t, E.silent_run, h->id, pk);
			E.silent_frames += E.silent_run; E.silent_run = 0;
		}
		if (!ok) {
			cur.rp.offramp++;
			if (ev_ok())
				fprintf(fev, "{\"ev\":\"offramp\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"v0\":%u}\n",
					t, h->id, h->start_frame, pk, f, v0);
			if (E.started && !E.resync) E.expect = (E.expect + 1) % RAMP_WRAP;
			continue;
		}
		uint32_t k = v0 >> o_rbits;
		if (!E.started || E.resync) {
			fprintf(fev, "{\"ev\":\"ramp_start\",\"t\":%.6f,\"k\":%u,\"urb\":%" PRIu64 ",\"pkt\":%u,\"frame\":%u,\"resync\":%d}\n",
				t, k, h->id, pk, f, E.resync);
			E.started = 1; E.resync = 0; E.expect = k;
		}
		if (k != E.expect) {
			int32_t step = (int32_t)(((k - E.expect + RAMP_WRAP / 2) % RAMP_WRAP)) - (int32_t)(RAMP_WRAP / 2);
			cur.rp.slips++; E.slips++;
			slip_line("{\"t\":%.6f,\"gap_from\":%.6f,\"step\":%d,\"silent_in_gap\":%u,\"empty_in_gap\":%u,\"host_pkts\":%u,"
				  "\"host_flags\":%u}\n", t, E.g_from, step, E.g_silent, E.g_empty, E.g_host, E.g_flags);
			fprintf(fev, "{\"ev\":\"slip\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"expect\":%u,\"got\":%u,"
				"\"step\":%d,\"lens\":", t, h->id, h->start_frame, pk, f, E.expect, k, step);
			jstr_lens(fev, lens, nd); fputs(",\"prev_lens\":", fev); jstr_lens(fev, E.prev_lens, E.prev_n); fputs("}\n", fev);
		}
		gap_retire(t);                                // the ramp continues from this frame
		E.expect = (k + 1) % RAMP_WRAP;
		cur.rp.checked++;
	}
}

// the bus around a host stall: the last BUSCTX_N events of every other device/endpoint of the bus (control with
// its setup bytes, bulk, interrupt, other iso), dumped as one "busctx" line when a completion gap > 5 ms ends
#define BUSCTX_N 96
static struct { double t; char type; uint8_t xfer, ep, dev; int32_t status; uint32_t len; uint8_t setup[8]; int has_setup; } bctx[BUSCTX_N];
static unsigned bctx_n;
static void busctx_note(const struct mon_hdr *h, double t)
{
	unsigned i = bctx_n++ % BUSCTX_N;
	bctx[i].t = t; bctx[i].type = (char)h->type; bctx[i].xfer = h->xfer_type; bctx[i].ep = h->epnum; bctx[i].dev = h->devnum;
	bctx[i].status = h->status; bctx[i].len = h->len_urb; bctx[i].has_setup = (h->xfer_type == 2 && h->type == 'S' && h->flag_setup == 0);
	if (bctx[i].has_setup) memcpy(bctx[i].setup, h->s.setup, 8);
}
static void busctx_dump(double t, double since)
{
	unsigned n = bctx_n < BUSCTX_N ? bctx_n : BUSCTX_N, first = bctx_n - n, k = 0;
	fprintf(fev, "{\"ev\":\"busctx\",\"t\":%.6f,\"since\":%.6f,\"events\":[", t, since);
	for (unsigned j = first; j < bctx_n; j++) {
		unsigned i = j % BUSCTX_N;
		if (bctx[i].t < since) continue;
		fprintf(fev, "%s[%.6f,\"%c\",%u,%u,%u,%d,%u", k++ ? "," : "", bctx[i].t, bctx[i].type, bctx[i].xfer, bctx[i].dev, bctx[i].ep,
			bctx[i].status, bctx[i].len);
		if (bctx[i].has_setup) fprintf(fev, ",\"%02x%02x%02x%02x%02x%02x%02x%02x\"", bctx[i].setup[0], bctx[i].setup[1], bctx[i].setup[2],
			bctx[i].setup[3], bctx[i].setup[4], bctx[i].setup[5], bctx[i].setup[6], bctx[i].setup[7]);
		fputc(']', fev);
	}
	fputs("]}\n", fev);
}

// a completion's NPK packets into the buckets of D, ND of them with their descriptor in the capture; on the IN
// endpoint the payload goes through the ramp check. The URB's own fields must agree with its descriptors: no more
// errors than the descriptors in error, its length the sum of theirs. If not, every packet counts in error, and
// the gap of a slip after it is not the host's (the contradiction shows an error, not which packets were lost).
static void packets(const struct mon_hdr *h, const uint8_t *data, uint32_t dlen, const struct mon_isodesc *d, uint32_t nd,
		    uint32_t npk, struct dir *D, int in)
{
	const unsigned fsz = (unsigned)(o_chans * o_ssize);
	double t = now_t(h);
	uint32_t lens[64]; uint32_t n = nd < 64 ? nd : 64;
	uint32_t nerr = 0; uint64_t sum = 0;
	for (uint32_t i = 0; i < nd; i++) {
		if (d[i].length > PKT_MAX) { malformed("an iso packet longer than 3072 bytes", t); return; }
		nerr += d[i].status != 0; sum += d[i].length;
		if (i < n) lens[i] = d[i].length;
	}
	int disagree = h->s.iso.error_count > (int32_t)nerr || (nd == npk ? h->len_urb != sum : h->len_urb < sum);
	if (disagree && ev_ok())
		fprintf(fev, "{\"ev\":\"urb_disagrees\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"error_count\":%d,"
			"\"desc_errors\":%u,\"len\":%u,\"desc_len\":%" PRIu64 "}\n", t, h->epnum, h->id, h->s.iso.error_count, nerr,
			h->len_urb, sum);
	D->pkts += npk;
	D->pkt_unread += npk - nd;                        // descriptors the capture does not hold
	if (npk > nd && in) E.resync = 1;
	for (uint32_t i = 0; i < nd; i++) {
		uint32_t L = d[i].length, fr = L / fsz;
		if (h->status != 0 || d[i].status != 0 || disagree) {   // the host's report: not received
			D->pkt_err++;
			if (in && (h->status != 0 || d[i].status != 0)) E.g_host++;
			else if (in) E.g_flags |= FLAG_CONTRADICTS;    // an error, but no evidence these packets were lost
			if (ev_ok()) fprintf(fev, "{\"ev\":\"pkterr\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,"
				"\"status\":%d,\"urb_status\":%d,\"len\":%u}\n", t, h->epnum, h->id, h->start_frame, i, d[i].status, h->status, L);
			continue;
		}
		if (!L) {                                     // received empty: the device had nothing to send
			D->pkt_empty++;
			if (in) E.g_empty++;
			if (ev_ok()) {
				fprintf(fev, "{\"ev\":\"zlp\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"lens\":",
					t, h->epnum, h->id, h->start_frame, i);
				jstr_lens(fev, lens, n); fputs("}\n", fev);
			}
			continue;
		}
		D->frames += fr;
		if (in && (uint64_t)d[i].offset + L > dlen) { // received, but its payload is not in the capture
			D->pkt_unread++; cur.rp.unread += fr; E.resync = 1;
			continue;
		}
		if (L % fsz || fr < 5 || fr > 7) {
			D->pkt_odd++; D->frames_odd += fr;
			if (ev_ok()) {
				fprintf(fev, "{\"ev\":\"oddpkt\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"len\":%u,\"lens\":",
					t, h->epnum, h->id, h->start_frame, i, L);
				jstr_lens(fev, lens, n); fputs("}\n", fev);
			}
		} else if (fr == 5) D->pkt_5++;
		else if (fr == 6) D->pkt_6++;
		else D->pkt_7++;
		if (in) ramp_packet(h, data + d[i].offset, fr, i, lens, n);
	}
	if (in) { memcpy(E.prev_lens, lens, n * sizeof *lens); E.prev_n = n; }
}

// the IN endpoint's schedule: each good URB starts where the previous one ended, failed ones taking their slots
static void in_schedule(const struct mon_hdr *h, uint32_t nd, double t)
{
	if (h->type != 'C' || h->status != 0) { E.sf_failed++; return; }
	if (E.have_sf) {
		int step = h->start_frame - E.last_sf;
		if (E.sf_learn_n < 4 && !E.sf_failed) E.sf_learn[E.sf_learn_n++] = step;
		if (E.sf_learn_n == 4 && !E.sf_step) {
			if (E.sf_learn[1] == E.sf_learn[2] && E.sf_learn[2] == E.sf_learn[3] && E.sf_learn[3] > 0) {
				E.sf_step = E.sf_learn[3];
				fprintf(fev, "{\"ev\":\"sf_step\",\"t\":%.6f,\"step\":%d,\"ndesc\":%u}\n", t, E.sf_step, nd);
			} else E.sf_learn_n = 0;
		}
		// start_frame wraps (xHCI: 14-bit microframes or 11-bit frames): the skip modulo 2^11
		unsigned skip = (unsigned)(step - E.sf_step * (1 + E.sf_failed)) & 0x7ff;
		if (E.sf_step && skip) {
			unsigned pk = skip * nd / (unsigned)E.sf_step;   // the packets those (micro)frames held
			fprintf(fev, "{\"ev\":\"sfgap\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"prev_sf\":%d,\"step\":%d,\"expected\":%d,"
				"\"failed_between\":%d}\n", t, h->id, h->start_frame, E.last_sf, step, E.sf_step, E.sf_failed);
			E.g_flags |= FLAG_SF_GAP; E.g_host += pk; cur.rp.sf_skip += pk;
		}
	}
	E.have_sf = 1; E.last_sf = h->start_frame; E.sf_failed = 0;
}

static void in_complete(const struct mon_hdr *h, const uint8_t *data, uint32_t dlen, const struct mon_isodesc *d, uint32_t nd,
			uint32_t npk)
{
	double t = now_t(h);
	E.c_urbs++;
	// URBs the host still has queued after this one: exact once the URBs queued before the capture started have
	// completed (well within the first 200). 0 = the host's ring ran dry: the controller had nothing to schedule
	// until the resubmission, so microframes could go unpolled (an xHCI without contiguous frame IDs hides
	// that from start_frame)
	if (E.c_urbs > 200 && h->status == 0) {
		if (E.inflight < E.s_inflight_min) E.s_inflight_min = E.inflight;
		if (E.inflight == 0) E.dry_since = t;       // reported at the next submission, with how long it lasted
	}
	if (E.last_c > 0) {
		double g = t - E.last_c;
		if (g > E.s_maxgap) E.s_maxgap = g;
		if (g * 1e3 > o_cgap_ms) {
			fprintf(fev, "{\"ev\":\"cgap\",\"t\":%.6f,\"gap_ms\":%.3f,\"urb\":%" PRIu64 "}\n", t, g * 1e3, h->id);
			if (g > 0.005) busctx_dump(t, E.last_c - 0.010);
		}
	}
	E.last_c = t;
	if (E.dry_next) { E.g_flags |= FLAG_DRY; E.dry_next = 0; }
	if (h->status != 0) E.g_flags |= FLAG_URB_ERR;
	in_schedule(h, nd, t);
	packets(h, data, dlen, d, nd, npk, &cur.in, 1);
}

static void urb_error_line(const struct mon_hdr *h, uint32_t nd)
{
	fprintf(fev, "{\"ev\":\"urberr\",\"t\":%.6f,\"type\":\"%c\",\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"status\":%d,"
		"\"error_count\":%d,\"ndesc\":%u}\n", now_t(h), h->type, h->epnum, h->id, h->status, h->s.iso.error_count, nd);
}

// an unlinked status: the host stopped the URB's stream (usb_unlink_urb, usb_kill_urb, a disconnect)
static int unlinked(int32_t status) { return status == -ENOENT || status == -ECONNRESET || status == -ESHUTDOWN; }

// the record's extremes of the OUT URBs' times: usbmon's need not come in order
static void out_time(double t)
{
	if (!cur.out_first || t < cur.out_first) cur.out_first = t;
	if (t > cur.out_last) cur.out_last = t;
}

// one URB of a measured endpoint ends: a completion, or a submission error with no packet sent
static void urb_end(const struct mon_hdr *h, const uint8_t *b, uint32_t cap, int in)
{
	struct pairing *pr = in ? &pr_in : &pr_out;
	struct dir *D = in ? &cur.in : &cur.out;
	double t = now_t(h);
	uint32_t npk = h->type == 'C' ? (uint32_t)h->s.iso.numdesc : 0;
	if (tail_broken(pr, t)) { tail_write(1); return; }
	pr->last_end = t;
	int nlost = pair_end(pr, D, h->id, &npk);
	if (in && E.inflight > 0) E.inflight--;       // a capture that starts mid-stream sees completions first
	if (nlost < 0) {                              // its submission is not in the capture
		D->sub_lost++;
		if (!npk) npk = (uint32_t)(in ? o_ppu_in : o_ppu_out);
	}
	if (in && nlost != 0) {                       // the capture lost events: the ramp and the schedule start again
		E.resync = 1; E.have_sf = 0; E.sf_failed = 0;
	}
	D->urbs++;
	if (!in) out_time(t);
	if (h->type == 'C' && unlinked(h->status)) {  // stopped: its packets neither played nor failed
		D->urb_stopped++; D->pkts += npk; D->pkt_stopped += npk;
		urb_error_line(h, h->ndesc);
		if (in) { E.resync = 1; E.have_sf = 0; E.sf_failed = 0; }
		return;
	}
	if (h->type == 'E' || h->status != 0) {
		D->urb_err++;
		urb_error_line(h, h->ndesc);
	}
	if (h->type == 'E') {                         // no packet was sent: each one the host's loss
		D->pkts += npk; D->pkt_err += npk;
		if (in) { E.g_host += npk; E.g_flags |= FLAG_URB_ERR; in_schedule(h, 0, t); }
		return;
	}
	uint32_t lendesc = h->ndesc * (uint32_t)sizeof(struct mon_isodesc);
	if (lendesc > cap) lendesc = cap - cap % 16;
	uint32_t nd = lendesc / 16;                   // <= ndesc = numdesc = npk (event() checked)
	const struct mon_isodesc *d = (const void *)(b + 64);
	if (in)
		in_complete(h, b + 64 + lendesc, cap - lendesc, d, nd, npk);
	else
		packets(h, NULL, 0, d, nd, npk, &cur.out, 0);
}

// A host stall: IN, OUT and feedback were all completing, then none of them did for more than STALL_US. A silent
// device does not do that: the host controller still ends its URBs, in error. The host keeps 4 feedback URBs of 1 ms
// queued (SYNC_URBS, sound/usb/card.h): a longer stall runs that queue dry, and the host itself misses the next
// feedback packets. In whole microseconds, as usbmon gives them: a double of the epoch is off by up to 0.2 us.
#define STALL_US 4000
enum { S_IN, S_OUT, S_FEEDBACK, S_N };
#define S_AUDIO (1u << S_IN | 1u << S_OUT)
static struct {
	int64_t last[S_N], newest;                    // each endpoint's last completion, and the newest of all
	int64_t ended;                                // the first completion after the stall
	unsigned seen, back;                          // endpoints that completed at all; since the stall
	int over, counted;                            // it excuses nothing (more); it is in a record's host_stalls
} stall = { .over = 1 };
static int64_t usec(const struct mon_hdr *h) { return h->ts_sec * 1000000 + h->ts_usec; }
static void stall_note(int k, int64_t t)           // a URB of endpoint K completed at T
{
	if (stall.seen && t < stall.newest) {         // the clock went back: the stall's times prove nothing
		stall.over = 1;
	} else if (stall.seen && t - stall.newest > STALL_US) {
		int all = stall.seen == (1u << S_N) - 1;
		for (int i = 0; i < S_N; i++) all &= stall.newest - stall.last[i] < STALL_US;
		stall.over = !all; stall.ended = t; stall.back = 0; stall.counted = 0;
	}
	if (!stall.seen || t > stall.newest) stall.newest = t;
	stall.last[k] = t;
	stall.seen |= 1u << k;
	stall.back |= 1u << k;
}
// a stall ended less than STALL_US before T, and both audio endpoints complete again
static int after_stall(int64_t t)
{
	return !stall.over && t - stall.ended < STALL_US && (stall.back & S_AUDIO) == S_AUDIO;
}

// a URB of another iso endpoint of the device (feedback) ends: stopped, or its failures. The host controller can end
// it with status 0 and no error count while a packet failed (xHCI does): its descriptors say so. A packet of another
// length than a feedback value's is one the device did not send, or not whole
#define FEEDBACK_LEN 4
static void other_end(const struct mon_hdr *h, const uint8_t *b, uint32_t cap)
{
	const struct mon_isodesc *d = (const void *)(b + 64);
	uint64_t nerr = 0, missed = 0;             // failed packets; of those, missed by the host or empty
	if (h->type == 'C' && unlinked(h->status)) { cur.other_stopped++; return; }
	if (h->type == 'E') { cur.other++; return; }
	if (h->ndesc > cap / sizeof *d) { malformed("another endpoint's iso descriptors cut", now_t(h)); return; }
	for (uint32_t i = 0; i < h->ndesc; i++) {
		nerr += d[i].status != 0 || d[i].length != FEEDBACK_LEN;
		missed += (d[i].status == 0 || d[i].status == -EXDEV) && d[i].length == 0;
	}
	if (nerr && nerr == missed && h->status == 0 && h->s.iso.error_count <= (int64_t)nerr && after_stall(usec(h))) {
		cur.other_stall += nerr;
		cur.stalls += !stall.counted;             // in the record of its first missed packet
		stall.counted = 1;
		return;
	}
	if (h->s.iso.error_count > (int64_t)nerr) nerr = (uint64_t)h->s.iso.error_count;
	cur.other += nerr + (h->status != 0);
}

static void header(int64_t t)
{
	fprintf(fsec, "{\"rec\":\"header\",\"schema\":4,\"t0\":%" PRId64 ",\"dev\":%d,\"ramp_bits\":%u,\"ppu_in\":%d,"
		"\"ppu_out\":%d,\"reader\":\"%s\"}\n", t, o_dev, o_rbits, o_ppu_in, o_ppu_out, READER_SRC);
}

static void start(double t)
{
	int64_t first = -ifloor(-(t + 0.5));       // every URB queued before the capture has completed by then
	t0 = o_t0 >= 0 ? o_t0 : first + 1;
	if (t0 - 1 < first) {
		fprintf(stderr, "usbiso-ramp: --t0 %" PRId64 " is less than 1.5 s after the capture's first event\n", t0);
		rc = 3; done = 1;
	}
	sec_t = ifloor(t) + 1;
	clear_rec(&cur, sec_t);
	header(t0);
}

static void event(const uint8_t *b, uint32_t avail)
{
	const struct mon_hdr *h = (const void *)b;
	if (h->type == '@' || done) return;
	if (o_bus >= 0 && h->busnum != o_bus) return;
	int mine = h->devnum == o_dev;
	if (h->ts_sec < 0 || h->ts_sec > INT32_MAX * 1000LL || h->ts_usec < 0 || h->ts_usec >= 1000000) {
		if (mine) malformed("a time out of range", 0);
		return;
	}
	double t = now_t(h);
	if (mine) { events++; pcap_rec(b, avail); }
	if (t0 < 0) {                                 // the device's first event: the records start after it
		if (!mine) return;
		start(t);
		if (done) return;
	}
	if (mine && t < (double)(sec_t - 1) - 0.010) { malformed("time went back", t); return; }
	while (mine && t >= (double)sec_t && !done) close_record(sec_t++);   // the device's own events only
	if (done) return;
	uint64_t cap64 = h->len_cap;
	if (64 + cap64 > avail) cap64 = avail - 64;
	uint32_t cap = (uint32_t)cap64;
	int in = h->epnum & 0x80;
	if (sec_t > t0) {
		struct devsec *x = &dsec[h->devnum & 127];
		if (h->type == 'C') {
			if (h->status) x->urb_err++;
			uint64_t n = h->len_urb;
			switch (h->xfer_type) {
			case 0:
				if (in) x->iso_in += n; else x->iso_out += n;
				x->iso_errpk += (uint32_t)(h->s.iso.error_count > 0 ? h->s.iso.error_count : 0);
				break;
			case 1: if (in) x->int_in += n; else x->int_out += n; break;
			case 3: if (in) x->bulk_in += n; else x->bulk_out += n; break;
			}
		}
		if (!(mine && h->xfer_type == 0))              // the bridge's own iso endpoints are the measured stream
			busctx_note(h, t);
	}
	if (!mine || h->xfer_type != 0) return;
	int ep_in = h->epnum == o_ep, ep_out = h->epnum == o_ep_out;
	if (h->type == 'C') stall_note(ep_in ? S_IN : ep_out ? S_OUT : S_FEEDBACK, usec(h));
	if (!ep_in && !ep_out) {
		if (h->type != 'S') other_end(h, b, cap);
		return;
	}
	if (h->type != 'E') {
		int32_t nd = h->s.iso.numdesc;
		if (nd < 0 || nd > NUMDESC_MAX || h->ndesc != (uint32_t)(nd < ISODESC_MAX ? nd : ISODESC_MAX)) {
			malformed("iso descriptor counts out of range", t);
			return;
		}
		if (ep_in ? nd != o_ppu_in : nd < 1 || nd > o_ppu_out) {
			malformed("a URB of a packet count its endpoint does not have", t);
			return;
		}
		if (h->type == 'C' && (h->s.iso.error_count < 0 || h->s.iso.error_count > nd)) {
			malformed("an iso error count out of range", t);
			return;
		}
	}
	if (h->type == 'S') {
		if (ep_out) out_time(t);
		// a submission whose descriptors the capture cut is not one: its completion shows a lost submission
		if (cap >= h->ndesc * 16u)
			pair_submit(ep_in ? &pr_in : &pr_out, ep_in ? &cur.in : &cur.out, h->id, (uint32_t)h->s.iso.numdesc, t);
		if (!ep_in) return;
		E.inflight++;                            // the host's queue is the capture's state: counted from its start
		if (E.inflight > E.s_inflight_max) E.s_inflight_max = E.inflight;
		if (E.dry_since > 0) {                   // the ring was dry from that completion until this submission
			fprintf(fev, "{\"ev\":\"ringlow\",\"t\":%.6f,\"dry_ms\":%.3f,\"urb\":%" PRIu64 "}\n",
				E.dry_since, (t - E.dry_since) * 1e3, h->id);
			E.dry_since = 0; E.dry_next = 1;
		}
		return;
	}
	if (h->type == 'C' || h->type == 'E')
		urb_end(h, b, cap, ep_in);
	if (tail_waiting)
		tail_write(0);
}

static int run_live(void)
{
	char dev[32]; snprintf(dev, sizeof dev, "/dev/usbmon%d", o_bus);
	mon_fd = open(dev, O_RDONLY | O_NONBLOCK);
	if (mon_fd < 0) { perror(dev); return 2; }
	/* mon_bin caps the ring at BUFF_MAX = 1200 KiB (EINVAL above it): ask for --ring-mb, then fall back to the cap */
	if (ioctl(mon_fd, MON_IOCT_RING_SIZE, (unsigned long)o_ring_mb << 20) < 0 &&
	    ioctl(mon_fd, MON_IOCT_RING_SIZE, 1200UL * 1024) < 0) perror("MON_IOCT_RING_SIZE");
	long rs = ioctl(mon_fd, MON_IOCQ_RING_SIZE);
	if (rs <= 0) { perror("MON_IOCQ_RING_SIZE"); return 2; }
	uint8_t *rb = mmap(NULL, (size_t)rs, PROT_READ, MAP_SHARED, mon_fd, 0);
	if (rb == MAP_FAILED) { perror("mmap"); return 2; }
	fprintf(fev, "{\"ev\":\"ring\",\"bytes\":%ld}\n", rs);
	uint32_t vec[4096]; uint32_t nflush = 0;
	double start_wall = wall();
	while (!done) {
		double now = wall();
		if (stop_end < 0 && (stop_sig || (o_secs > 0 && now - start_wall >= o_secs)))
			stop_end = ifloor(now);
		if (stop_end >= 0 && now > (double)stop_end + 4) return 1;   // no event came after the tail
		struct mon_mfetch mf = {vec, 4096, nflush};
		if (ioctl(mon_fd, MON_IOCX_MFETCH, &mf) < 0) {
			nflush = 0;                               // the flush was done before the wait
			if (errno == EAGAIN || errno == EINTR) {
				struct pollfd p = {mon_fd, POLLIN, 0}; poll(&p, 1, 200); continue;
			}
			perror("MON_IOCX_MFETCH"); return 2;
		}
		for (uint32_t i = 0; i < mf.nfetch && !done; i++) {
			uint32_t off = vec[i];
			if (off + 64 > (uint32_t)rs) continue;
			const struct mon_hdr *h = (const void *)(rb + off);
			uint32_t avail = (uint32_t)rs - off;
			if (h->type != '@' && 64 + (uint64_t)h->len_cap < avail) avail = 64 + h->len_cap;
			event(rb + off, h->type == '@' ? 64 : avail);
		}
		nflush = mf.nfetch;
	}
	return 0;
}

static int run_pcap(void)
{
	FILE *f = fopen(o_pcap, "rb");
	if (!f) { perror(o_pcap); return 2; }
	uint32_t g[6];
	if (fread(g, 4, 6, f) != 6 || (g[0] != 0xa1b2c3d4u && g[0] != 0xa1b23c4du)) { fprintf(stderr, "%s: not a little-endian pcap\n", o_pcap); return 2; }
	if (g[5] != 220) { fprintf(stderr, "%s: linktype %u, want 220 (USB_LINUX_MMAPPED)\n", o_pcap, g[5]); return 2; }
	uint8_t *buf = malloc(REC_MAX); uint32_t r[4];
	size_t n = 0;
	// every record's framing to the file's end, read or not: a capture cut after its tail is still cut
	while (!stop_sig && (n = fread(r, 1, sizeof r, f)) == sizeof r) {
		if (r[2] < 64 || r[2] > REC_MAX || r[2] > r[3]) { malformed("a pcap record length out of range", 0); break; }
		if (fread(buf, 1, r[2], f) != r[2]) { malformed("a pcap record cut short", 0); break; }
		if (!done) event(buf, r[2]);
	}
	if (n && n != sizeof r) malformed("a pcap record header cut short", 0);
	int err = ferror(f);
	free(buf); fclose(f);
	return err ? 2 : stop_sig ? 1 : 0;
}

// the capture ended: the tail, then the footer
static void finish(void)
{
	if (tail_waiting)                             // the capture ended: what the tail still waits for is lost
		tail_write(1);
	if (!tail_done && have_held)
		write_rec(&held);
	if (!tail_done && rc == 0) {
		fprintf(stderr, "usbiso-ramp: the capture ended before its tail\n");
		rc = 3;
	}
	if (t0 < 0) header(0);
	int64_t end = tail_done ? stop_end : (t0 < 0 ? 0 : t0);
	fprintf(fsec, "{\"rec\":\"footer\",\"end\":%" PRId64 ",\"seconds\":%" PRId64 ",", end, t0 < 0 ? 0 : end - t0);
	put_counts(fsec, &tot);
	fprintf(fsec, ",\"events\":%" PRIu64 ",\"rc\":%d}\n", events, rc);
}

int main(int argc, char **argv)
{
	static const struct option lo[] = {
		{"live", 1, 0, 'l'}, {"pcap", 1, 0, 'p'}, {"dev", 1, 0, 'd'}, {"ep", 1, 0, 'e'}, {"ep-out", 1, 0, 'O'},
		{"channels", 1, 0, 'c'}, {"ssize", 1, 0, 's'}, {"ch-first", 1, 0, 'f'}, {"ch-n", 1, 0, 'n'}, {"seconds", 1, 0, 't'},
		{"out", 1, 0, 'o'}, {"ring-mb", 1, 0, 'r'}, {"evidence-mb", 1, 0, 'E'}, {"no-evidence", 0, 0, 'N'},
		{"cgap-ms", 1, 0, 'g'}, {"ramp-bits", 1, 0, 'b'}, {"pcap-drops", 1, 0, 'D'}, {"t0", 1, 0, 'T'}, {"end", 1, 0, 'Z'},
		{"ppu-in", 1, 0, 'i'}, {"ppu-out", 1, 0, 'u'}, {0, 0, 0, 0}};
	int c;
	while ((c = getopt_long(argc, argv, "", lo, NULL)) != -1) {
		switch (c) {
		case 'l': o_bus = atoi(optarg); break;
		case 'p': o_pcap = optarg; break;
		case 'd': o_dev = atoi(optarg); break;
		case 'e': o_ep = (int)strtol(optarg, NULL, 0); break;
		case 'O': o_ep_out = (int)strtol(optarg, NULL, 0); break;
		case 'c': o_chans = atoi(optarg); break;
		case 's': o_ssize = atoi(optarg); break;
		case 'f': o_chf = atoi(optarg); break;
		case 'n': o_chn = atoi(optarg); break;
		case 't': o_secs = atof(optarg); break;
		case 'o': o_out = optarg; break;
		case 'r': o_ring_mb = (unsigned)atoi(optarg); break;
		case 'E': o_evid_mb = (unsigned)atoi(optarg); break;
		case 'N': o_no_evid = 1; break;
		case 'g': o_cgap_ms = atof(optarg); break;
		case 'b': o_rbits = (unsigned)atoi(optarg); break;
		case 'D': o_drops = optarg; break;
		case 'T': o_t0 = strtoll(optarg, NULL, 10); break;
		case 'Z': o_end = strtoll(optarg, NULL, 10); break;
		case 'i': o_ppu_in = atoi(optarg); break;
		case 'u': o_ppu_out = atoi(optarg); break;
		default: return 2;
		}
	}
	if (o_dev < 0 || o_dev > 127 || (o_bus < 0) == !o_pcap || (o_drops && !o_pcap) || (o_end >= 0) != !!o_pcap || o_ssize != 4 ||
	    o_chf + o_chn > o_chans || o_chn < 1 || o_rbits < 1 || o_rbits > 8 || o_chn > (1 << o_rbits) || !(o_ep & 0x80) ||
	    (o_ep_out & 0x80) || o_ppu_in < 1 || o_ppu_in > NUMDESC_MAX || o_ppu_out < 1 || o_ppu_out > NUMDESC_MAX) {
		fprintf(stderr, "usage: usbiso-ramp (--live BUS | --pcap FILE [--pcap-drops FILE] --end E) --dev N [--ep 0x82] "
			"[--ep-out 0x01] [--ppu-in 8 --ppu-out 8] [--channels 32 --ssize 4 --ch-first 8 --ch-n 8] [--seconds S] "
			"[--out DIR] [--ring-mb 128] [--evidence-mb 16384 | --no-evidence] [--cgap-ms 2] [--ramp-bits 5] [--t0 T]\n"
			"(--ssize 4 only: the S32_LE gadget)\n");
		return 2;
	}
	if (o_drops && drops_load(o_drops) < 0) return 2;
	stop_end = o_end;
	char p[4096];
	mkdir(o_out, 0755);
	snprintf(p, sizeof p, "%s/events.jsonl", o_out); fev = fopen(p, "w");
	snprintf(p, sizeof p, "%s/sec.jsonl", o_out); fsec = fopen(p, "w");
	snprintf(p, sizeof p, "%s/slips.jsonl", o_out); fslip = fopen(p, "w");
	if (!o_no_evid) {
		snprintf(p, sizeof p, "%s/evidence.pcap", o_out); fpcap = fopen(p, "wb");
		snprintf(p, sizeof p, "%s/evidence.drops", o_out); fdrops = fopen(p, "w");
	}
	if (!fev || !fsec || !fslip || (!o_no_evid && (!fpcap || !fdrops))) { perror(o_out); return 2; }
	setvbuf(fev, NULL, _IOLBF, 0); setvbuf(fsec, NULL, _IOLBF, 0); setvbuf(fslip, NULL, _IOLBF, 0);
	if (fdrops) setvbuf(fdrops, NULL, _IOLBF, 0);
	if (fpcap) {
		uint32_t gh[6] = {0xa1b2c3d4u, 0x00040002u, 0, 0, REC_MAX, 220};
		fwrite(gh, sizeof gh, 1, fpcap);
	}
	E.s_inflight_min = INT64_MAX;
	signal(SIGINT, on_sig); signal(SIGTERM, on_sig);
	fprintf(fev, "{\"ev\":\"start\",\"t\":%.6f,\"src\":\"%s\",\"bus\":%d,\"dev\":%d,\"ep\":\"0x%02x\",\"ep_out\":\"0x%02x\",\"channels\":%d,"
		"\"ssize\":%d,\"ch_first\":%d,\"ch_n\":%d,\"ramp_bits\":%u}\n", wall(), o_pcap ? o_pcap : "live", o_bus, o_dev, o_ep, o_ep_out,
		o_chans, o_ssize, o_chf, o_chn, o_rbits);
	int got = o_pcap ? run_pcap() : run_live();
	if (got && !rc) rc = got;
	if (evid_full && !rc) rc = 4;                 // the grader cannot read the capture again
	if (E.silent_run)                             // still silent when the capture ended: the run has no end
		fprintf(fev, "{\"ev\":\"silent_tail\",\"t\":%.6f,\"frames\":%" PRIu64 "}\n", E.silent_t, E.silent_run);
	finish();
	fprintf(fev, "{\"ev\":\"end\",\"t\":%.6f,\"rc\":%d,\"slips\":%" PRIu64 ",\"silent_frames\":%" PRIu64 ",\"usbmon_dropped\":%" PRIu64
		",\"evidence_bytes\":%" PRIu64 "}\n", wall(), rc, E.slips, E.silent_frames, tot.dropped, evid_bytes);
	int bad = fclose(fev) | fclose(fsec) | fclose(fslip) | (fpcap ? fclose(fpcap) : 0) | (fdrops ? fclose(fdrops) : 0);
	return rc ? rc : bad ? 2 : 0;
}
