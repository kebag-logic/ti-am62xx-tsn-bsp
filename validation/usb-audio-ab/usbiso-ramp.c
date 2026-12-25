// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// usbiso-ramp: the host's view of the bridge's USB IN audio, packet by packet, read-only.
//
// What it answers: when the host's ALSA capture of the bridge shows a ramp slip, did the frames already miss
// from the USB packets the bridge sent (then the loss is on the bus or inside the bridge), and how did the host
// schedule look at that microframe (did it poll, did a packet come back empty, did the host report an error)?
//
// Input:  --live BUS   the usbmon binary ring of one bus (/dev/usbmonBUS, mmap API, needs root), or
//         --pcap FILE  a capture in LINKTYPE_USB_LINUX_MMAPPED (220) form: tshark/dumpcap -i usbmonN,
//                      or this tool's own evidence.pcap (the offline mode the desk tests use);
//                      --pcap-drops FILE gives its usbmon drops, a line "T N" for each record's second T.
// Device: --dev N (the device number on that bus) and --ep 0x82 (the audio IN endpoint).
// Ramp:   a counting ramp on --ch-first/--ch-n of --channels x --ssize byte frames (default 8,8 of 32 x 4):
//         frame n, ramp channel c carries (n mod 2^(32 - B)) * 2^B + c, little endian, B = --ramp-bits.
//         B = 5 (default) is a test ramp of step 32; B = 3 is milan-mediad -S on 8 channels (step 8).
//
// Output in --out DIR (all bounded):
//   events.jsonl   start; every ramp discontinuity in the USB payload (expected and received ramp counters,
//                  the packet and its URB's packet lengths, and the host's evidence at that position: "host",
//                  "empty" below); every packet of the IN endpoint that is in error ("pkterr"), empty with
//                  status 0 ("zlp", the device's empty answer), or not 5-7 whole frames ("oddpkt"); every URB
//                  error; every start frame that does not follow the previous URB's; every completion that
//                  leaves the host with no URB queued ("ringlow"); completion gaps > --cgap-ms; usbmon drops;
//                  off-ramp frames; a silent run inside the ramp at its first frame ("silent_start") and at its
//                  end ("silent", start and end times), or at the end of the capture ("silent_tail"); end
//   sec.jsonl      per second: the IN endpoint's URBs, packets, frames, 5/6/7-frame, empty, odd and error
//                  packets, URB errors, discontinuities, off-ramp, silent and checked ramp frames, max
//                  completion gap, URBs in flight, event lines suppressed, usbmon drops; the device's iso error
//                  packets on its other endpoints; per device on the bus: iso / bulk / interrupt bytes in and
//                  out, iso packets in error (each URB's error_count), URB errors
//   A record "t": T covers the second [T - 1, T); it is written once the first later usbmon event arrives.
//   A discontinuity's "host" is a bit set of what the host reported between it and the last frame that
//   continued the ramp: 1 a packet error ("host_pkts" counts them), 2 a URB in error, 4 a start frame that did
//   not follow, 8 the first completion after the host's ring ran dry. Its "empty" counts the status-0 empty
//   packets there. A frame that continues the ramp retires all of it.
//   A record's "usbmon_dropped" is the events usbmon lost since the previous record (the kernel clears its
//   count on each read), "usbmon_stats" how that count is known: "read", "failed" (the read failed: unknown),
//   "file" (--pcap-drops) or "none" (a pcap without it: unknown). Its "ev_lines" counts the lines events.jsonl
//   held before it was written.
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
#define PKT_ALIGN 64

// ---- options ----
static int o_bus = -1, o_dev = -1, o_ep = 0x82, o_chans = 32, o_ssize = 4, o_chf = 8, o_chn = 8;
static double o_secs = 0, o_cgap_ms = 2.0;
static const char *o_pcap, *o_out = ".";
static unsigned o_ring_mb = 128, o_window = 48, o_evid_mb = 256;
static volatile sig_atomic_t stop_now;
static void on_sig(int s) { (void)s; stop_now = 1; }

static FILE *fev, *fsec, *fpcap;
static uint64_t ev_lines;                         // lines written to events.jsonl
#define EVL(...) (ev_lines++, fprintf(fev, __VA_ARGS__))
static const char *o_drops;                       // --pcap-drops: the capture's usbmon drops by second
static int64_t *drop_t; static uint32_t *drop_n; static size_t drop_len;
static int mon_fd = -1;                           // live mode: the usbmon file (drop statistics)
static uint64_t evid_bytes;
static double now_t(const struct mon_hdr *h) { return (double)h->ts_sec + h->ts_usec / 1e6; }

