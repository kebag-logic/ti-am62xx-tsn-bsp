// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// usbiso-ramp: the host's view of the bridge's USB audio, packet by packet, read-only.
//
// What it answers: did every frame of the bridge's IN stream reach the host, in ramp order, and did the host's
// playback reach the bridge's OUT endpoint? When a frame is missing, what did the host report in the gap?
//
// Input:  --live BUS   the usbmon binary ring of one bus (/dev/usbmonBUS, mmap API, needs root), or
//         --pcap FILE  a capture in LINKTYPE_USB_LINUX_MMAPPED (220) form: tshark/dumpcap -i usbmonN,
//                      or this tool's own evidence.pcap (the offline mode the desk tests use);
//                      --pcap-drops FILE gives its usbmon drops, a line "T N" for each record's second T.
// Device: --dev N (the device number on that bus), --ep 0x82 (the audio IN endpoint), --ep-out 0x01 (OUT).
// Ramp:   a counting ramp on --ch-first/--ch-n of --channels x --ssize byte frames (default 8,8 of 32 x 4):
//         frame n, ramp channel c carries (n mod 2^(32 - B)) * 2^B + c, little endian, B = --ramp-bits.
//         B = 5 (default) is a test ramp of step 32; B = 3 is milan-mediad -S on 8 channels (step 8).
//
// Output in --out DIR. The evidence (EVIDENCE.md has every key):
//   sec.jsonl      a header with t0, the whole second the accounting starts at (events before it are not
//                  counted); then one record per second [t - 1, t): each endpoint's URBs and packets, every
//                  packet and every IN frame in exactly one bucket; then a footer with the sums, once the
//                  capture ends. Live, a TERM at host time x ends it with the second that ends at floor(x).
//                  --t0 T starts the accounting at T instead (a capture cut out of a longer one, read again).
//   slips.jsonl    every ramp slip, never rate-limited: its step and the host's evidence in the gap since the
//                  last frame that continued the ramp.
// Diagnostics, bounded, read by no verdict:
//   events.jsonl   start; each slip with its packet lengths; error, empty and odd packets; URB errors; start
//                  frames that do not follow; completions that leave the host with no URB queued ("ringlow");
//                  completion gaps > --cgap-ms; usbmon drops; off-ramp frames; silent runs; each second's
//                  completion gap, URBs in flight and bytes per device on the bus; end.
//   evidence.pcap  the device's URBs (all its endpoints) from --window events before to --window after each
//                  anomaly, as LINKTYPE 220 pcap (wireshark / tshark / this tool read it), <= --evidence-mb
//
// Build: cc -O2 -Wall -Wextra -o usbiso-ramp usbiso-ramp.c
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <poll.h>
#include <signal.h>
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
	uint8_t type;            // 'S' submit, 'C' complete, 'E' error, '@' ring filler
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

// ---- options ----
static int o_bus = -1, o_dev = -1, o_ep = 0x82, o_ep_out = 0x01, o_chans = 32, o_ssize = 4, o_chf = 8, o_chn = 8;
static double o_secs = 0, o_cgap_ms = 2.0;
static int64_t o_t0 = -1;                          // --t0: the accounting starts at this second
static const char *o_pcap, *o_out = ".";
static unsigned o_ring_mb = 128, o_window = 48, o_evid_mb = 256;
static volatile sig_atomic_t stop_sig;
static void on_sig(int s) { (void)s; stop_sig = 1; }

static FILE *fev, *fsec, *fslip, *fpcap;
static const char *o_drops;                       // --pcap-drops: the capture's usbmon drops by second
static int64_t *drop_t; static uint32_t *drop_n; static size_t drop_len;
static int mon_fd = -1;                           // live mode: the usbmon file (drop statistics)
static uint64_t evid_bytes;
static double now_t(const struct mon_hdr *h) { return (double)h->ts_sec + h->ts_usec / 1e6; }
static int64_t ifloor(double x) { int64_t i = (int64_t)x; return i - (x < (double)i); }
static double wall(void) { struct timespec w; clock_gettime(CLOCK_REALTIME, &w); return w.tv_sec + w.tv_nsec / 1e9; }