// ---- per-device bus accounting (one second) ----
struct devsec { uint64_t iso_in, iso_out, bulk_in, bulk_out, int_in, int_out; uint32_t iso_errpk, urb_err; };
static struct devsec dsec[128];

// ---- the IN endpoint's state ----
static unsigned o_rbits = 5;                       // --ramp-bits: low bits that carry the channel
#define RAMP_WRAP (1u << (32 - o_rbits))
static struct {
	int started;                 // a first good ramp frame was seen
	uint32_t expect;             // the next ramp counter
	uint64_t checked, disc, offramp, silent_run, silent_frames;
	double silent_t;
	// the host's evidence since the last frame that continued the ramp: packet errors, status-0 empty
	// packets, and the bits of a discontinuity's "host" field (2 URB error, 4 start-frame gap, 8 dry ring)
	unsigned h_err, h_empty, h_flags;
	int dry_next;                // the host's ring ran dry: the next completion is the first after it
	double last_c;               // last completion time
	int have_sf; int32_t last_sf; uint32_t last_ndesc;
	int sf_step;                 // the start-frame step seen most (learned from the first URBs)
	int sf_learn[4]; int sf_learn_n;
	uint32_t prev_lens[64]; uint32_t prev_n;
	uint64_t urbs, c_urbs;
	// this second
	uint64_t s_pk, s_fr, s_p5, s_p6, s_p7, s_zlp, s_odd, s_errpk, s_urberr, s_disc, s_chk, s_urbs, s_off, s_sil, s_other_err;
	uint64_t s_lines, s_supp;    // event lines written / suppressed this second (EV_LINES_PER_S)
	double s_maxgap;
	int64_t inflight, s_inflight_max, s_inflight_min;
	double dry_since;            // the completion that left the host with no URB queued (0 = none)
	uint64_t dropped_total;
} E;

// at most EV_LINES_PER_S event lines a second (a stopped stream can make every packet an anomaly); the rest
// are counted in sec.jsonl "suppressed": the per-second counts stay exact, only their times are lost
#define EV_LINES_PER_S 200
static int ev_must(void) { E.s_lines++; return 1; }   // slips and schedule anomalies are never suppressed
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

static void flush_second(double t)
{
	struct mon_stats st = {0, 0};
	const char *how = "none";
	if (mon_fd >= 0)
		how = ioctl(mon_fd, MON_IOCG_STATS, &st) == 0 ? "read" : "failed";
	else if (o_drops)
		how = drops_at((int64_t)t, &st.dropped) ? "file" : "none";
	if (st.dropped) {                             // lost since the previous read: the kernel clears it on each
		EVL("{\"ev\":\"usbmon_drop\",\"t\":%.6f,\"dropped\":%u}\n", t, st.dropped);
		E.dropped_total += st.dropped;
	}
	fprintf(fsec, "{\"t\":%.0f,\"in\":{\"urbs\":%" PRIu64 ",\"pkts\":%" PRIu64 ",\"frames\":%" PRIu64
		",\"p5\":%" PRIu64 ",\"p6\":%" PRIu64 ",\"p7\":%" PRIu64 ",\"zlp\":%" PRIu64 ",\"odd\":%" PRIu64
		",\"errpk\":%" PRIu64 ",\"urberr\":%" PRIu64 ",\"disc\":%" PRIu64 ",\"offramp\":%" PRIu64 ",\"silent\":%" PRIu64
		",\"checked\":%" PRIu64 ",\"maxgap_ms\":%.3f,\"inflight_max\":%" PRId64 ",\"inflight_min\":%" PRId64
		",\"suppressed\":%" PRIu64 "},\"other_errpk\":%" PRIu64 ",\"usbmon_dropped\":%u,\"usbmon_stats\":\"%s\","
		"\"ev_lines\":%" PRIu64 ",\"devs\":{",
		t, E.s_urbs, E.s_pk, E.s_fr, E.s_p5, E.s_p6, E.s_p7, E.s_zlp, E.s_odd, E.s_errpk, E.s_urberr, E.s_disc, E.s_off,
		E.s_sil, E.s_chk, E.s_maxgap * 1e3, E.s_inflight_max, E.s_inflight_min == INT64_MAX ? -1 : E.s_inflight_min, E.s_supp,
		E.s_other_err, st.dropped, how, ev_lines);
	int first = 1;
	for (int d = 0; d < 128; d++) {
		struct devsec *x = &dsec[d];
		if (!(x->iso_in | x->iso_out | x->bulk_in | x->bulk_out | x->int_in | x->int_out | x->iso_errpk | x->urb_err)) continue;
		fprintf(fsec, "%s\"%d\":[%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%u,%u]",
			first ? "" : ",", d, x->iso_in, x->iso_out, x->bulk_in, x->bulk_out, x->int_in, x->int_out, x->iso_errpk, x->urb_err);
		first = 0;
	}
	fputs("}}\n", fsec);
	memset(dsec, 0, sizeof dsec);
	E.s_urbs = E.s_pk = E.s_fr = E.s_p5 = E.s_p6 = E.s_p7 = E.s_zlp = E.s_odd = E.s_errpk = E.s_urberr = 0;
	E.s_disc = E.s_chk = E.s_off = E.s_sil = E.s_other_err = 0;
	E.s_maxgap = 0; E.s_inflight_max = E.inflight; E.s_inflight_min = INT64_MAX; E.s_lines = E.s_supp = 0;
}