// ---- the evidence: per endpoint direction, every packet and every IN frame in one bucket ----
struct dir { uint64_t urbs, urb_err, urb_lost, pkts, pkt_ok, pkt_empty, pkt_err, pkt_odd, pkt_unread, frames; };
struct ramp { uint64_t checked, silent, offramp, unread, slips; };
static struct dir s_in, s_out, t_in, t_out;       // this second, and the totals
static struct ramp s_rp, t_rp;
static uint64_t s_other, t_other, t_dropped;      // the device's other iso endpoints' errors; usbmon's drops
static int64_t t0 = -1, sec_t;                    // accounting from t0; the record being filled ends at sec_t
static int64_t stop_end;                          // live: the last second to write, once a stop was asked for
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
	uint64_t silent_run, slips, silent_frames;
	double silent_t;
	int dry_next;                // the host's ring ran dry: the next completion is the first after it
	double last_c;               // last completion time
	int have_sf; int32_t last_sf;
	int sf_step;                 // the start-frame step seen most (learned from the first URBs)
	int sf_learn[4]; int sf_learn_n;
	uint32_t prev_lens[64]; uint32_t prev_n;
	uint64_t c_urbs;
	uint64_t s_lines, s_supp;    // diagnostic event lines written / suppressed this second (EV_LINES_PER_S)
	double s_maxgap;
	int64_t inflight, s_inflight_max, s_inflight_min;
	double dry_since;            // the completion that left the host with no URB queued (0 = none)
} E;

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

// ---- evidence ring: the device's last o_window events, written around anomalies ----
struct slot { uint8_t *buf; uint32_t len, cap; uint64_t seq; };
static struct slot *ring; static unsigned ring_n, ring_head; static uint64_t ev_seq, written_upto; static unsigned post_left;
static void pcap_rec(const uint8_t *b, uint32_t len)
{
	if (!fpcap || evid_bytes + len + 16 > (uint64_t)o_evid_mb << 20) return;
	const struct mon_hdr *h = (const void *)b;
	uint32_t r[4] = {(uint32_t)h->ts_sec, (uint32_t)h->ts_usec, len, len};
	fwrite(r, sizeof r, 1, fpcap); fwrite(b, len, 1, fpcap); evid_bytes += len + 16;
}
static void evid_keep(const uint8_t *b, uint32_t len)
{
	if (!ring_n) return;
	struct slot *s = &ring[ring_head];
	if (s->cap < len) { s->buf = realloc(s->buf, len); s->cap = len; }
	memcpy(s->buf, b, len); s->len = len; s->seq = ++ev_seq;
	ring_head = (ring_head + 1) % ring_n;
	if (post_left) { pcap_rec(b, len); written_upto = ev_seq; post_left--; }
}
static void evid_mark(void)                       // an anomaly: flush what the ring holds, keep writing a while
{
	for (unsigned i = 0; i < ring_n; i++) {
		struct slot *s = &ring[(ring_head + i) % ring_n];
		if (s->len && s->seq > written_upto) { pcap_rec(s->buf, s->len); written_upto = s->seq; }
	}
	post_left = o_window;
}