static inline uint32_t le32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }

// one packet's frames through the ramp check
static void ramp_packet(const struct mon_hdr *h, const uint8_t *p, uint32_t len, unsigned pk, const uint32_t *lens, uint32_t nd)
{
	const unsigned fsz = (unsigned)(o_chans * o_ssize);
	const unsigned nfr = len / fsz;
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
			if (!E.started) continue;
			if (!E.silent_run) {
				E.silent_t = t;
				if (ev_must()) EVL("{\"ev\":\"silent_start\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"pkt\":%u,\"frame\":%u}\n",
					t, h->id, pk, f);
				evid_mark();
			}
			E.silent_run++; E.s_sil++;        // the counter is not advanced: the frames after it show the hole as a slip
			continue;
		}
		if (E.silent_run) {
			if (ev_must()) EVL("{\"ev\":\"silent\",\"t\":%.6f,\"t_end\":%.6f,\"frames\":%" PRIu64 ",\"urb\":%" PRIu64
				",\"pkt\":%u}\n", E.silent_t, t, E.silent_run, h->id, pk);
			E.silent_frames += E.silent_run; E.silent_run = 0; evid_mark();
		}
		if (!ok) {
			E.offramp++; E.s_off++;
			if (ev_ok())
				EVL("{\"ev\":\"offramp\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"v0\":%u}\n",
					t, h->id, h->start_frame, pk, f, v0);
			evid_mark();
			if (E.started) E.expect = (E.expect + 1) % RAMP_WRAP;
			continue;
		}
		uint32_t k = v0 >> o_rbits;
		if (!E.started) {
			E.started = 1; E.expect = k;
			EVL("{\"ev\":\"ramp_start\",\"t\":%.6f,\"k\":%u,\"urb\":%" PRIu64 ",\"pkt\":%u,\"frame\":%u}\n", t, k, h->id, pk, f);
		}
		if (k != E.expect) {
			int32_t step = (int32_t)(((k - E.expect + RAMP_WRAP / 2) % RAMP_WRAP)) - (int32_t)(RAMP_WRAP / 2);
			E.disc++; E.s_disc++;
			if (ev_must()) {
			unsigned host = (E.h_err ? 1 : 0) | E.h_flags;
			EVL("{\"ev\":\"disc\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"frame\":%u,\"expect\":%u,\"got\":%u,"
				"\"step\":%d,\"host\":%u,\"host_pkts\":%u,\"empty\":%u,\"lens\":", t, h->id, h->start_frame, pk, f, E.expect, k,
				step, host, E.h_err, E.h_empty);
			jstr_lens(fev, lens, nd); fputs(",\"prev_lens\":", fev); jstr_lens(fev, E.prev_lens, E.prev_n); fputs("}\n", fev);
			}
			evid_mark();
		}
		E.h_err = E.h_empty = E.h_flags = 0;          // the ramp continues from this frame: what came before is retired
		E.expect = (k + 1) % RAMP_WRAP;
		E.checked++; E.s_chk++;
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
	EVL("{\"ev\":\"busctx\",\"t\":%.6f,\"since\":%.6f,\"events\":[", t, since);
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

static void in_complete(const struct mon_hdr *h, const uint8_t *data, uint32_t dlen, const struct mon_isodesc *d, uint32_t nd)
{
	double t = now_t(h);
	int anomaly = 0;
	E.urbs++; E.s_urbs++; E.c_urbs++;
	if (E.inflight > 0) E.inflight--;           // a capture that starts mid-stream sees completions first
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
		if (g * 1e3 > o_cgap_ms) { if (ev_must()) EVL("{\"ev\":\"cgap\",\"t\":%.6f,\"gap_ms\":%.3f,\"urb\":%" PRIu64 "}\n", t, g * 1e3, h->id); anomaly = 1;
			if (g > 0.005) busctx_dump(t, E.last_c - 0.010); }
	}
	E.last_c = t;
	if (E.dry_next) { E.h_flags |= 8; E.dry_next = 0; }
	if (h->status != 0) {
		E.s_urberr++; E.h_flags |= 2;
		if (ev_must()) EVL("{\"ev\":\"urberr\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"status\":%d,\"error_count\":%d,\"ndesc\":%u}\n",
			t, h->id, h->status, h->s.iso.error_count, nd);
		anomaly = 1;
	}
	// the host's schedule: each URB starts where the previous one ended
	if (E.have_sf && h->status == 0) {
		int step = h->start_frame - E.last_sf;
		if (E.sf_learn_n < 4) E.sf_learn[E.sf_learn_n++] = step;
		if (E.sf_learn_n == 4 && !E.sf_step) {
			if (E.sf_learn[1] == E.sf_learn[2] && E.sf_learn[2] == E.sf_learn[3]) {
				E.sf_step = E.sf_learn[3];
				EVL("{\"ev\":\"sf_step\",\"t\":%.6f,\"step\":%d,\"ndesc\":%u}\n", t, E.sf_step, nd);
			} else E.sf_learn_n = 0;
		}
		// start_frame wraps (xHCI: 14-bit microframes or 11-bit frames): compare modulo 2^11 and 2^14
		if (E.sf_step && ((step - E.sf_step) & 0x7ff) && ((step - E.sf_step) & 0x3fff)) {
			if (ev_must()) EVL("{\"ev\":\"sfgap\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"prev_sf\":%d,\"step\":%d,\"expected\":%d}\n",
				t, h->id, h->start_frame, E.last_sf, step, E.sf_step);
			E.h_flags |= 4;
			anomaly = 1;
		}
	}
	if (h->status == 0) { E.have_sf = 1; E.last_sf = h->start_frame; }
	const unsigned fsz = (unsigned)(o_chans * o_ssize);
	uint32_t lens[64]; uint32_t n = nd < 64 ? nd : 64;
	for (uint32_t i = 0; i < n; i++) lens[i] = d[i].length;
	for (uint32_t i = 0; i < nd; i++) {
		E.s_pk++;
		uint32_t L = d[i].length, fr = L / fsz;
		if (h->status != 0)                       // a URB in error: its packets are counted, not classified
			;
		else if (d[i].status != 0) {              // the host's report: the packet was not received
			E.s_errpk++; E.h_err++;
			if (ev_ok()) EVL("{\"ev\":\"pkterr\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"status\":%d,\"len\":%u}\n",
				t, h->id, h->start_frame, i, d[i].status, L);
			anomaly = 1;
		} else if (L % fsz || fr < 5 || fr > 7) { // received: empty (the device had nothing to send) or odd
			if (L) E.s_odd++; else { E.s_zlp++; E.h_empty++; }
			if (ev_ok()) {
				EVL("{\"ev\":\"%s\",\"t\":%.6f,\"urb\":%" PRIu64 ",\"sf\":%d,\"pkt\":%u,\"len\":%u,\"lens\":",
					L ? "oddpkt" : "zlp", t, h->id, h->start_frame, i, L);
				jstr_lens(fev, lens, n); fputs("}\n", fev);
			}
			anomaly = 1;
		}
		if (fr == 5) E.s_p5++; else if (fr == 6) E.s_p6++; else if (fr == 7) E.s_p7++;
		E.s_fr += fr;
		if (h->status == 0 && d[i].status == 0 && L && (uint64_t)d[i].offset + L <= dlen)
			ramp_packet(h, data + d[i].offset, L - L % fsz, i, lens, n);
	}
	memcpy(E.prev_lens, lens, n * sizeof *lens); E.prev_n = n;
	if (anomaly) evid_mark();
}