// ---- submissions and completions paired, per endpoint: a URB the capture lost shows ----
#define PEND_N 256
struct pairing { uint64_t id[PEND_N]; uint32_t npk[PEND_N]; unsigned head, n; int holds; };
static struct pairing pr_in, pr_out;
static void lost(struct dir *d, uint32_t npk, int count)
{
	if (!count) return;
	d->urb_lost++; d->pkts += npk; d->pkt_unread += npk;
}
static void pair_submit(struct pairing *p, struct dir *d, uint64_t id, uint32_t npk, int count)
{
	if (p->n == PEND_N) {                     // the oldest never completed
		lost(d, p->npk[p->head], count);
		p->head = (p->head + 1) % PEND_N; p->n--;
	}
	unsigned i = (p->head + p->n++) % PEND_N;
	p->id[i] = id; p->npk[i] = npk;
}
// the URBs submitted before this one and still not completed are lost (completions come in order); a completion
// with no submission is a lost submission once pairing holds (the URBs queued before the capture are done).
// Returns the lost completions: their data is missing.
static unsigned pair_complete(struct pairing *p, struct dir *d, uint64_t id, int count)
{
	unsigned k;
	for (k = 0; k < p->n && p->id[(p->head + k) % PEND_N] != id; k++)
		;
	if (k == p->n) {
		if (p->holds && count) d->urb_lost++;
		return 0;
	}
	for (unsigned j = 0; j < k; j++) lost(d, p->npk[(p->head + j) % PEND_N], count);
	p->head = (p->head + k + 1) % PEND_N; p->n -= k + 1; p->holds = 1;
	return k;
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
static int drops_load(const char *path)
{
	FILE *f = fopen(path, "r");
	if (!f) { perror(path); return -1; }
	long long t; unsigned n; size_t cap = 0;
	while (fscanf(f, "%lld %u", &t, &n) == 2) {
		if (drop_len && t <= drop_t[drop_len - 1]) { fprintf(stderr, "%s: seconds not ascending at %lld\n", path, t); fclose(f); return -1; }
		if (drop_len == cap) {
			cap = cap ? 2 * cap : 1024;
			drop_t = realloc(drop_t, cap * sizeof *drop_t); drop_n = realloc(drop_n, cap * sizeof *drop_n);
		}
		drop_t[drop_len] = t; drop_n[drop_len++] = n;
	}
	int bad = !feof(f);
	fclose(f);
	if (bad) { fprintf(stderr, "%s: not \"T N\" lines\n", path); return -1; }
	return 0;
}

static void put_dir(FILE *f, const struct dir *d)
{
	fprintf(f, "\"urbs\":%" PRIu64 ",\"urb_err\":%" PRIu64 ",\"urb_lost\":%" PRIu64 ",\"pkts\":%" PRIu64 ",\"pkt_ok\":%" PRIu64
		",\"pkt_empty\":%" PRIu64 ",\"pkt_err\":%" PRIu64 ",\"pkt_odd\":%" PRIu64 ",\"pkt_unread\":%" PRIu64 ",\"frames\":%" PRIu64,
		d->urbs, d->urb_err, d->urb_lost, d->pkts, d->pkt_ok, d->pkt_empty, d->pkt_err, d->pkt_odd, d->pkt_unread, d->frames);
}
static void put_counts(FILE *f, const struct dir *in, const struct ramp *r, const struct dir *out, uint64_t other, uint64_t dropped)
{
	fputs("\"in\":{", f); put_dir(f, in);
	fprintf(f, ",\"checked\":%" PRIu64 ",\"silent\":%" PRIu64 ",\"offramp\":%" PRIu64 ",\"unread\":%" PRIu64 ",\"slips\":%" PRIu64 "},",
		r->checked, r->silent, r->offramp, r->unread, r->slips);
	fputs("\"out\":{", f); put_dir(f, out);
	fprintf(f, "},\"other_ep_err\":%" PRIu64 ",\"usbmon_dropped\":%" PRIu64, other, dropped);
}
static void add_dir(struct dir *a, const struct dir *b)
{
	uint64_t *x = (uint64_t *)a; const uint64_t *y = (const uint64_t *)b;
	for (size_t i = 0; i < sizeof *a / sizeof *x; i++) x[i] += y[i];
}

static void flush_second(int64_t t)
{
	struct mon_stats st = {0, 0};
	const char *how = "none";
	if (mon_fd >= 0)
		how = ioctl(mon_fd, MON_IOCG_STATS, &st) == 0 ? "read" : "failed";
	else if (o_drops)
		how = drops_at(t, &st.dropped) ? "file" : "none";
	if (st.dropped)                               // lost since the previous read: the kernel clears it on each
		fprintf(fev, "{\"ev\":\"usbmon_drop\",\"t\":%" PRId64 ",\"dropped\":%u}\n", t, st.dropped);
	fprintf(fsec, "{\"rec\":\"sec\",\"t\":%" PRId64 ",", t);
	put_counts(fsec, &s_in, &s_rp, &s_out, s_other, st.dropped);
	fprintf(fsec, ",\"usbmon_stats\":\"%s\"}\n", how);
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
	add_dir(&t_in, &s_in); add_dir(&t_out, &s_out);
	t_rp.checked += s_rp.checked; t_rp.silent += s_rp.silent; t_rp.offramp += s_rp.offramp;
	t_rp.unread += s_rp.unread; t_rp.slips += s_rp.slips;
	t_other += s_other; t_dropped += st.dropped;
	memset(&s_in, 0, sizeof s_in); memset(&s_out, 0, sizeof s_out); memset(&s_rp, 0, sizeof s_rp); s_other = 0;
	memset(dsec, 0, sizeof dsec);
	E.s_maxgap = 0; E.s_inflight_max = E.inflight; E.s_inflight_min = INT64_MAX; E.s_lines = E.s_supp = 0;
}

static inline uint32_t le32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }

static void gap_retire(void) { E.g_silent = E.g_empty = E.g_host = E.g_flags = 0; }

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
			s_rp.silent++; E.g_silent++;
			if (E.started && !E.silent_run) {
				E.silent_t = t;
				fprintf(fev, "{\"ev\":\"silent_start\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"pkt\":%u,\"frame\":%u}\n", t, h->id, pk, f);
				evid_mark();
			}
			if (E.started) E.silent_run++;        // the counter is not advanced: the frames after it show the hole
			continue;
		}
		if (E.silent_run) {
			fprintf(fev, "{\"ev\":\"silent\",\"t\":%.6f,\"t_end\":%.6f,\"frames\":%" PRIu64 ",\"urb\":%" PRIu64 ",\"pkt\":%u}\n",
				E.silent_t, t, E.silent_run, h->id, pk);
			E.silent_frames += E.silent_run; E.silent_run = 0; evid_mark();
		}
		if (!ok) {
			s_rp.offramp++;
			if (ev_ok())
				fprintf(fev, "{\"ev\":\"offramp\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"v0\":%u}\n",
					t, h->id, h->start_frame, pk, f, v0);
			evid_mark();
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
			s_rp.slips++; E.slips++;
			fprintf(fslip, "{\"t\":%.6f,\"step\":%d,\"silent_in_gap\":%u,\"empty_in_gap\":%u,\"host_pkts\":%u,\"host_flags\":%u}\n",
				t, step, E.g_silent, E.g_empty, E.g_host, E.g_flags);
			fprintf(fev, "{\"ev\":\"slip\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"expect\":%u,\"got\":%u,"
				"\"step\":%d,\"lens\":", t, h->id, h->start_frame, pk, f, E.expect, k, step);
			jstr_lens(fev, lens, nd); fputs(",\"prev_lens\":", fev); jstr_lens(fev, E.prev_lens, E.prev_n); fputs("}\n", fev);
			evid_mark();
		}
		gap_retire();                                 // the ramp continues from this frame
		E.expect = (k + 1) % RAMP_WRAP;
		s_rp.checked++;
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

// a completion's packets into the buckets of D; on the IN endpoint the payload goes through the ramp check
static void packets(const struct mon_hdr *h, const uint8_t *data, uint32_t dlen, const struct mon_isodesc *d, uint32_t nd,
		    struct dir *D, int in)
{
	const unsigned fsz = (unsigned)(o_chans * o_ssize);
	double t = now_t(h);
	int anomaly = 0;
	uint32_t npk = h->s.iso.numdesc > 0 && (uint32_t)h->s.iso.numdesc > nd ? (uint32_t)h->s.iso.numdesc : nd;
	uint32_t lens[64]; uint32_t n = nd < 64 ? nd : 64;
	for (uint32_t i = 0; i < n; i++) lens[i] = d[i].length;
	D->pkts += npk;
	D->pkt_unread += npk - nd;                        // descriptors the capture does not hold
	if (npk > nd) { if (in) E.resync = 1; anomaly = 1; }
	for (uint32_t i = 0; i < nd; i++) {
		uint32_t L = d[i].length, fr = L / fsz;
		if (h->status != 0 || d[i].status != 0) {     // the host's report: not received (or its URB failed)
			D->pkt_err++;
			if (in) E.g_host++;
			if (ev_ok()) fprintf(fev, "{\"ev\":\"pkterr\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,"
				"\"status\":%d,\"urb_status\":%d,\"len\":%u}\n", t, h->epnum, h->id, h->start_frame, i, d[i].status, h->status, L);
			anomaly = 1;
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
			anomaly = 1;
			continue;
		}
		D->frames += fr;
		if (in && (uint64_t)d[i].offset + L > dlen) { // received, but its payload is not in the capture
			D->pkt_unread++; s_rp.unread += fr; E.resync = 1; anomaly = 1;
			continue;
		}
		if (L % fsz || fr < 5 || fr > 7) {
			D->pkt_odd++;
			if (ev_ok()) {
				fprintf(fev, "{\"ev\":\"oddpkt\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"len\":%u,\"lens\":",
					t, h->epnum, h->id, h->start_frame, i, L);
				jstr_lens(fev, lens, n); fputs("}\n", fev);
			}
			anomaly = 1;
		} else
			D->pkt_ok++;
		if (in) ramp_packet(h, data + d[i].offset, fr, i, lens, n);
	}
	if (in) { memcpy(E.prev_lens, lens, n * sizeof *lens); E.prev_n = n; }
	if (anomaly) evid_mark();
}