static void event(const uint8_t *b, uint32_t avail)
{
	const struct mon_hdr *h = (const void *)b;
	if (h->type == '@') return;
	static double sec_t;
	double t = now_t(h);
	if (!sec_t) sec_t = (double)(int64_t)t + 1;
	while (t >= sec_t) { flush_second(sec_t); sec_t += 1; }
	if (o_bus >= 0 && h->busnum != o_bus) return;
	uint32_t lendesc = h->ndesc * (uint32_t)sizeof(struct mon_isodesc);
	uint32_t cap = h->len_cap;
	if (64u + cap > avail) cap = avail - 64;
	struct devsec *x = &dsec[h->devnum & 127];
	int in = h->epnum & 0x80;
	if (h->type == 'C') {
		if (h->status) x->urb_err++;
		uint64_t n = h->len_urb;
		switch (h->xfer_type) {
		case 0:
			if (in) x->iso_in += n; else x->iso_out += n;
			x->iso_errpk += (uint32_t)(h->s.iso.error_count > 0 ? h->s.iso.error_count : 0);
			if (h->devnum == o_dev && h->epnum != o_ep && h->s.iso.error_count > 0) E.s_other_err += (uint64_t)h->s.iso.error_count;
			break;
		case 1: if (in) x->int_in += n; else x->int_out += n; break;
		case 3: if (in) x->bulk_in += n; else x->bulk_out += n; break;
		}
	}
	if (!(h->devnum == o_dev && h->xfer_type == 0))     // the bridge's own audio/feedback iso are the measured stream
		busctx_note(h, t);
	if (h->devnum != o_dev) return;
	evid_keep(b, 64 + cap);
	if (h->xfer_type != 0 || h->epnum != o_ep) return;
	if (h->type == 'S') {
		E.inflight++; if (E.inflight > E.s_inflight_max) E.s_inflight_max = E.inflight;
		if (E.dry_since > 0) {                   // the ring was dry from that completion until this submission
			if (ev_must()) EVL("{\"ev\":\"ringlow\",\"t\":%.6f,\"dry_ms\":%.3f,\"urb\":%" PRIu64 "}\n",
					     E.dry_since, (now_t(h) - E.dry_since) * 1e3, h->id);
			E.dry_since = 0; E.dry_next = 1; evid_mark();
		}
		return;
	}
	if (h->type != 'C') return;
	if (lendesc > cap) lendesc = cap - cap % 16;
	uint32_t nd = lendesc / 16;
	const struct mon_isodesc *d = (const void *)(b + 64);
	in_complete(h, b + 64 + lendesc, cap - lendesc, d, nd);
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
	EVL("{\"ev\":\"ring\",\"bytes\":%ld}\n", rs);
	uint32_t vec[4096]; uint32_t nflush = 0;
	struct timespec t0; clock_gettime(CLOCK_MONOTONIC, &t0);
	while (!stop_now) {
		struct timespec tn; clock_gettime(CLOCK_MONOTONIC, &tn);
		if (o_secs > 0 && (tn.tv_sec - t0.tv_sec) + (tn.tv_nsec - t0.tv_nsec) / 1e9 >= o_secs) break;
		struct mon_mfetch mf = {vec, 4096, nflush};
		if (ioctl(mon_fd, MON_IOCX_MFETCH, &mf) < 0) {
			nflush = 0;                               // the flush was done before the wait
			if (errno == EAGAIN || errno == EINTR) {
				struct pollfd p = {mon_fd, POLLIN, 0}; poll(&p, 1, 200); continue;
			}
			perror("MON_IOCX_MFETCH"); return 2;
		}
		for (uint32_t i = 0; i < mf.nfetch; i++) {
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
	while (!stop_now && fread(r, 4, 4, f) == 4) {
		if (r[2] > cap) { buf = realloc(buf, r[2]); cap = r[2]; }
		if (fread(buf, 1, r[2], f) != r[2] || r[2] < 64) break;
		event(buf, r[2]);
	}
	free(buf); fclose(f);
	return 0;
}

int main(int argc, char **argv)
{
	static const struct option lo[] = {
		{"live", 1, 0, 'l'}, {"pcap", 1, 0, 'p'}, {"dev", 1, 0, 'd'}, {"ep", 1, 0, 'e'}, {"channels", 1, 0, 'c'},
		{"ssize", 1, 0, 's'}, {"ch-first", 1, 0, 'f'}, {"ch-n", 1, 0, 'n'}, {"seconds", 1, 0, 't'}, {"out", 1, 0, 'o'},
		{"ring-mb", 1, 0, 'r'}, {"window", 1, 0, 'w'}, {"evidence-mb", 1, 0, 'E'}, {"cgap-ms", 1, 0, 'g'}, {"ramp-bits", 1, 0, 'b'},
		{"pcap-drops", 1, 0, 'D'}, {0, 0, 0, 0}};
	int c;
	while ((c = getopt_long(argc, argv, "", lo, NULL)) != -1) {
		switch (c) {
		case 'l': o_bus = atoi(optarg); break;
		case 'p': o_pcap = optarg; break;
		case 'd': o_dev = atoi(optarg); break;
		case 'e': o_ep = (int)strtol(optarg, NULL, 0); break;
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
		default: return 2;
		}
	}
	if (o_dev < 0 || (o_bus < 0) == !o_pcap || (o_drops && !o_pcap) || o_ssize != 4 || o_chf + o_chn > o_chans || o_chn < 1 ||
	    o_rbits < 1 || o_rbits > 8 || o_chn > (1 << o_rbits)) {
		fprintf(stderr, "usage: usbiso-ramp (--live BUS | --pcap FILE [--pcap-drops FILE]) --dev N [--ep 0x82] [--channels 32 --ssize 4 "
			"--ch-first 8 --ch-n 8] [--seconds S] [--out DIR] [--ring-mb 128] [--window 48] [--evidence-mb 256] [--cgap-ms 2] [--ramp-bits 5]\n"
			"(--ssize 4 only: the S32_LE gadget)\n");
		return 2;
	}
	if (o_drops && drops_load(o_drops) < 0) return 2;
	char p[4096];
	mkdir(o_out, 0755);
	snprintf(p, sizeof p, "%s/events.jsonl", o_out); fev = fopen(p, "w");
	snprintf(p, sizeof p, "%s/sec.jsonl", o_out); fsec = fopen(p, "w");
	snprintf(p, sizeof p, "%s/evidence.pcap", o_out); fpcap = fopen(p, "wb");
	if (!fev || !fsec || !fpcap) { perror(o_out); return 2; }
	setvbuf(fev, NULL, _IOLBF, 0); setvbuf(fsec, NULL, _IOLBF, 0);
	uint32_t gh[6] = {0xa1b2c3d4u, 0x00040002u, 0, 0, 262144, 220};
	fwrite(gh, sizeof gh, 1, fpcap);
	if (o_window) { ring_n = o_window; ring = calloc(ring_n, sizeof *ring); }
	E.s_inflight_min = INT64_MAX;
	signal(SIGINT, on_sig); signal(SIGTERM, on_sig);
	struct timespec w; clock_gettime(CLOCK_REALTIME, &w);
	EVL("{\"ev\":\"start\",\"t\":%.6f,\"src\":\"%s\",\"bus\":%d,\"dev\":%d,\"ep\":\"0x%02x\",\"channels\":%d,\"ssize\":%d,"
		"\"ch_first\":%d,\"ch_n\":%d}\n", w.tv_sec + w.tv_nsec / 1e9, o_pcap ? o_pcap : "live", o_bus, o_dev, o_ep, o_chans,
		o_ssize, o_chf, o_chn);
	int rc = o_pcap ? run_pcap() : run_live();
	if (E.silent_run)                             // still silent when the capture ended: the run has no end
		EVL("{\"ev\":\"silent_tail\",\"t\":%.6f,\"frames\":%" PRIu64 "}\n", E.silent_t, E.silent_run);
	clock_gettime(CLOCK_REALTIME, &w);
	EVL("{\"ev\":\"end\",\"t\":%.6f,\"rc\":%d,\"in_urbs\":%" PRIu64 ",\"ramp_checked\":%" PRIu64 ",\"disc\":%" PRIu64
		",\"offramp\":%" PRIu64 ",\"silent_frames\":%" PRIu64 ",\"usbmon_dropped\":%" PRIu64 ",\"evidence_bytes\":%" PRIu64 "}\n",
		w.tv_sec + w.tv_nsec / 1e9, rc, E.c_urbs, E.checked, E.disc, E.offramp, E.silent_frames, E.dropped_total, evid_bytes);
	fclose(fev); fclose(fsec); fclose(fpcap);
	return rc;
}