static void in_complete(const struct mon_hdr *h, const uint8_t *data, uint32_t dlen, const struct mon_isodesc *d, uint32_t nd)
{
	double t = now_t(h);
	int anomaly = 0;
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
			anomaly = 1;
			if (g > 0.005) busctx_dump(t, E.last_c - 0.010);
		}
	}
	E.last_c = t;
	if (E.dry_next) { E.g_flags |= 8; E.dry_next = 0; }
	if (h->status != 0) {
		s_in.urb_err++; E.g_flags |= 2;
		fprintf(fev, "{\"ev\":\"urberr\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"status\":%d,\"error_count\":%d,\"ndesc\":%u}\n",
			t, h->epnum, h->id, h->status, h->s.iso.error_count, nd);
		anomaly = 1;
	}
	// the host's schedule: each URB starts where the previous one ended
	if (E.have_sf && h->status == 0) {
		int step = h->start_frame - E.last_sf;
		if (E.sf_learn_n < 4) E.sf_learn[E.sf_learn_n++] = step;
		if (E.sf_learn_n == 4 && !E.sf_step) {
			if (E.sf_learn[1] == E.sf_learn[2] && E.sf_learn[2] == E.sf_learn[3] && E.sf_learn[3] > 0) {
				E.sf_step = E.sf_learn[3];
				fprintf(fev, "{\"ev\":\"sf_step\",\"t\":%.6f,\"step\":%d,\"ndesc\":%u}\n", t, E.sf_step, nd);
			} else E.sf_learn_n = 0;
		}
		// start_frame wraps (xHCI: 14-bit microframes or 11-bit frames): the skip modulo 2^11
		unsigned skip = (unsigned)(step - E.sf_step) & 0x7ff;
		if (E.sf_step && skip) {
			fprintf(fev, "{\"ev\":\"sfgap\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"prev_sf\":%d,\"step\":%d,\"expected\":%d}\n",
				t, h->id, h->start_frame, E.last_sf, step, E.sf_step);
			E.g_flags |= 4; E.g_host += skip * nd / (unsigned)E.sf_step;   // the packets those (micro)frames held
			anomaly = 1;
		}
	}
	if (h->status == 0) { E.have_sf = 1; E.last_sf = h->start_frame; }
	packets(h, data, dlen, d, nd, &s_in, 1);
	if (anomaly) evid_mark();
}

static void write_footer(void)
{
	int64_t end = sec_t ? sec_t - 1 : 0;
	fprintf(fsec, "{\"rec\":\"footer\",\"end\":%" PRId64 ",\"seconds\":%" PRId64 ",", end, t0 < 0 ? 0 : end - t0);
	put_counts(fsec, &t_in, &t_rp, &t_out, t_other, t_dropped);
	fprintf(fsec, ",\"rc\":%d}\n", rc);
}

static void event(const uint8_t *b, uint32_t avail)
{
	const struct mon_hdr *h = (const void *)b;
	if (h->type == '@' || done) return;
	double t = now_t(h);
	if (o_bus >= 0 && h->busnum != o_bus) return;
	if (t0 < 0) {                                 // the first event: the accounting starts at the next whole second
		t0 = o_t0 >= 0 ? o_t0 : ifloor(t) + 1; sec_t = t0 + 1;
		fprintf(fsec, "{\"rec\":\"header\",\"schema\":1,\"t0\":%" PRId64 "}\n", t0);
	}
	int count = t >= (double)t0;
	if (count && stop_end && t >= (double)stop_end) {   // the stop: every second up to stop_end, then the footer
		while (sec_t <= stop_end) flush_second(sec_t++);
		done = 1;
		return;
	}
	if (count) while (t >= (double)sec_t) flush_second(sec_t++);
	uint32_t lendesc = h->ndesc * (uint32_t)sizeof(struct mon_isodesc);
	uint32_t cap = h->len_cap;
	if (64u + cap > avail) cap = avail - 64;
	int in = h->epnum & 0x80;
	if (count) {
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
		if (!(h->devnum == o_dev && h->xfer_type == 0))     // the bridge's own iso endpoints are the measured stream
			busctx_note(h, t);
	}
	if (h->devnum != o_dev) return;
	evid_keep(b, 64 + cap);
	if (h->xfer_type != 0) return;
	int ep_in = h->epnum == o_ep, ep_out = h->epnum == o_ep_out;
	if (!ep_in && !ep_out) {                      // the device's other iso endpoints (feedback): their errors only
		if (count && h->type == 'C')
			s_other += (uint64_t)(h->s.iso.error_count > 0 ? h->s.iso.error_count : 0) + (h->status != 0);
		return;
	}
	struct pairing *pr = ep_in ? &pr_in : &pr_out;
	struct dir *D = ep_in ? &s_in : &s_out;
	uint32_t npk = h->s.iso.numdesc > 0 ? (uint32_t)h->s.iso.numdesc : h->ndesc;
	if (h->type == 'S') {
		pair_submit(pr, D, h->id, npk, count);
		if (!ep_in) return;
		E.inflight++;                            // the host's queue is the capture's state: counted from its start
		if (!count) return;
		if (E.inflight > E.s_inflight_max) E.s_inflight_max = E.inflight;
		if (E.dry_since > 0) {                   // the ring was dry from that completion until this submission
			fprintf(fev, "{\"ev\":\"ringlow\",\"t\":%.6f,\"dry_ms\":%.3f,\"urb\":%" PRIu64 "}\n",
				E.dry_since, (t - E.dry_since) * 1e3, h->id);
			E.dry_since = 0; E.dry_next = 1; evid_mark();
		}
		return;
	}
	if (h->type != 'C') return;
	unsigned nlost = pair_complete(pr, D, h->id, count);
	if (ep_in && E.inflight > 0) E.inflight--;    // a capture that starts mid-stream sees completions first
	if (!count) return;
	if (nlost && ep_in) E.resync = 1;
	D->urbs++;
	if (lendesc > cap) lendesc = cap - cap % 16;
	uint32_t nd = lendesc / 16;
	const struct mon_isodesc *d = (const void *)(b + 64);
	if (ep_in)
		in_complete(h, b + 64 + lendesc, cap - lendesc, d, nd);
	else {
		if (h->status != 0) {
			s_out.urb_err++;
			fprintf(fev, "{\"ev\":\"urberr\",\"t\":%.6f,\"ep\":\"0x%02x\",\"urb\":%" PRIu64 ",\"status\":%d,\"error_count\":%d,\"ndesc\":%u}\n",
				t, h->epnum, h->id, h->status, h->s.iso.error_count, nd);
			evid_mark();
		}
		packets(h, NULL, 0, d, nd, &s_out, 0);
	}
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
	double start = wall();
	while (!done) {
		double now = wall();
		if (!stop_end && (stop_sig || (o_secs > 0 && now - start >= o_secs)))
			stop_end = ifloor(now);
		if (stop_end && now > (double)stop_end + 3) return 1;   // no event came after the last second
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
	uint8_t *buf = NULL; uint32_t cap = 0, r[4];
	int err = 0;
	while (!stop_sig && !done && fread(r, 4, 4, f) == 4) {
		if (r[2] > cap) { buf = realloc(buf, r[2]); cap = r[2]; }
		if (r[2] < 64 || fread(buf, 1, r[2], f) != r[2]) { err = 1; break; }
		event(buf, r[2]);
	}
	if (!feof(f) && !done) err = 1;                  // a cut record or a read error: the capture is not all read
	free(buf); fclose(f);
	return err || stop_sig;
}

int main(int argc, char **argv)
{
	static const struct option lo[] = {
		{"live", 1, 0, 'l'}, {"pcap", 1, 0, 'p'}, {"dev", 1, 0, 'd'}, {"ep", 1, 0, 'e'}, {"ep-out", 1, 0, 'O'},
		{"channels", 1, 0, 'c'}, {"ssize", 1, 0, 's'}, {"ch-first", 1, 0, 'f'}, {"ch-n", 1, 0, 'n'}, {"seconds", 1, 0, 't'},
		{"out", 1, 0, 'o'}, {"ring-mb", 1, 0, 'r'}, {"window", 1, 0, 'w'}, {"evidence-mb", 1, 0, 'E'}, {"cgap-ms", 1, 0, 'g'},
		{"ramp-bits", 1, 0, 'b'}, {"pcap-drops", 1, 0, 'D'}, {"t0", 1, 0, 'T'}, {0, 0, 0, 0}};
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
		case 'w': o_window = (unsigned)atoi(optarg); break;
		case 'E': o_evid_mb = (unsigned)atoi(optarg); break;
		case 'g': o_cgap_ms = atof(optarg); break;
		case 'b': o_rbits = (unsigned)atoi(optarg); break;
		case 'D': o_drops = optarg; break;
		case 'T': o_t0 = strtoll(optarg, NULL, 10); break;
		default: return 2;
		}
	}
	if (o_dev < 0 || (o_bus < 0) == !o_pcap || (o_drops && !o_pcap) || o_ssize != 4 || o_chf + o_chn > o_chans || o_chn < 1 ||
	    o_rbits < 1 || o_rbits > 8 || o_chn > (1 << o_rbits) || !(o_ep & 0x80) || (o_ep_out & 0x80)) {
		fprintf(stderr, "usage: usbiso-ramp (--live BUS | --pcap FILE [--pcap-drops FILE]) --dev N [--ep 0x82] [--ep-out 0x01] "
			"[--channels 32 --ssize 4 --ch-first 8 --ch-n 8] [--seconds S] [--out DIR] [--ring-mb 128] [--window 48] "
			"[--evidence-mb 256] [--cgap-ms 2] [--ramp-bits 5] [--t0 T]\n(--ssize 4 only: the S32_LE gadget)\n");
		return 2;
	}
	if (o_drops && drops_load(o_drops) < 0) return 2;
	char p[4096];
	mkdir(o_out, 0755);
	snprintf(p, sizeof p, "%s/events.jsonl", o_out); fev = fopen(p, "w");
	snprintf(p, sizeof p, "%s/sec.jsonl", o_out); fsec = fopen(p, "w");
	snprintf(p, sizeof p, "%s/slips.jsonl", o_out); fslip = fopen(p, "w");
	snprintf(p, sizeof p, "%s/evidence.pcap", o_out); fpcap = fopen(p, "wb");
	if (!fev || !fsec || !fslip || !fpcap) { perror(o_out); return 2; }
	setvbuf(fev, NULL, _IOLBF, 0); setvbuf(fsec, NULL, _IOLBF, 0); setvbuf(fslip, NULL, _IOLBF, 0);
	uint32_t gh[6] = {0xa1b2c3d4u, 0x00040002u, 0, 0, 262144, 220};
	fwrite(gh, sizeof gh, 1, fpcap);
	if (o_window) { ring_n = o_window; ring = calloc(ring_n, sizeof *ring); }
	E.s_inflight_min = INT64_MAX;
	signal(SIGINT, on_sig); signal(SIGTERM, on_sig);
	fprintf(fev, "{\"ev\":\"start\",\"t\":%.6f,\"src\":\"%s\",\"bus\":%d,\"dev\":%d,\"ep\":\"0x%02x\",\"ep_out\":\"0x%02x\",\"channels\":%d,"
		"\"ssize\":%d,\"ch_first\":%d,\"ch_n\":%d,\"ramp_bits\":%u}\n", wall(), o_pcap ? o_pcap : "live", o_bus, o_dev, o_ep, o_ep_out,
		o_chans, o_ssize, o_chf, o_chn, o_rbits);
	rc = o_pcap ? run_pcap() : run_live();
	if (E.silent_run)                             // still silent when the capture ended: the run has no end
		fprintf(fev, "{\"ev\":\"silent_tail\",\"t\":%.6f,\"frames\":%" PRIu64 "}\n", E.silent_t, E.silent_run);
	if (t0 < 0) fprintf(fsec, "{\"rec\":\"header\",\"schema\":1,\"t0\":0}\n");   // no event at all
	write_footer();
	fprintf(fev, "{\"ev\":\"end\",\"t\":%.6f,\"rc\":%d,\"slips\":%" PRIu64 ",\"silent_frames\":%" PRIu64 ",\"usbmon_dropped\":%" PRIu64
		",\"evidence_bytes\":%" PRIu64 "}\n", wall(), rc, E.slips, E.silent_frames, t_dropped, evid_bytes);
	int bad = fclose(fev) | fclose(fsec) | fclose(fslip) | fclose(fpcap);
	return rc ? rc : bad ? 2 : 0;
}
