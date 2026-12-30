// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// milan_mediad.c - the media plane of the PocketBeagle 2 USB-to-Milan bridge:
// the AAF outputs and the CRF output (USB to Milan) and the media clock servo
// (talker.h, issues #10, #11), the AAF inputs (listener.h, #12) and their
// playout to the host (playout.h), and the CRF input's receive path
// (crf_rx.h).
//
// The gadget's channels are split into runs, one per stream: -t for the
// outputs, -l for the inputs (8,8,8,8: 32 channels as 4 streams each way).
// Output k is STREAM_OUTPUT k and the CRF output the one after them; input k
// is STREAM_INPUT k and the CRF input the one after them.
//
// It takes its streams from the datapath block milan-ctrld publishes, its
// time from gPTP (gptp_time.h), its frames from the UAC2 gadget's capture PCM,
// and reports in the media block (media.h, printed by milan-dp). Each thread
// is SCHED_FIFO on its own core of the ones the "ethcap" label isolates: the
// talker (-a), the inputs and the CRF input (-b), the playout (-A). This
// thread recalibrates gPTP time once a second, and at once after a step of the
// PHC flexptpd counts (gptp_time.h); once a second it follows the link's rate
// for the talker's pace (talker.h); and it publishes the reports.

#define _GNU_SOURCE
#include "diagnostics.h"
#include "thread_best_effort.h"
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <linux/close_range.h>
#include <linux/ethtool.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

#include "asrc.h"
#include "audio_ring.h"
#include "audio_src.h"
#include "cbs_qdisc.h"
#include "jack_in.h"
#include "jack_retry.h"
#include "datapath.h"
#include "gptp_time.h"
#include "rtc_poll.h"
#include "crf_rx.h"
#include "cushion.h"
#include "media.h"
#include "media_clock.h"
#include "media_mode.h"
#include "media_tm_roll.h"
#include "listener.h"
#include "loop.h"
#include "loopback.h"
#include "playout.h"
#include "talker.h"

static struct {
	const char *ifname;
	const char *vlan_ifname;
	const char *pcm;
	const char *ctl;
	const char *dp_name;
	const char *gptp_shm;           // -g: flexptpd's status block, for its count of the PHC's steps
	const char *media_name;
	const char *sim;                // simulated host's ppm, NULL for the gadget
	const char *sim_wav;            // the simulated host's recording of the listener's stream
	const char *playback;
	const char *jack;               // -j: the headset jack's PCM (asrc.h, jack_in.h), NULL for none
	int jack_port;                  // -p: its STREAM_PORT_INPUT, -1 for the last one milan-ctrld publishes
	int64_t jack_queue_ns;          // -q: frames its playout keeps queued in the codec
	bool talker, listener, crf, crf_out;
	const char *talker_runs;        // -t: channels per AAF output
	const char *listener_runs;      // -l: channels per AAF input
	int64_t in_flight_ns;
	int64_t queue_ns;
	int64_t guard_ns;
	int64_t interrupt_ns;
	unsigned channels;
	bool run_always;                // -U: the talker's slots run on while no output streams (talker.h)
	uint32_t pto_ns;
	int64_t early_ns;               // -e: the listeners' window, 0 for the defaults below
	uint32_t fixed_delay_ns;        // -F: added to every PDU's presentation time with its PTO
	unsigned level_target;
	unsigned level_max;
	int rt_priority;
	int cpu;
	int rx_cpu;
	int playout_cpu;
	bool self_loop;
	bool sim_loop;                  // -K: the simulated host plays back what it records
	unsigned sim_loop_ms;           // -k: its record-to-playback delay (audio_src.h audio_sim_loop)
	int64_t pace_ns;                // -G: the talker's pace, instead of the link's (talker.h); -1 for the link's
	unsigned link_mbps;             // -B: the link rate the pace is from, 0 for the interface's
	int64_t lead_ns;                // -w: each slot's PDUs go this long before its time
	int xsk_tx, xsk_rx;             // -x: AF_XDP queues, -1 for the packet sockets
	int rtc_cpu;                    // -Y: the polling core (rtc_poll.h), -1 for none
	bool rtc_class_a;               // -Y CPU,a: the class A queue pair only
	bool loops;                     // -Z: the talker and the listener as run-to-completion loops (loop.h)
	bool undo;                      // -z: put back what a killed -Z run left, and exit
	bool use_syslog;
} opt = {
	.ifname = "eth0",
	.vlan_ifname = NULL,
	.pcm = "hw:CARD=UAC2Gadget,DEV=0",
	.playback = "hw:CARD=UAC2Gadget,DEV=0",
	.ctl = "hw:CARD=UAC2Gadget",
	.talker = true,
	.listener = true,
	.crf = true,
	.crf_out = true,
	.in_flight_ns = 500000,
	.queue_ns = 500000,
	.jack_port = -1,
	.jack_queue_ns = 4000000,
	.interrupt_ns = 10000000,
	.dp_name = MILAN_DP_NAME,
	.media_name = MILAN_MEDIA_NAME,
	.channels = 8,
	.pto_ns = 2000000,
	.fixed_delay_ns = 125000,
	.level_target = 48,
	.level_max = 192,
	.pace_ns = -1,
	.lead_ns = 125000,
	.rt_priority = 70,
	.cpu = -1,
	.rx_cpu = -2,
	.playout_cpu = -2,
	.xsk_tx = -1,
	.xsk_rx = -1,
	.rtc_cpu = -1,
};

// -X's source MAC, locally administered
#define SELF_LOOP_MAC 0x02005E0A8650ull
#define SELF_LOOP_MAC_TEXT "02:00:5e:0a:86:50"

static volatile sig_atomic_t stop_requested;

// What main does once everything has stopped: nothing more, or the same command line again
static enum { STAY_STOPPED, START_WITHOUT_LOOPS, START_AGAIN } then;
static volatile sig_atomic_t dump_requested;

static void say(int level, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	if (opt.use_syslog) {
		vsyslog(level, fmt, ap);
	} else {
		vfprintf(stderr, fmt, ap);
		fputc('\n', stderr);
	}
	va_end(ap);
}

// The interface's link rate in b/s, as ethtool reads it (ETHTOOL_GLINKSETTINGS),
// 0 when it reports none: no link yet, or no such interface
static uint64_t link_bps(const char *ifname)
{
	int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return 0;
	}
	// as ethtool asks: a request with no link mode words is answered with how
	// many the kernel has, negated, and one with that many in full
	struct {
		struct ethtool_link_settings s;
		uint32_t modes[3 * SCHAR_MAX];
	} req;
	memset(&req, 0, sizeof req);
	req.s.cmd = ETHTOOL_GLINKSETTINGS;
	struct ifreq ifr;
	memset(&ifr, 0, sizeof ifr);
	snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", ifname);
	ifr.ifr_data = (char *)&req;
	int rc = ioctl(fd, SIOCETHTOOL, &ifr);
	if (rc == 0 && req.s.link_mode_masks_nwords < 0) {
		req.s.cmd = ETHTOOL_GLINKSETTINGS;
		req.s.link_mode_masks_nwords = (int8_t)-req.s.link_mode_masks_nwords;
		rc = ioctl(fd, SIOCETHTOOL, &ifr);
	}
	close(fd);
	if (rc != 0 || req.s.speed == 0u || req.s.speed == (uint32_t)SPEED_UNKNOWN) {
		return 0;
	}
	return (uint64_t)req.s.speed * 1000000u;
}

// Driver polling must never hold up counter publication. Only this helper
// calls ethtool; the publisher reads its last completed result atomically.
static pthread_t link_thread;
static atomic_bool link_stop;
static _Atomic uint64_t link_rate;

static void *link_main(void *arg)
{
	(void)arg;
	thread_make_best_effort("milan-link");
	for (unsigned tick = 0; !atomic_load(&link_stop); ++tick) {
		if (tick % 10 == 0)
			atomic_store_explicit(&link_rate, link_bps(opt.ifname), memory_order_relaxed);
		usleep(100000);
	}
	return NULL;
}

// SCHED_OTHER from creation, whatever class the caller has: a default thread
// inherits its creator's (milan-mediad started under chrt, say), and link_main
// could demote itself only once it runs.
static int link_start(void)
{
	pthread_attr_t attr;
	pthread_attr_init(&attr);
	pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
	pthread_attr_setschedpolicy(&attr, SCHED_OTHER);
	struct sched_param sp = {.sched_priority = 0};
	pthread_attr_setschedparam(&attr, &sp);
	int rc = pthread_create(&link_thread, &attr, link_main, NULL);
	pthread_attr_destroy(&attr);
	return rc;
}

static uint64_t pace_bps;               // the link rate the talker's pace is from, 0 before the first

// The talker's pace from the AVB interface's link rate (talker.h), when that
// rate is new: true, with the pace. A link that reports none keeps the last
// rate, or is taken at 1 Gb/s before any, as milan-ctrld and avb-shaper.sh
// take it: a pace no longer than a slower link's.
static bool pace_from_link(int64_t *pace)
{
	uint64_t bps = opt.link_mbps != 0u ? opt.link_mbps * 1000000ull : atomic_load_explicit(&link_rate, memory_order_relaxed);
	bool reported = bps != 0u;
	if (!reported) {
		bps = pace_bps != 0u ? pace_bps : 1000000000u;
	}
	if (bps == pace_bps) {
		return false;
	}
	pace_bps = bps;
	*pace = talker_pace_ns(bps);
	say(LOG_INFO, "talker: paced at %lld ns, a %u-octet frame's time at %s's %llu Mb/s%s (IEEE 802.1Q-2018 "
	    "34.6.1, Annex L)", (long long)*pace, (unsigned)MAX_FRAME_OCTETS, opt.ifname,
	    (unsigned long long)(bps / 1000000u), opt.link_mbps != 0u ? " (-B)" : reported ? "" : ", none reported");
	return true;
}

static sigset_t stop_signals;           // SIGTERM and SIGINT

static void on_signal(int sig)
{
	if (sig == SIGUSR1) {
		dump_requested = 1;
	} else {
		stop_requested = 1;
	}
}

static void usage(FILE *to)
{
	fprintf(to,
		"usage: milan-mediad [options]\n"
		"  -i IFACE    AVB interface, for its PTP clock (eth0)\n"
		"  -I IFACE    where the PDUs go, tagged with the stream's VLAN (the -i interface)\n"
		"  -D PCM      the gadget's capture PCM (hw:CARD=UAC2Gadget,DEV=0)\n"
		"  -E PCM      the gadget's playback PCM (hw:CARD=UAC2Gadget,DEV=0)\n"
		"  -C CTL      its control device, for the two pitches (hw:CARD=UAC2Gadget)\n"
		"  -r ROLES    any of talker, listener (AAF), crf (the CRF input) and crfout\n"
		"              (talker,listener,crf,crfout)\n"
		"  -t LIST     channels of each AAF output, in order (-c: one output)\n"
		"  -l LIST     channels of each AAF input, in order (-c: one input)\n"
		"  -R NS       the USB IN requests already filled, for the playout (500000: 4 x 125 us)\n"
		"  -Q NS       frames the playout keeps queued beyond them (500000)\n"
		"  -J NS       no input writes a frame the playout takes within this (default one frame,\n"
		"              20833: a frame that lands before its presentation time is played)\n"
		"  -T NS       no PDU for this long is STREAM_INTERRUPTED (10000000)\n"
		"  -S PPM      instead of the gadget, a simulated USB host PPM off gPTP (tests)\n"
		"  -W FILE     with -S, the WAV the simulated host records the listener's stream into\n"
		"  -j PCM      a headset jack's PCM (none), through software rate converters that follow\n"
		"              the media clock: with -r listener, the clusters of the -p port past its\n"
		"              run of USB channels play into its 2 playback channels; with -r talker, its\n"
		"              capture channel 0 is the cluster past the last port's run. The streams do not\n"
		"              wait for the codec: each direction is attached once its PCM opens, tried\n"
		"              each second for 30 s, then up to 10 s apart, never given up; a capture\n"
		"              that loses its device is opened again the same way.\n"
		"              sim:PPM[+US][@MS][!FAULTS][:WAV] simulates a codec PPM off gPTP\n"
		"              (tests), its path US microseconds of fixed latency past its buffer,\n"
		"              appearing MS ms after the start, recording into WAV, capturing the\n"
		"              counting ramp shifted left by 4. FAULTS, one letter per capture\n"
		"              opened, in order: r its converter refuses it, g it loses its device\n"
		"              as it is handed over, G about 1 s after, . none\n"
		"  -p PORT     the jack's STREAM_PORT_INPUT (the last one)\n"
		"  -q NS       frames the jack keeps queued each way, in the codec and for the talker\n"
		"              (4000000)\n"
		"  -K          with -S, the simulated host plays back what it records (a looping peer)\n"
		"  -k MS       with -K, the simulated host's own record-to-playback delay, as a real host's\n"
		"              loopback has (0: none). The loop's only slack: -Q stays under the PTO\n"
		"  -G NS       a slot's PDUs leave no sooner than 125 us - NS after the last slot's, so a\n"
		"              late wake sends no burst (0: off; default the pace the link's rate gives:\n"
		"              a 1522-octet frame's time on it, IEEE 802.1Q-2018 34.6.1 and Annex L)\n"
		"  -B MBPS     the link rate the pace is from, 1 to 4000 Mb/s (the -i interface's)\n"
		"  -w NS       each slot's PDUs are sent this long before its time, so a wake up to\n"
		"              that late still sends them on time (125000: one class A interval)\n"
		"  -c N        the gadget's channels each way (8)\n"
		"  -U          the talker's slots run on while no output streams, as on the board: it reads\n"
		"              every change of the grandmaster, and the host's rate stays steered\n"
		"  -o NS       presentation time offset (2000000)\n"
		"  -e NS       listeners: the farthest ahead a PDU may be stamped and still play (0: the AAF\n"
		"              inputs 2126000, Milan v1.2 4.4.2.1; the CRF input max(4 x -o, 8000000))\n"
		"  -F NS       the fixed delay every PDU's presentation time adds to its PTO, 0 to 125000,\n"
		"              for its departure after the time it is sent for (125000; Milan v1.2 5.3.7.6)\n"
		"  -L FRAMES   buffer level the servo holds (48 = 1 ms)\n"
		"  -M FRAMES   buffer level past which frames are dropped (192)\n"
		"  -P PRIO     SCHED_FIFO priority of the talker thread (70; the others below it), 0 for none\n"
		"  -a CPU      CPU of the talker thread (any)\n"
		"  -b CPU      CPU of the inputs' receive threads (-a)\n"
		"  -A CPU      CPU of the playout thread (-a)\n"
		"  -x TX,RX    AF_XDP: the talker on TX queue TX (the class A channel, 1), the AAF inputs on\n"
		"              RX queue RX (the AVTP flow, 2) behind an XDP program; each falls back to\n"
		"              its packet socket when the kernel refuses it\n"
		"  -Y CPU[,a]  run-to-completion polling (a prototype, off by default): one loop on CPU polls\n"
		"              every NAPI of the -i interface, RX flows and TX channels, its interrupts held\n"
		"              off; ,a: the -x class A pair only. Put no other real-time thread on CPU\n"
		"  -Z          the talker on -a and the listener on -b as loops that never sleep while they\n"
		"              stream, each polling its own -x socket's queue, the CRF input inline in the\n"
		"              listener, the USB capture through a ring the playout thread on -A fills (off\n"
		"              by default; needs -x and three different CPUs, excludes -Y). Any start-up check\n"
		"              failing starts it again without -Z\n"
		"  -z          only put back what a -Z run that was killed left changed, and exit\n"
		"  -X          self-loop test through the MAC loopback: every input takes the board's own\n"
		"              output of its index, and the talker sends from " SELF_LOOP_MAC_TEXT "\n"
		"              (the switch's ALE drops a looped frame carrying the board's own MAC)\n"
		"  -d NAME     datapath block (" MILAN_DP_NAME ")\n"
		"  -m NAME     media block (" MILAN_MEDIA_NAME ")\n"
		"  -g NAME     flexptpd's status block, whose count of the PHC's steps sets tu from the\n"
		"              slot a step comes in (flexptpd.<-i's interface>; none: no such block)\n"
		"  -s          log to syslog\n"
		"SIGUSR1 logs the talker's state (and -K's loop); SIGTERM or SIGINT stops.\n");
}

// -r: a comma-separated list of roles
static int roles(const char *arg)
{
	opt.talker = opt.listener = opt.crf = opt.crf_out = false;
	char buf[128];
	snprintf(buf, sizeof buf, "%s", arg);
	for (char *save = NULL, *r = strtok_r(buf, ",", &save); r != NULL; r = strtok_r(NULL, ",", &save)) {
		if (strcmp(r, "talker") == 0) {
			opt.talker = true;
		} else if (strcmp(r, "listener") == 0) {
			opt.listener = true;
		} else if (strcmp(r, "crf") == 0) {
			opt.crf = true;
		} else if (strcmp(r, "crfout") == 0) {
			opt.crf_out = true;
		} else {
			return -1;
		}
	}
	return 0;
}

// -t, -l: the channels of each stream, "8,8,8,8"; without one, one stream of
// all the gadget's channels. The count, or -1 when they do not fit.
static int runs(const char *arg, unsigned out[MILAN_MEDIA_MAX_AAF])
{
	if (arg == NULL) {
		out[0] = opt.channels;
		return 1;
	}
	char buf[128];
	snprintf(buf, sizeof buf, "%s", arg);
	int n = 0;
	unsigned sum = 0;
	for (char *save = NULL, *r = strtok_r(buf, ",", &save); r != NULL; r = strtok_r(NULL, ",", &save)) {
		if (n == (int)MILAN_MEDIA_MAX_AAF) {
			return -1;
		}
		out[n] = (unsigned)strtoul(r, NULL, 0);
		if (out[n] == 0) {
			return -1;
		}
		sum += out[n++];
	}
	return n > 0 && sum <= opt.channels ? n : -1;
}

// -P: a SCHED_FIFO priority in plain decimal digits, 0 to 99, or -1. A sign, a
// space, a suffix or a leading zero is refused, as avb-irq.sh refuses it in
// AVB_MEDIAD_PRIO: what it compares with the NAPI thread's priority is then
// what the talker runs at (tests/fifo-prio.txt, the spellings of both).
static int fifo_prio(const char *s)
{
	if (s[0] < '0' || s[0] > '9') {
		return -1;
	}
	if (s[1] == '\0') {
		return s[0] - '0';
	}
	if (s[0] == '0' || s[1] < '0' || s[1] > '9' || s[2] != '\0') {
		return -1;
	}
	return (s[0] - '0') * 10 + (s[1] - '0');
}

static int parse(int argc, char **argv)
{
	int c;
	while ((c = getopt(argc, argv, "i:I:D:E:C:r:t:l:R:Q:J:T:S:W:j:p:q:Kk:G:B:w:c:Uo:e:F:L:M:P:a:b:A:x:XY:Zzd:m:g:sh")) != -1) {
		switch (c) {
		case 'i': opt.ifname = optarg; break;
		case 'I': opt.vlan_ifname = optarg; break;
		case 'D': opt.pcm = optarg; break;
		case 'E': opt.playback = optarg; break;
		case 'C': opt.ctl = optarg; break;
		case 'r':
			if (roles(optarg) != 0) {
				usage(stderr);
				return -1;
			}
			break;
		case 't': opt.talker_runs = optarg; break;
		case 'l': opt.listener_runs = optarg; break;
		case 'R': opt.in_flight_ns = strtoll(optarg, NULL, 0); break;
		case 'Q': opt.queue_ns = strtoll(optarg, NULL, 0); break;
		case 'J': opt.guard_ns = strtoll(optarg, NULL, 0); break;
		case 'T': opt.interrupt_ns = strtoll(optarg, NULL, 0); break;
		case 'S': opt.sim = optarg; break;
		case 'W': opt.sim_wav = optarg; break;
		case 'j': opt.jack = optarg; break;
		case 'p': opt.jack_port = atoi(optarg); break;
		case 'q': opt.jack_queue_ns = strtoll(optarg, NULL, 0); break;
		case 'K': opt.sim_loop = true; break;
		case 'k': opt.sim_loop_ms = (unsigned)strtoul(optarg, NULL, 0); break;
		case 'G': opt.pace_ns = strtoll(optarg, NULL, 0); break;
		case 'B':
			opt.link_mbps = (unsigned)strtoul(optarg, NULL, 0);
			if (opt.link_mbps == 0u || opt.link_mbps > 4000u) {
				fprintf(stderr, "milan-mediad: -B %s: a link rate from 1 to 4000 Mb/s\n", optarg);
				return -1;
			}
			break;
		case 'w': opt.lead_ns = strtoll(optarg, NULL, 0); break;
		case 'c': opt.channels = (unsigned)strtoul(optarg, NULL, 0); break;
		case 'U': opt.run_always = true; break;
		case 'o': opt.pto_ns = (uint32_t)strtoul(optarg, NULL, 0); break;
		case 'e': opt.early_ns = strtoll(optarg, NULL, 0); break;
		case 'F': opt.fixed_delay_ns = (uint32_t)strtoul(optarg, NULL, 0); break;
		case 'L': opt.level_target = (unsigned)strtoul(optarg, NULL, 0); break;
		case 'M': opt.level_max = (unsigned)strtoul(optarg, NULL, 0); break;
		case 'P':
			opt.rt_priority = fifo_prio(optarg);
			if (opt.rt_priority < 0) {
				fprintf(stderr, "milan-mediad: -P '%s': a SCHED_FIFO priority from 1 to 99, or 0 for none, in plain digits\n", optarg);
				return -1;
			}
			break;
		case 'a': opt.cpu = atoi(optarg); break;
		case 'b': opt.rx_cpu = atoi(optarg); break;
		case 'A': opt.playout_cpu = atoi(optarg); break;
		case 'X': opt.self_loop = true; break;
		case 'Y': {
			char tail[8] = "";
			int got = sscanf(optarg, "%d,%7s", &opt.rtc_cpu, tail);
			if (got < 1 || opt.rtc_cpu < 0 || (got == 2 && strcmp(tail, "a") != 0)) {
				fprintf(stderr, "milan-mediad: -Y '%s': a CPU, or CPU,a\n", optarg);
				return -1;
			}
			opt.rtc_class_a = got == 2;
			break;
		}
		case 'x':
			if (sscanf(optarg, "%d,%d", &opt.xsk_tx, &opt.xsk_rx) != 2) {
				usage(stderr);
				return -1;
			}
			break;
		case 'Z': opt.loops = true; break;
		case 'z': opt.undo = true; break;
		case 'd': opt.dp_name = optarg; break;
		case 'm': opt.media_name = optarg; break;
		case 'g': opt.gptp_shm = optarg; break;
		case 's': opt.use_syslog = true; break;
		case 'h': usage(stdout); exit(0);
		default: usage(stderr); return -1;
		}
	}
	return optind == argc ? 0 : -1;
}

// The looping simulated host's counts (-K), every 10 s and at the end: its own
// silence and drops are not the network's, and no counter of the media block
// shows them.
static void loop_report(void)
{
	if (!media_diagnostics)
		return;
	struct audio_sim_loop_counts n;
	if (audio_sim_loop_counts(&n)) {
		say(LOG_INFO, "loop: delay %u frames | level %llu, at least %llu since the last report | "
		    "%llu frames of silence once begun (ran dry), %llu dropped (full)",
		    n.delay, (unsigned long long)n.level, (unsigned long long)n.level_min,
		    (unsigned long long)n.silence, (unsigned long long)n.dropped);
	}
}

// AVB_LOOP_STATS=1 with the loops, every 10 s: a playout's copy out of its ring (loop_prof.h prof_copy), if it has
// the counts
static void copy_report(const char *name, const struct playout *p)
{
	struct prof_copy *c = prof_copy_of(p);
	if (c == NULL)
		return;
	char line[PROF_SAY];
	prof_copy_say(c, name, line, sizeof line);
	say(LOG_INFO, "%s", line);
}

// Emitted by the housekeeping thread on SIGUSR1 and at shutdown. A sampler
// requests these alongside milan-dp and gadget completion stats.
static void diagnostic_report(void)
{
	uint64_t sample = (uint64_t)milan_mono_ns();
	for (unsigned p = 0; p < MILAN_MEDIA_DIAG_PATHS; ++p) {
		for (unsigned k = 0; k < MEDIA_DIAG_KINDS; ++k) {
			struct media_diag_value v = media_diag_read(p, k);
			say(LOG_INFO, "MEDIA_DIAG v=1 pid=%ld mono_ns=%llu path=%u event=%s count=%llu last_ns=%llu",
			    (long)getpid(), (unsigned long long)sample, p, media_diag_names[k],
			    (unsigned long long)v.count, (unsigned long long)v.last_ns);
		}
	}
}

static void report(const struct milan_media *m, const struct gptp_time *clk)
{
	if (!media_diagnostics)
		return;
	diagnostic_report();
	if (opt.crf) {
		const struct milan_media_crf *x = &m->crf;
		say(LOG_INFO,
		    "crf in %s%s stream %016llx | PDUs %llu seq %llu late %llu early %llu unsupported %llu tu %llu "
		    "mr toggles %llu | locked %llu unlocked %llu interrupted %llu grid breaks %llu | rate %+.3f ppm",
		    x->active ? "active" : "idle", x->locked ? ", locked" : "", (unsigned long long)x->stream_id,
		    (unsigned long long)x->pdus, (unsigned long long)x->seq_mismatch,
		    (unsigned long long)x->late_timestamp, (unsigned long long)x->early_timestamp,
		    (unsigned long long)x->unsupported_format, (unsigned long long)x->timestamp_uncertain,
		    (unsigned long long)x->media_restarts, (unsigned long long)x->media_locked,
		    (unsigned long long)x->media_unlocked, (unsigned long long)x->stream_interrupted,
		    (unsigned long long)x->grid_breaks, x->rate_ppb / 1000.0);
	}
	for (unsigned i = 0; i < m->n_listeners; ++i) {
		const struct milan_media_listener *l = &m->listener[i];
		char error[64] = "not measured";
		if (milan_listener_aligned(l)) {
			snprintf(error, sizeof error, "%d..%d avg %d ns", l->align_min_ns, l->align_max_ns, l->align_avg_ns);
		}
		say(LOG_INFO,
		    "listener %u %s%s stream %016llx | FRAMES_RX %llu SEQ_NUM_MISMATCH %llu LATE %llu EARLY %llu "
		    "UNSUPPORTED %llu MEDIA_LOCKED %llu MEDIA_UNLOCKED %llu jumps %llu STREAM_INTERRUPTED %llu tu %llu "
		    "mr toggles %llu | write_rejected %llu | presentation error %s, least margin %d ns",
		    i, l->active ? "active" : "idle", l->locked ? ", locked" : "", (unsigned long long)l->stream_id,
		    (unsigned long long)l->frames_rx, (unsigned long long)l->seq_mismatch,
		    (unsigned long long)l->late_timestamp, (unsigned long long)l->early_timestamp,
		    (unsigned long long)l->unsupported_format, (unsigned long long)l->media_locked,
		    (unsigned long long)l->media_unlocked, (unsigned long long)l->jumps,
		    (unsigned long long)l->stream_interrupted, (unsigned long long)l->timestamp_uncertain,
		    (unsigned long long)l->media_restarts, (unsigned long long)l->underruns,
		    error, l->margin_min_ns == INT32_MAX ? 0 : l->margin_min_ns);
	}
	if (opt.listener) {
		const struct milan_media_playout *p = &m->playout;
		say(LOG_INFO,
		    "playout %s%s | frames %llu placements %llu jumps %llu underruns %llu | pitch %u queue %d | "
		    "presentation error %d..%d avg %d ns",
		    p->active ? "active" : "idle", p->locked ? ", locked" : "", (unsigned long long)p->frames,
		    (unsigned long long)p->placements, (unsigned long long)p->jumps, (unsigned long long)p->underruns,
		    p->pitch, p->queue_frames, p->err_min_ns == INT32_MAX ? 0 : p->err_min_ns,
		    p->err_max_ns == INT32_MIN ? 0 : p->err_max_ns, p->err_avg_ns);
	}
	for (unsigned i = 0; i < m->n_talkers; ++i) {
		const struct milan_media_talker *t = &m->talker[i];
		say(LOG_INFO,
		    "talker %u %s%s stream %016llx -> %012llx | PDUs %llu underruns %llu overruns %llu late %llu "
		    "send errors %llu | level %d..%d avg %.2f (target %d) pitch %u | worst send delay %d ns",
		    i, t->active ? "active" : "idle", t->locked ? ", locked" : "", (unsigned long long)t->stream_id,
		    (unsigned long long)t->dest_mac, (unsigned long long)t->frames_tx, (unsigned long long)t->underruns,
		    (unsigned long long)t->overruns, (unsigned long long)t->late, (unsigned long long)t->send_errors,
		    t->level_min == INT32_MAX ? 0 : t->level_min, t->level_max == INT32_MIN ? 0 : t->level_max,
		    t->level_avg_milli / 1000.0, t->level_target, t->pitch, t->late_max_ns);
	}
	if (opt.crf_out) {
		const struct milan_media_crf_tx *x = &m->crf_tx;
		say(LOG_INFO, "crf out %s stream %016llx -> %012llx | PDUs %llu send errors %llu",
		    x->active ? "active" : "idle", (unsigned long long)x->stream_id, (unsigned long long)x->dest_mac,
		    (unsigned long long)x->pdus, (unsigned long long)x->send_errors);
	}
	say(LOG_INFO, "gPTP rate %+.3f ppm residual %lld ns", (gptp_time_rate(clk) - 1.0) * 1e6, (long long)clk->residual_ns);
	loop_report();
}

// CLOCK_DOMAIN 0's CLOCK_SOURCE, as milan-ctrld publishes it (datapath.h), for
// the board's media clock: 0 INTERNAL, 1 the CRF input's reference, 2 + k AAF
// input k's. A source whose receive path does not run here has no reference:
// the media clock is then not locked to it (media_clock.h).
static void follow_clock_source(struct media_clock *mc, const struct milan_dp *dp, struct media_ref *refs, bool crf,
				unsigned n_inputs, int64_t now)
{
	struct milan_dp d;
	// Contention is not a request for INTERNAL. A transient fallback can
	// prematurely lock an AAF input before its selected reference is ready,
	// then unlock it again when the next complete datapath sample arrives.
	if (dp != NULL && !milan_dp_snapshot(dp, &d)) {
		return;
	}
	unsigned source = dp != NULL ? d.clock_source : MEDIA_CLOCK_INTERNAL;
	const struct media_ref *ref = NULL;
	if (source == MEDIA_CLOCK_CRF && crf) {
		ref = &refs[0];
	} else if (source >= MEDIA_CLOCK_AAF0 && source - MEDIA_CLOCK_AAF0 < n_inputs) {
		ref = &refs[1 + source - MEDIA_CLOCK_AAF0];
	}
	media_clock_follow(mc, source, ref, now);
}

// The headphone jack's channels: a stereo pair (the AEM's "Jack Out L" and "Jack Out R")
#define JACK_CHANNELS 2u
// how far off the media clock the codec's crystal may run (asrc.h)
#define JACK_RANGE_PPM 1000

// sim:PPM[:WAV]: a simulated codec's capture ramp is the counting ramp shifted by this
#define JACK_SIM_SHIFT 4u

static int64_t started_ns;              // CLOCK_MONOTONIC at the start, for sim:...@MS

// sim:PPM[+US][@MS][!FAULTS][:WAV]: a simulated codec whose crystal runs PPM
// off gPTP, whose path holds US microseconds past its buffer, and which records
// what it plays into WAV. False while it has not appeared: MS ms after the
// start, a codec whose driver registers it late. FAULTS (*faults, NULL for
// none) up to the ':' or the end: what befalls each capture opened, in order
static bool sim_spec(const char *spec, double *ppm, unsigned long *us, const char **wav, const char **faults)
{
	char *end;
	*ppm = strtod(spec + 4, &end);
	*us = *end == '+' ? strtoul(end + 1, &end, 10) : 0;
	unsigned long ms = *end == '@' ? strtoul(end + 1, &end, 10) : 0;
	*faults = NULL;
	if (*end == '!') {
		*faults = ++end;
		end += strcspn(end, ":");
	}
	*wav = *end == ':' ? end + 1 : NULL;
	return milan_mono_ns() - started_ns >= (int64_t)ms * 1000000;
}

// -j: the jack's sink, the codec's PCM behind the rate converter, or a
// simulated codec (sim_spec). NULL when it cannot open
static struct audio_sink *jack_open(const char *spec)
{
	struct audio_sink *raw;
	if (strncmp(spec, "sim:", 4) == 0) {
		double ppm;
		unsigned long us;
		const char *wav, *faults;
		if (!sim_spec(spec, &ppm, &us, &wav, &faults)) {
			return NULL;
		}
		raw = audio_sim_sink_open(JACK_CHANNELS, 48000, ppm, wav);
		if (raw != NULL) {
			// a crystal, not a USB host: it takes no pitch
			raw->pitch_min = raw->pitch_max = 1000000;
			audio_sim_sink_latency(raw, (unsigned)(us * 48u / 1000u));
		}
	} else {
		raw = audio_alsa_sink_open(spec, NULL, JACK_CHANNELS, 48000);
	}
	return raw != NULL ? audio_asrc_open(raw, JACK_RANGE_PPM) : NULL;
}

// The simulated capture's fault (sim_spec): r a pitch range the converter
// refuses (as one it could not allocate: raw closed, NULL), g its device lost
// at its first avail (in jack_in_attach's skip), G at its 16000th (about 1 s
// of the talker's slots after it took it up: two a slot)
static void sim_fault(struct audio_src *raw, char fault)
{
	if (fault == 'r') {
		raw->pitch_min = raw->pitch_max - 1;
	} else if (fault == 'g' || fault == 'G') {
		audio_sim_src_gone_after(raw, fault == 'g' ? 0u : 16000u);
	}
}

// -j: the jack's microphone, the codec's capture (before the rate converter
// jack_in puts it behind); sim:PPM[@MS][!FAULTS] a codec whose crystal runs
// PPM off gPTP, capturing the shifted ramp. NULL when it cannot open
static struct audio_src *mic_raw_open(const char *spec)
{
	if (strncmp(spec, "sim:", 4) == 0) {
		static unsigned opened;
		double ppm;
		unsigned long us;
		const char *wav, *faults;
		if (!sim_spec(spec, &ppm, &us, &wav, &faults)) {
			return NULL;
		}
		struct audio_src *raw = audio_sim_codec_open(JACK_CHANNELS, 48000, ppm, JACK_SIM_SHIFT);
		if (raw != NULL && faults != NULL && opened < strcspn(faults, ":")) {
			sim_fault(raw, faults[opened]);
		}
		opened++;
		return raw;
	}
	return audio_alsa_open(spec, NULL, JACK_CHANNELS, 48000, 0);
}

// The jack's codec (-j). Its card may come up after this daemon, or come back
// after the codec was bound again: the streams do not wait for it. The
// jack's playout and its microphone's tap start without it, silent, and each
// direction is handed its PCM (playout_attach, jack_in_attach) once it opens:
// tried before the threads start, then by the housekeeping loop, each
// direction on its own (jack_retry.h), until it is attached. A direction that
// opens says nothing of the other: one may be held by another process for a
// while, or not be in the device tree; neither is given up, and each failure
// is logged once. A capture that loses its device later (the codec unbound)
// is let go by the talker and opened again the same way. The playback has no
// such signal: a sink that loses its device stays the playout's (as in 4.0.3;
// issue 80).
struct jack_codec {
	struct jack_retry snk, mic;     // the playback and the capture
};

// One housekeeping tick: the playout `jack` gets the codec's playback if its
// try is due and it opens; *snk keeps the sink, for its close after the
// playout stops
static void jack_try_snk(struct jack_codec *jc, struct playout *jack, struct audio_sink **snk)
{
	double after = (double)(milan_mono_ns() - started_ns) / 1e9;
	if (jack_retry_due(&jc->snk)) {
		struct audio_sink *s = jack_open(opt.jack);
		if (s != NULL && jack != NULL && playout_attach(jack, s) == 0) {
			*snk = s;
			jack_retry_done(&jc->snk);
			say(LOG_INFO, "jack on %s: the codec's playback attached, %.1f s after the start", opt.jack, after);
		} else {
			bool refused = s != NULL;
			if (s != NULL) {
				s->close(s);
			}
			if (jack_retry_failed(&jc->snk, refused)) {
				say(refused ? LOG_ERR : LOG_WARNING, "-j %s: the jack's playback %s, %.1f s after the start; "
				    "the jack stays silent until it opens, tried again every %u s at most", opt.jack,
				    refused ? "opened but the playout refused it" : "PCM still does not open", after,
				    JACK_RETRY_CAP_TICKS / 10u);
			}
		}
	}
}

// The same for the tap `mic` and the codec's capture: at the start, before the
// talker runs, and then each housekeeping tick. Wanted until a capture is
// handed over (its converter made, its backlog skipped): one the converter
// refuses, or that loses its device on the way, is tried again as one that
// does not open. A capture the talker let go once it lost its device is
// closed here, and the codec opened again
static void jack_try_mic(struct jack_codec *jc, struct jack_in *mic)
{
	double after = (double)(milan_mono_ns() - started_ns) / 1e9;
	if (jack_in_reclaim(mic)) {
		say(LOG_WARNING, "jack in on %s: the codec's capture lost its device, %.1f s after the start; Jack In is "
		    "silent until it opens again", opt.jack, after);
		jack_retry_init(&jc->mic, true);
	}
	if (jack_retry_due(&jc->mic)) {
		struct audio_src *raw = mic_raw_open(opt.jack);
		int rc = raw != NULL ? jack_in_attach(mic, raw) : -1;
		bool refused = raw != NULL && rc != -ENODEV;
		if (rc == 0) {
			jack_retry_done(&jc->mic);
			say(LOG_INFO, "jack in on %s: the codec's capture attached, %.1f s after the start", opt.jack, after);
		} else if (jack_retry_failed(&jc->mic, refused)) {
			// jack_in_attach closed raw
			say(refused ? LOG_ERR : LOG_WARNING, "-j %s: the jack's capture %s, %.1f s after the start; Jack In "
			    "stays silent until it opens, tried again every %u s at most", opt.jack,
			    refused ? "opened but does not fit the tap's queue (or no memory)"
			    : raw != NULL ? "lost its device as it was handed over" : "PCM still does not open",
			    after, JACK_RETRY_CAP_TICKS / 10u);
		}
	}
}

// The jack's microphone, when it changes state and every 10 s while it runs
static void mic_report(struct jack_in *mic, bool every)
{
	static struct jack_in_counts last;
	struct jack_in_counts n;
	jack_in_report(mic, &n);
	if (!every && n.running == last.running && n.locked == last.locked && n.underruns == last.underruns &&
	    n.lost == last.lost && n.overruns == last.overruns) {
		return;
	}
	last = n;
	if (!every || n.running) {
		say(LOG_INFO, "jack in %s%s | frames %llu primes %llu underruns %llu overruns %llu lost %llu | pitch %ld "
		    "level %ld", n.running ? "running" : "priming", n.locked ? ", locked" : "",
		    (unsigned long long)n.frames, (unsigned long long)n.primes, (unsigned long long)n.underruns,
		    (unsigned long long)n.overruns, (unsigned long long)n.lost, n.pitch, n.level);
	}
}

// The jack's playout, when it changes state and every 10 s while it plays: the
// media block has no room for it
static void jack_report(const struct playout *jack, bool every)
{
	static struct milan_media_playout last;
	struct milan_media_playout p;
	playout_report(jack, &p);
	if (!every && p.active == last.active && p.locked == last.locked && p.jumps == last.jumps &&
	    p.underruns == last.underruns) {
		return;
	}
	last = p;
	if (!every || p.active) {
		say(LOG_INFO, "jack %s%s | frames %llu placements %llu jumps %llu underruns %llu | pitch %u queue %d | "
		    "presentation error avg %d ns", p.active ? "active" : "idle", p.locked ? ", locked" : "",
		    (unsigned long long)p.frames, (unsigned long long)p.placements, (unsigned long long)p.jumps,
		    (unsigned long long)p.underruns, p.pitch, p.queue_frames, p.err_avg_ns);
	}
}

// The jack's latency, as its playout measured it after a placement (playout.h):
// the latest measurement, at most every 10 s (100 ticks), so that a playout
// placed again every backoff does not flood the log
static void jack_latency_report(struct playout *jack, unsigned tick)
{
	static unsigned long long last_n;
	static unsigned last_tick;
	unsigned long long n = atomic_load_explicit(&jack->latency_n, memory_order_acquire);
	if (n == last_n || (last_n != 0 && tick - last_tick < 100u)) {
		return;
	}
	say(LOG_INFO, "jack latency %lld us measured after placement %llu (%llu since the last line), %u frames skipped",
	    (long long)(atomic_load_explicit(&jack->latency_ns, memory_order_relaxed) / 1000), n, n - last_n,
	    atomic_load_explicit(&jack->latency_skipped, memory_order_relaxed));
	last_n = n;
	last_tick = tick;
}

// The ticks a due placement of playout `p` waited for a write in progress
// (playout.h), when they grew, at most every 10 s (100 ticks)
struct deferred_report {
	unsigned last, at;
	bool said;
};
static void deferred_report(const char *what, const struct playout *p, struct deferred_report *r, unsigned tick)
{
	unsigned n = atomic_load_explicit(&p->deferred, memory_order_relaxed);
	if (n == r->last || (r->said && tick - r->at < 100u)) {
		return;
	}
	say(LOG_INFO, "%s placement deferred %u ticks (%u since the last line) for a write in progress", what, n,
	    n - r->last);
	r->last = n;
	r->at = tick;
	r->said = true;
}

// The stream-port loopback, every 10 s while a Loopback In takes frames, and
// at once when one of its channels gains or loses its source or a frame came
// late: the media block has no room for it
static void loop_line_report(const struct loopback *l, bool every)
{
	static struct loopback_counts last;
	struct loopback_counts n;
	loopback_report(l, &n);
	bool moved = false, fed = false;
	for (unsigned k = 0; k < LOOPBACK_CLUSTERS; ++k) {
		moved = moved || n.cuts[k] != last.cuts[k] || n.late[k] != last.late[k];
		fed = fed || n.frames[k] != last.frames[k];
	}
	if (!moved && !(every && fed)) {
		return;
	}
	last = n;
	say(LOG_INFO, "loopback | in 01 frames %llu late %llu cuts %llu sent %llu | in 02 frames %llu late %llu cuts %llu "
	    "sent %llu", (unsigned long long)n.frames[0], (unsigned long long)n.late[0], (unsigned long long)n.cuts[0],
	    (unsigned long long)n.sent[0], (unsigned long long)n.frames[1], (unsigned long long)n.late[1],
	    (unsigned long long)n.cuts[1], (unsigned long long)n.sent[1]);
}

// -Z, the start: the combined-napi map and flag were set before the loop
// threads bound their sockets (rtc_poll_socket_prepare), the listener's first; they have published their NAPI ids;
// rtc_poll's socket mode checks and sets up the interface; then each thread puts its socket in busy mode and spins.
// Any step failing stops everything, and milan-mediad starts again without -Z.
static bool loops_done(struct loop *lp, unsigned n, bool (*done)(struct loop *l))
{
	for (unsigned i = 0; i < n; ++i) {
		if (!done(&lp[i])) {
			return false;
		}
	}
	return true;
}
// n loops from lp: at most 2 s
static void loops_wait_n(struct loop *lp, unsigned n, bool (*done)(struct loop *l))
{
	for (unsigned i = 0; i < 100u && !loops_done(lp, n, done) && !stop_requested; ++i) {
		struct timespec ts = {0, 20000000};
		nanosleep(&ts, NULL);
	}
}
static void loops_wait(struct loop *lp, bool (*done)(struct loop *l))
{
	loops_wait_n(lp, 2u, done);
}
static bool loop_published(struct loop *l)
{
	return atomic_load(&l->published);
}
static bool loop_answered(struct loop *l)
{
	return atomic_load(&l->busy) != LOOP_BUSY_NO;
}
// Why the loops did not start: START_WITHOUT_LOOPS puts its name in the new start's environment
// (MEDIA_MODE_REFUSED_ENV), which takes -Z as not given
static bool loops_refused(enum media_mode_why code, const char *why)
{
	if (stop_requested) {
		return false; // a stop during the start: no check failed, and nothing starts again
	}
	media_mode_refused_set(code);
	say(LOG_ERR, "-Z: %s: starting again without the loops", why);
	return false;
}

// socket mode: each check of the talker's fallback NAPI thread (rtc_poll_cfg.placed)
static void fallback_placed(void *tk, bool placed)
{
	talker_hold(tk, !placed);
}

// tk: the talker, NULL for none
static bool loops_start(struct loop *lp, bool crf, struct talker *tk)
{
	loops_wait(lp, loop_published);
	if (!loop_published(&lp[0]) || !loop_published(&lp[1])) {
		return loops_refused(MEDIA_WHY_BIND, "a loop thread did not bind its socket within 2 s");
	}
	struct rtc_poll_cfg rc_cfg = {.ifname = opt.ifname, .cpu = -1, .hk_cpu = 0, .xsk_tx = opt.xsk_tx,
				      .xsk_rx = opt.xsk_rx, .log = say, .sockets = true, .tx_cpu = opt.cpu,
				      .rx_cpu = opt.rx_cpu, .loop_prio = opt.rt_priority, .loops = {&lp[0], &lp[1]},
				      .placed = tk != NULL ? fallback_placed : NULL, .ctx = tk};
	if (rtc_poll_start(&rc_cfg) != 0) {
		return loops_refused(MEDIA_WHY_SOCKET_CHECKS, "the socket mode's checks (above)");
	}
	atomic_store(&lp[0].mode, LOOP_ON);
	atomic_store(&lp[1].mode, LOOP_ON);
	loops_wait(lp, loop_answered);
	for (unsigned i = 0; i < 2u; ++i) {
		int b = atomic_load(&lp[i].busy);
		if (b != LOOP_BUSY_YES) {
			char why[128];
			snprintf(why, sizeof why, "the %s loop's busy mode: %s", lp[i].name,
				 b == LOOP_BUSY_FAILED ? strerror(atomic_load(&lp[i].err)) : "no answer within 2 s");
			return loops_refused(MEDIA_WHY_BUSY_MODE, why);
		}
	}
	if (tk != NULL) {
		talker_hold(tk, !rtc_poll_fallback_placed()); // the start's own check, before the first tick
	}
	say(LOG_INFO, "-Z: loops on: the talker on CPU %d, the listener on CPU %d%s, busy polling their sockets",
	    opt.cpu, opt.rx_cpu, crf ? " with the CRF input inline" : "");
	return true;
}

// the board's script that places the NAPI threads for the mode that runs (milan-bridge.sh, AVB_LOOPS_HELPER), in a
// process of its own: it waits for the start this process was started by, and the pid tells it whether this process
// still runs then
static void tell_board(void)
{
	const char *helper = getenv("AVB_LOOPS_HELPER");
	if (helper == NULL || helper[0] == '\0') {
		return;
	}
	char self[12];
	snprintf(self, sizeof self, "%d", (int)getpid());
	pid_t pid = fork();
	if (pid == 0) {
		if (setsid() >= 0 && fork() == 0) {
			(void)sigprocmask(SIG_UNBLOCK, &stop_signals, NULL);
			execl(helper, helper, "loops-refused", self, (char *)NULL);
			say(LOG_ERR, "%s: %s", helper, strerror(errno));
		}
		_exit(0);
	}
	if (pid > 0) {
		(void)waitpid(pid, NULL, 0);
	}
}

// The same command line again in this process (its pid is the one milan-bridge.sh knows): a start of its own, which
// keeps nothing of this one, so the threads run exactly as they do without -Z. Returns only on an error.
static int start_again(char **argv)
{
	char self[PATH_MAX];
	ssize_t n = readlink("/proc/self/exe", self, sizeof self - 1u);
	if (n <= 0) {
		say(LOG_ERR, "/proc/self/exe: %s", strerror(errno));
		return 1;
	}
	self[n] = '\0';
	// a stop from here on waits for the new start's handler. One of this start's threads that has the signals open
	// may take it instead: it ends the process then, as a flag set here would be lost at the exec
	(void)sigprocmask(SIG_BLOCK, &stop_signals, NULL);
	(void)signal(SIGTERM, SIG_DFL);
	(void)signal(SIGINT, SIG_DFL);
	if (stop_requested) {
		return 0;
	}
	// the PCMs and whatever else a library opened
	(void)syscall(SYS_close_range, 3u, ~0u, CLOSE_RANGE_CLOEXEC);
	if (then == START_WITHOUT_LOOPS) {
		(void)setenv(MEDIA_MODE_REFUSED_ENV, media_mode_why_name(media_mode_refused()), 1);
		tell_board();
	}
	execv(self, argv);
	say(LOG_ERR, "%s: %s", self, strerror(errno));
	return 1;
}

// The media telemetry (media_tm.h): with it, the talker's and the listener's threads are their second builds. Said once,
// since those are not the same code. Either is NULL when this run has none. `p`: what the playout will start with.
static bool media_telemetry_start(const struct talker_cfg *t, const struct listener_cfg *l, const struct playout_cfg *p,
				  bool loops)
{
	struct mtm_settings set = {.loops = loops};
	if (t != NULL) {
		set.talks = true;
		set.lead_ns = t->lead_ns;
		set.fixed_delay_ns = t->fixed_delay_ns;
		set.late_ns = t->late_ns;
	}
	if (l != NULL) {
		set.inputs = l->n_streams;
		set.guard_ns = playout_lead_ns(p);
		set.early_ns = l->early_ns;
	}
	const char *off = !media_tm_requested() ? "AVB_MEDIA_TELEMETRY is not 1"
			  : media_diagnostics ? "the diagnostics are on, and their code is not in those threads"
			  : t == NULL && l == NULL ? "no media thread" : NULL;
	if (off == NULL && media_tm_start(opt.media_name, &set, say)) {
		say(LOG_INFO, "media telemetry on: the media threads are the builds that measure themselves, their figures in %s"
		    MEDIA_TM_SUFFIX, opt.media_name);
		return true;
	}
	if (off == NULL) {
		say(LOG_WARNING, "media telemetry off: its memory: %s", strerror(errno));
	} else {
		say(LOG_INFO, "media telemetry off (%s): the plain media threads", off);
	}
	media_tm_remove(opt.media_name);
	return false;
}

static int run(int argc, char **argv)
{
	if (parse(argc, argv) != 0) {
		return 2;
	}
	started_ns = milan_mono_ns();
	media_diagnostics = diagnostics_requested();
	if (opt.use_syslog) {
		openlog("milan-mediad", LOG_PID, LOG_DAEMON);
	}
	rtc_poll_undo(say);
	if (opt.undo) {
		return 0;
	}
	// why the streams run as they do (media_mode.h): a start after the loops failed has the reason
	enum media_mode_why why = media_mode_why_parse(getenv(MEDIA_MODE_REFUSED_ENV));
	if (why != MEDIA_WHY_NONE) {
		opt.loops = false;
	}
	if (opt.loops && !(opt.listener && (opt.talker || opt.crf_out))) {
		say(LOG_NOTICE, "-Z: needs the talker and the listener (-r): running without the loops");
		opt.loops = false;
		why = MEDIA_WHY_ONE_ROLE;
	}
	if (opt.vlan_ifname == NULL) {
		opt.vlan_ifname = opt.ifname;
	}
	if (opt.rx_cpu == -2) {
		opt.rx_cpu = opt.cpu;
	}
	if (opt.playout_cpu == -2) {
		opt.playout_cpu = opt.cpu;
	}
	if (opt.loops && (opt.xsk_tx < 0 || opt.xsk_rx < 0 || opt.rtc_cpu >= 0 || opt.cpu < 0 || opt.rx_cpu < 0 ||
			  opt.playout_cpu < 0 || opt.cpu == opt.rx_cpu || opt.cpu == opt.playout_cpu ||
			  opt.rx_cpu == opt.playout_cpu || opt.rt_priority < 2)) {
		say(LOG_ERR, "-Z: needs -x, three different CPUs in -a -b -A, a SCHED_FIFO -P of 2 or more, and no -Y: "
		    "starting again without the loops");
		media_mode_refused_set(MEDIA_WHY_OPTIONS);
		then = START_WITHOUT_LOOPS;
		return 0;
	}
	unsigned tch[MILAN_MEDIA_MAX_AAF], lch[MILAN_MEDIA_MAX_AAF];
	int nt = runs(opt.talker_runs, tch);
	int nl = runs(opt.listener_runs, lch);
	if (nt < 0 || nl < 0) {
		say(LOG_ERR, "-t/-l: up to %u streams of at least one channel, %u channels in all", MILAN_MEDIA_MAX_AAF,
		    opt.channels);
		return 2;
	}
	if (opt.jack != NULL) {
		if (!opt.listener && !opt.talker) {
			say(LOG_ERR, "-j: the jack plays an input's clusters and captures an output's (-r listener, talker)");
			return 2;
		}
		if (opt.listener && opt.jack_port >= (int)MILAN_DP_MAX_PORTS) {
			say(LOG_ERR, "-p: the jack plays the clusters of one of the STREAM_PORT_INPUTs (0..%u)",
			    MILAN_DP_MAX_PORTS - 1u);
			return 2;
		}
		if (opt.jack_queue_ns < 1000000 || opt.jack_queue_ns > 20000000) {
			say(LOG_ERR, "-q: a queue of 1000000 to 20000000 ns");
			return 2;
		}
	}
	struct gptp_time clk;
	int rc = gptp_time_open(&clk, opt.ifname);
	if (rc != 0) {
		say(LOG_ERR, "PTP clock of %s: %s", opt.ifname, strerror(-rc));
		return 1;
	}
	if (clk.phc_fd < 0) {
		say(LOG_WARNING, "%s has no PTP clock: gPTP time is CLOCK_TAI", opt.ifname);
	}
	// flexptpd's block is named after the interface it runs on, as milan-ctrld takes it
	char gptp_default[IFNAMSIZ + 16];
	if (opt.gptp_shm == NULL) {
		snprintf(gptp_default, sizeof gptp_default, "flexptpd.%s", opt.ifname);
		opt.gptp_shm = gptp_default;
	}
	if (strcmp(opt.gptp_shm, "none") != 0) {
		rc = gptp_time_watch(&clk, opt.gptp_shm);
		if (rc != 0) {
			say(LOG_ERR, "flexptpd's block %s: %s", opt.gptp_shm, strerror(-rc));
			return 1;
		}
	}
	// with flexptpd's count in view, so its steps until now are none to the model, and before any thread reads
	// gPTP time
	rc = gptp_time_calibrate(&clk);
	if (rc != 0) {
		say(LOG_ERR, "reading the PTP clock of %s: %s", opt.ifname, strerror(-rc));
		return 1;
	}

	struct sigaction sa = {.sa_handler = on_signal};
	sigemptyset(&sa.sa_mask);
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGUSR1, &sa, NULL);
	// held over start_again's exec
	(void)sigprocmask(SIG_UNBLOCK, &stop_signals, NULL);

	if (opt.lead_ns < 0 || opt.lead_ns > 1000000) {
		say(LOG_ERR, "-w: a lead of 0 to 1000000 ns");
		return 1;
	}
	if (opt.fixed_delay_ns > 125000) {
		say(LOG_ERR, "-F: a fixed delay of 0 to 125000 ns (Milan v1.2 5.3.7.6)");
		return 1;
	}
	if (opt.sim_loop_ms > 0 && (opt.sim == NULL || !opt.sim_loop || opt.sim_loop_ms > 1000u)) {
		say(LOG_ERR, "-k: a delay of 1 to 1000 ms, for the looping simulated host of -S and -K");
		return 1;
	}
	// the delay in frames at the simulated host's 48 kHz (its sources open below)
	if (opt.sim != NULL && opt.sim_loop && audio_sim_loop(opt.channels, opt.sim_loop_ms * 48000u / 1000u) != 0) {
		say(LOG_ERR, "-K: no memory for the loop");
		return 1;
	}
	// S99usb_gadgets builds the gadget after S95avb has started us: wait for it
	struct audio_src *src = NULL;
	struct audio_sink *snk = NULL;
	bool need_src = opt.talker || opt.crf_out;
	for (int i = 0; ((need_src && src == NULL) || (opt.listener && snk == NULL)) && !stop_requested; ++i) {
		if (need_src && src == NULL) {
			src = opt.sim != NULL ? audio_sim_open(opt.channels, 48000, strtod(opt.sim, NULL))
					      : audio_alsa_open(opt.pcm, opt.ctl, opt.channels, 48000,
								opt.loops ? LOOP_PITCH_POLL_MS : 0u);
		}
		if (opt.listener && snk == NULL) {
			snk = opt.sim != NULL ? audio_sim_sink_open(opt.channels, 48000, strtod(opt.sim, NULL), opt.sim_wav)
					      : audio_alsa_sink_open(opt.playback, opt.ctl, opt.channels, 48000);
		}
		if ((need_src && src == NULL) || (opt.listener && snk == NULL)) {
			if (i == 0) {
				say(LOG_INFO, "waiting for the gadget's PCMs");
			}
			sleep(1);
		}
	}
	if (stop_requested) {
		return 0;
	}
	// the jack (-j): a playback already there is the playout's from the start;
	// one that is not is attached when it opens (jack_codec), and the jack's
	// playout starts without it. The microphone's tap always starts without
	// its capture, which is handed over as it would be later
	struct audio_sink *jack_snk = NULL;
	struct jack_in *mic = NULL;
	struct jack_codec jc;
	jack_retry_init(&jc.snk, false);
	jack_retry_init(&jc.mic, false);
	if (opt.jack != NULL) {
		unsigned target = (unsigned)(opt.jack_queue_ns * 48 / 1000000);
		jack_snk = opt.listener ? jack_open(opt.jack) : NULL;
		jack_retry_init(&jc.snk, opt.listener && jack_snk == NULL);
		if (opt.talker) {
			// the tap first, silent; the capture handed over as a later one is,
			// and tried again as it is if that fails
			mic = jack_in_detached(target, 2u * target);
			if (mic == NULL) {
				say(LOG_ERR, "-j %s: the jack's microphone cannot queue %u frames; running without it", opt.jack,
				    target);
			}
			jack_retry_init(&jc.mic, mic != NULL);
			if (mic != NULL) {
				jack_try_mic(&jc, mic);
			}
		}
		if (jack_snk == NULL && (mic == NULL || !jack_in_attached(mic))) {
			say(LOG_INFO, "-j %s: no codec yet; the streams start without it, and the jack is attached once it "
			    "opens", opt.jack);
		}
	}
	// frames past -M are dropped before they can fill the gadget's capture
	// buffer, whose overrun would lose them uncounted (cushion.h)
	if (src != NULL) {
		unsigned m = cushion_max(opt.level_target, opt.level_max, src->buffer_frames, 6);
		if (m == 0) {
			say(LOG_ERR, "-L %u: no cushion that deep fits the capture buffer of %lu frames", opt.level_target,
			    src->buffer_frames);
			return 1;
		}
		if (m != opt.level_max) {
			say(LOG_WARNING, "-M %u: past the capture buffer of %lu frames, %u frames kept free: %u",
			    opt.level_max, src->buffer_frames, CUSHION_SPARE, m);
			opt.level_max = m;
		}
	}
	// -Z: the talker loop and the listener loop, or none (loop.h)
	static struct loop lp[2] = {{.name = "talker"}, {.name = "listener"}};
	bool loops = opt.loops;
	if (loops && !rtc_poll_isolated(opt.cpu, opt.rx_cpu, say)) {
		(void)loops_refused(MEDIA_WHY_ISOLATION, "their CPUs are not isolated (above)");
		then = START_WITHOUT_LOOPS;
		return 1;
	}
	if (loops) {
		// the combined-napi map and flag before any socket binds (rtc_poll.h)
		(void)atexit(rtc_poll_stop);
		if (rtc_poll_socket_prepare(opt.ifname, opt.xsk_tx, say) != 0) {
			(void)loops_refused(MEDIA_WHY_SHARED_POLL, "the shared poll (above)");
			then = START_WITHOUT_LOOPS;
			return 1;
		}
		// AVB_LOOP_STATS=1: each loop's stats (loop_prof.h prof_stats), before its thread starts
		if (prof_stats_requested()) {
			(void)prof_stats_attach(&lp[0].prof);
			(void)prof_stats_attach(&lp[1].prof);
		}
	}
	// the USB capture through the ring the playout thread fills (audio_ring.h), the ring owning the PCM's handle
	bool src_ring = false;
	if (loops && src != NULL) {
		struct audio_src *ring = audio_ring_open(src, 2u * opt.level_max);
		if (ring != NULL) {
			src = ring;
			src_ring = true;
		} else {
			say(LOG_WARNING, "-Z: the USB ring: %s; the talker loop reads the PCM itself", strerror(errno));
		}
	}
	const struct milan_dp *dp = NULL;
	for (int i = 0; dp == NULL && !stop_requested; ++i) {
		dp = milan_dp_open(opt.dp_name);
		if (dp == NULL) {
			if (i == 0) {
				say(LOG_INFO, "waiting for milan-ctrld's datapath block %s", opt.dp_name);
			}
			sleep(1);
		}
	}
	if (dp == NULL) {
		return 0;               // stopped meanwhile
	}
	struct milan_media *media = milan_media_create(opt.media_name);
	if (media == NULL) {
		say(LOG_ERR, "media block %s: %s", opt.media_name, strerror(errno));
		return 1;
	}
	int below = opt.rt_priority > 1 ? opt.rt_priority - 1 : opt.rt_priority;

	// the board's media clock, and the media clock inputs' references to follow:
	// refs[0] the CRF input's (CLOCK_SOURCE 1), refs[1 + k] AAF input k's (2 + k)
	static struct media_clock mclock;
	static struct media_ref refs[1 + MILAN_MEDIA_MAX_AAF];
	media_clock_init(&mclock);

	int trace_rc = media_diagnostics ? media_trace_start(opt.media_name) : 0;
	if (trace_rc) {
		say(LOG_ERR, "receive trace: %s", strerror(trace_rc));
		return 1;
	}
	static struct talker tk;
	int64_t pace = opt.pace_ns;
	if (need_src && pace < 0) {
		int rc = opt.link_mbps ? 0 : link_start();
		if (rc) {
			say(LOG_ERR, "link polling: %s", strerror(rc));
			return 1;
		}
		pace_from_link(&pace);
	} else if (need_src) {
		say(LOG_INFO, "talker: paced at %lld ns (-G)", (long long)pace);
	}
	struct talker_cfg tcfg = {
		.ifname = opt.vlan_ifname,
		.priority = 3,
		.n_streams = opt.talker ? (unsigned)nt : 0u,
		.usb_channels = opt.channels,
		.run_always = opt.run_always,
		.crf = opt.crf_out,
		.frames_per_pdu = 6,
		.pto_ns = opt.pto_ns,
		.fixed_delay_ns = opt.fixed_delay_ns,
		.level_target = opt.level_target,
		.level_max = opt.level_max,
		.late_ns = 50000,
		.lead_ns = opt.lead_ns,
		.pace_ns = pace,
		.rt_priority = opt.rt_priority,
		.cpu = opt.cpu,
		.src_mac = opt.self_loop ? SELF_LOOP_MAC : 0u,
		.xsk_queue = opt.xsk_tx,
		.say = say,
		.src = src,
		.clk = &clk,
		.dp = dp,
		.mc = &mclock,
		.loop = loops ? &lp[0] : NULL,
		.src_ring_on = src_ring ? audio_ring_on : NULL,
	};
	memcpy(tcfg.channels, tch, sizeof tch);
	// The clusters past the ports' runs, as the model numbers them (talker.h
	// talker_tap): the microphone's on the SK-AM62B-P1 (-j), right after the
	// last port's run, and the loopback's two (added with the loopback below),
	// every port's last two on every model
	tcfg.tap_port = MILAN_DP_LAST_PORT;
	// the loopback's two are the model's, run or not: in a run without the
	// loopback (one role alone) they stay its own, silent, never the microphone's
	tcfg.tap_end_reserved = LOOPBACK_CLUSTERS;
	if (mic != NULL && tcfg.n_streams > 0) {
		tcfg.taps[tcfg.n_taps++] = &mic->tap;
		say(LOG_INFO, "jack in on %s: the cluster of the last STREAM_PORT_OUTPUT past its run of USB channels, as "
		    "mapped; %u frames queued for the talker", opt.jack, mic->target);
	}
	// The listeners' window is the remote talkers', not this talker's -o (PTO401).
	// AAF inputs: Milan v1.2 4.4.2.1 has a Listener buffer received audio for up
	// to 2.126 ms, 2 ms (the maximum presentation time offset) + 125 us (timing
	// uncertainty) + 1 us (gPTP), the STREAM_INPUT buffer_length it advertises
	// (Milan v1.2 5.3.3.4, IEEE 1722.1-2021 7.4.77: TTmax <= Tbuf - TUmax - PSTmax).
	// A PDU stamped farther ahead is EARLY_TIMESTAMP. The CRF input carries no
	// audio to buffer (4.4.2.1 does not cover it): its window stays as it was.
	int64_t early = opt.early_ns > 0 ? opt.early_ns : MILAN_LISTENER_BUFFER_NS;
	int64_t crf_early = opt.early_ns > 0 ? opt.early_ns
			   : 4 * (int64_t)opt.pto_ns > 8000000 ? 4 * (int64_t)opt.pto_ns : 8000000;
	static struct playout po;
	struct playout_cfg pcfg = {
		.channels = opt.channels,
		.in_flight_ns = opt.sim != NULL ? 0 : opt.in_flight_ns,
		.queue_ns = opt.queue_ns,
		// whole frames, rounded up: no input writes closer to the writer than asked
		.guard_frames = opt.guard_ns > 0 ? (unsigned)((opt.guard_ns * 48 + 999999) / 1000000) : 0,
		.ahead_ns = early,
		.rt_priority = below,
		.cpu = opt.playout_cpu,
		.snk = snk,
		.clk = &clk,
		.mc = &mclock,
		.capture = src_ring ? src : NULL,
		.capture_fill = src_ring ? audio_ring_fill : NULL,
	};
	// the jack's playout: the same media clock and frames as the gadget's, into
	// the codec through the rate converter, whose pitch its servo steers as it
	// steers the gadget's. Audio leaves the jack -q (and the codec's own
	// filters) after its presentation time: nothing lies before the codec's
	// queue, so no in-flight time. The codec's path holds frames past its PCM
	// buffer (the rate converter's taps, the serial port's FIFO; 1.1 ms on the
	// SK-AM62B-P1) that its delay counts: measured after each placement
	static struct playout jack;
	struct playout_cfg jcfg = pcfg;
	jcfg.channels = JACK_CHANNELS;
	jcfg.in_flight_ns = 0;
	jcfg.queue_ns = opt.jack_queue_ns;
	jcfg.measure_latency = true;
	jcfg.snk = jack_snk;
	jcfg.capture = NULL;
	jcfg.capture_fill = NULL;
	static struct listener ls;
	// the CRF input's PDUs in another subtype that the listener receives (crf_rx.h)
	static struct crf_rx_others crf_others;
	struct listener_cfg lcfg = {
		.ifname = opt.ifname,
		.n_streams = (unsigned)nl,
		.pto_ns = opt.pto_ns,
		.early_ns = early,
		.interrupt_ns = opt.interrupt_ns,
		.rt_priority = below,
		.cpu = opt.rx_cpu,
		.self_loop = opt.self_loop,
		.xsk_queue = opt.xsk_rx,
		.out = &po,
		.clk = &clk,
		.dp = dp,
		.refs = &refs[1],
		.mc = &mclock,
		.crf_others = opt.crf ? &crf_others : NULL,
		.loop = loops ? &lp[1] : NULL,
		.say = say,
	};
	memcpy(lcfg.channels, lch, sizeof lch);
	lcfg.end_reserved = LOOPBACK_CLUSTERS;
	// The stream-port loopback (loopback.h): what the inputs' maps put on a
	// "Loopback In" goes, LOOPBACK_DELAY_FRAMES later, to the "Loopback Out" of
	// every output port, as their maps send it. One line between the listener
	// and the talker of this process, so it needs both.
	static struct loopback loop;
	bool looped = false;
	if (opt.listener && opt.talker && nt > 0) {
		rc = loopback_init(&loop, (unsigned)((early * 48 + 999999) / 1000000));
		if (rc != 0) {
			say(LOG_ERR, "the loopback's line: %s", strerror(rc));
			return 1;
		}
		loopback_inputs(&loop, lcfg.n_streams);
		looped = true;
		lcfg.loopback = &loop;
		tcfg.taps[tcfg.n_taps++] = &loop.tap;
		say(LOG_INFO, "loopback: the last %u clusters of the STREAM_PORT_INPUT (Loopback In) to the last %u of "
		    "the STREAM_PORT_OUTPUT (Loopback Out), as mapped, %d frames after their presentation time and the "
		    "stream's PTO; silent while unmapped or the input is not locked", LOOPBACK_CLUSTERS, LOOPBACK_CLUSTERS,
		    LOOPBACK_DELAY_FRAMES);
	}
	if (opt.listener && (jack_snk != NULL || jc.snk.want)) {
		// AVB_LOOP_STATS=1 with the loops: the playout's copy out of its ring (loop_prof.h prof_copy)
		if (loops && prof_stats_requested()) {
			(void)prof_copy_attach(&jack);
		}
		rc = playout_start(&jack, &jcfg);
		if (rc != 0) {
			say(LOG_ERR, "the jack's playout: %s; running without the jack", strerror(rc));
			if (jack_snk != NULL) {
				jack_snk->close(jack_snk);
			}
			jack_snk = NULL;
			jack_retry_done(&jc.snk);
		} else {
			lcfg.jack = &jack;
			lcfg.jack_port = opt.jack_port < 0 ? MILAN_DP_LAST_PORT : (unsigned)opt.jack_port;
			lcfg.jack_channels = JACK_CHANNELS;
			char port[16] = "the last";
			if (opt.jack_port >= 0) {
				snprintf(port, sizeof port, "%d", opt.jack_port);
			}
			say(LOG_INFO, "jack on %s: the clusters of STREAM_PORT_INPUT %s past its run of USB channels, as "
			    "mapped; audio leaves it a constant %lld ns after its presentation time, and the codec's filters",
			    opt.jack, port, (long long)jcfg.queue_ns);
		}
	}

	static struct crf_rx crf;
	struct crf_rx_cfg ccfg = {
		.ifname = opt.ifname,
		// the CRF input follows the AAF inputs
		.sink = (unsigned)nl,
		.early_ns = crf_early,
		.interrupt_ns = opt.interrupt_ns,
		// below the listener: it carries no audio
		.rt_priority = below > 1 ? below - 1 : below,
		.cpu = opt.rx_cpu,
		.self_loop = opt.self_loop,
		.clk = &clk,
		.dp = dp,
		.ref = &refs[0],
		.others = &crf_others,
		// -Z: stepped by the listener's loop, no thread of its own
		.loop = loops,
	};
	if (loops && opt.crf) {
		lcfg.crf = &crf;
	}
	bool telemetry = media_telemetry_start(need_src ? &tcfg : NULL, opt.listener ? &lcfg : NULL, &pcfg, loops);
	if (opt.crf) {
		rc = crf_rx_start(&crf, &ccfg);
		if (rc != 0) {
			say(LOG_ERR, "CRF receive thread: %s", strerror(rc));
			return 1;
		}
		say(LOG_INFO, "CRF input (sink %u) on %s", ccfg.sink, opt.ifname);
	}

	if (opt.listener) {
		if (loops && prof_stats_requested()) {
			(void)prof_copy_attach(&po);
		}
		rc = playout_start(&po, &pcfg);
		if (rc == 0) {
			rc = (telemetry ? listener_start_tm : listener_start)(&ls, &lcfg);
		}
		if (rc != 0) {
			say(LOG_ERR, "listener threads: %s", strerror(rc));
			return 1;
		}
		say(LOG_INFO, "listener on %s: %u AAF inputs of %s channels, USB IN pipeline %lld ns, queue %lld ns, "
		    "guard %u frames; audio is presented at the presentation time and reaches the USB host a constant "
		    "%lld ns after it", opt.ifname, lcfg.n_streams, opt.listener_runs ? opt.listener_runs : "all",
		    (long long)pcfg.in_flight_ns, (long long)pcfg.queue_ns, playout_guard(&pcfg),
		    (long long)(pcfg.in_flight_ns + pcfg.queue_ns));
		// a stream whose PDUs arrive with less margin than this is not played
		// (counted LATE_TIMESTAMP): its talker's PTO must cover it plus the path
		say(LOG_INFO, "listener: plays PDUs that arrive %lld ns or more before their presentation time, "
		    "and up to %lld ns before it (-e)", (long long)playout_lead_ns(&pcfg), (long long)early);
	}
	if (need_src) {
		if (loops) {
			// the talker's socket binds after the listener's, whose zero-copy bind restarts the RX channel
			// (rtc_poll_socket_prepare)
			loops_wait_n(&lp[1], 1u, loop_published);
		}
		rc = (telemetry ? talker_start_tm : talker_start)(&tk, &tcfg);
		if (rc != 0) {
			say(LOG_ERR, "talker thread: %s", strerror(rc));
			if (opt.listener) {
				listener_stop(&ls); // before the exit gives its interrupts back (rtc_poll_stop)
			}
			return 1;
		}
		say(LOG_INFO, "talker on %s: %u AAF outputs of %s channels%s, PTO %u ns, fixed delay %u ns, sent %lld ns ahead, "
		    "level %u..%u frames, PHC %d", opt.vlan_ifname, tcfg.n_streams, opt.talker_runs ? opt.talker_runs : "all",
		    opt.crf_out ? ", CRF output" : "", opt.pto_ns, opt.fixed_delay_ns, (long long)opt.lead_ns,
		    opt.level_target, opt.level_max, clk.phc_index);
	}

	// every ring, umem and thread stack is allocated by now: lock them, and what
	// comes later; a lock the limit refuses is a warning, and nothing fails
	if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0) {
		say(LOG_WARNING, "mlockall: %s", strerror(errno));
	}
	static const char *const transports[] = {"packet socket", "AF_XDP copy", "AF_XDP zero-copy"};
	bool told = false;
	static struct milan_media m;
	memset(&m, 0, sizeof m);
	if (media_diagnostics)
		m.diag_start_ns = (uint64_t)milan_mono_ns();
	m.n_talkers = tcfg.n_streams;
	m.n_listeners = opt.listener ? (unsigned)nl : 0u;
	enum media_mode mode = loops ? MEDIA_MODE_LOOPS : MEDIA_MODE_THREADS;
	m.mode = (uint8_t)mode;
	m.mode_why = (uint8_t)why;
	uint32_t pto_said = MEDIA_MODE_PTO_NONE;
	char line[320];
	int level;
	if (opt.rtc_cpu >= 0) {
		// the sockets are bound by now (a bind renumbers the NAPIs); a start that fails leaves the interrupts
		struct rtc_poll_cfg rc_cfg = {.ifname = opt.ifname, .cpu = opt.rtc_cpu, .hk_cpu = 0,
					      .xsk_tx = opt.xsk_tx, .xsk_rx = opt.xsk_rx,
					      .class_a_only = opt.rtc_class_a, .log = say};
		(void)rtc_poll_start(&rc_cfg);
	}
	if (loops) {
		if (!loops_start(lp, opt.crf, need_src ? &tk : NULL)) {
			then = START_WITHOUT_LOOPS;
		}
	}
	if (then == STAY_STOPPED) {
		media_mode_line(line, sizeof line, mode, why, &level);
		say(level, "%s", line);
	}
	for (unsigned tick = 0; !stop_requested && then == STAY_STOPPED; ++tick) {
		struct timespec ts = {0, 100000000};
		nanosleep(&ts, NULL);
		// flexptpd's count of the PHC's steps, from its new block if it
		// restarted. A step it has finished since the last measurement is
		// measured now, not at the second's end: the talker has set tu since
		// the slot it came in, and the time model takes it within a tick
		gptp_time_watch_follow(&clk);
		if ((opt.rtc_cpu >= 0 || loops) && !rtc_poll_tick()) {
			then = START_AGAIN;
		}
		// what keeps the streams from running as configured: media.h MEDIA_FAULT_*. Socket mode: the talker's
		// streams follow each check of its fallback NAPI thread (fallback_placed)
		bool napi_held = need_src && loops && !rtc_poll_fallback_placed();
		m.faults = (uint8_t)((napi_held ? MEDIA_FAULT_NAPI : 0u) |
				     (need_src && atomic_load(&tk.xsk_failed) ? MEDIA_FAULT_TALKER_XSK : 0u) |
				     (opt.listener && atomic_load(&ls.xsk_failed) ? MEDIA_FAULT_LISTENER_XSK : 0u));
		bool second = tick % 10u == 9u;
		if (second || gptp_time_step_due(&clk)) {
			uint32_t jumps = gptp_time_jumps(&clk);
			gptp_time_calibrate(&clk);
			if (gptp_time_jumps(&clk) != jumps) {
				// how far the model was off: the step, less or more what the clock had drifted from it
				say(LOG_NOTICE, "gPTP time stepped: %+lld ns from the time model", (long long)clk.residual_ns);
			}
		}
		// the link renegotiated at another rate: the pace follows
		if (second && need_src && opt.pace_ns < 0 && pace_from_link(&pace)) {
			talker_set_pace(&tk, pace);
		}
		if (need_src) {
			talker_report(&tk, &m);
		}
		// the outputs' offsets in use, the start-up's (-o) or a controller's (SET_STREAM_INFO)
		uint32_t pto_min = media_mode_pto_min(&m, opt.crf_out);
		m.pto_short = media_mode_pto_short(mode, pto_min) ? 1u : 0u;
		if (media_mode_pto_line(line, sizeof line, mode, pto_min, &pto_said, &level)) {
			say(level, "%s", line);
		}
		if (opt.listener) {
			listener_report(&ls, m.listener);
			playout_report(&po, &m.playout);
		}
		if (opt.crf) {
			crf_rx_report(&crf, &m.crf);
			static unsigned last_handoff_drops;
			unsigned drops = atomic_load_explicit(&crf_others.dropped, memory_order_relaxed);
			if (drops != last_handoff_drops) {
				say(LOG_ERR, "CRF shared-flow handoff dropped %u PDUs (total)", drops);
				last_handoff_drops = drops;
			}
		}
		// an input whose receive socket could not be set up counts nothing, and
		// reports none of its counters valid; said once, the rest runs on
		const char *step;
		int err;
		if (opt.listener && rxsock_failed(&ls.rx, &step, &err)) {
			// the AAF inputs share one receive socket: none of them is received
			for (int i = 0; i < nl; ++i) {
				say(LOG_ERR, "listener on %s: %s: %s; STREAM_INPUT %d is not received, none of its counters valid",
				    opt.ifname, step, strerror(err), i);
			}
		}
		if (opt.crf && rxsock_failed(&crf.rx, &step, &err)) {
			say(LOG_ERR, "CRF input on %s: %s: %s; STREAM_INPUT %u is not received, none of its counters valid",
			    opt.ifname, step, strerror(err), ccfg.sink);
		}
		// the inputs route by the published dynamic maps (listener.c routes), and
		// the outputs send by theirs (talker.c routes_of)
		m.maps_supported = opt.listener ? 1u : 0u;
		m.map_seq = opt.listener ? atomic_load(&ls.map_seq) : 0u;
		m.talker_maps_supported = opt.talker ? 1u : 0u;
		m.gptp_rate_ppb = (int64_t)((gptp_time_rate(&clk) - 1.0) * 1e9);
		m.gptp_residual_ns = clk.residual_ns;
		m.gptp_calibrated = clk.calibrated;
		follow_clock_source(&mclock, dp, refs, opt.crf, opt.listener ? (unsigned)nl : 0u, gptp_now(&clk));
		if (telemetry) {
			media_tm_roll(&(struct mtm_tick){.now = milan_mono_ns(), .gptp_now = gptp_now(&clk), .clock = &mclock,
							 .talker_loop = loops ? &lp[0] : NULL, .listener_loop = loops ? &lp[1] : NULL});
		}
		m.clock.source = mclock.source;
		// CLOCK_DOMAIN 0's lock (aecp_far.c): an AAF clock source lost is still
		// locked while the timeline holds over for it (MEDIA_CLOCK_HOLDOVER_NS),
		// as Milan v1.2 5.3.11.2 leaves "locked" to the manufacturer and Annex
		// B.1 recommends that holdover; unlocked once it expires. mclock.locked
		// itself stays the reference's (the listener's synchronized() reads it)
		bool held = mclock.following && mclock.lost && mclock.ref_source == mclock.source &&
			    mclock.source >= MEDIA_CLOCK_AAF0;
		m.clock.locked = mclock.locked || held;
		m.clock.rate_ppb = media_clock_rate_ppb(&mclock);
		m.clock.restarts = mclock.restarts;
		// Start of the read interval: consumers can prove an after-event bracket.
		m.diag_snapshot_ns = (uint64_t)milan_mono_ns();
		if (media_diagnostics) {
			for (unsigned p = 0; p < MILAN_MEDIA_DIAG_PATHS; ++p)
				for (unsigned k = 0; k < MEDIA_DIAG_KINDS; ++k)
					m.diag[p][k] = media_diag_read(p, k);
		}
		milan_media_begin(media);
		uint32_t hdr[4];
		memcpy(hdr, media, sizeof hdr);
		memcpy((uint8_t *)media + sizeof hdr, (const uint8_t *)&m + sizeof hdr, sizeof m - sizeof hdr);
		milan_media_end(media);
		if (!told && tick == 20u) {
			told = true;
			if (m.n_talkers > 0) {
				say(LOG_INFO, "talker transport: %s%s", transports[m.talker[0].transport % 3u],
				    m.talker[0].huge ? ", umem in 2 MiB pages" : "");
			}
			if (m.n_listeners > 0) {
				say(LOG_INFO, "listener transport: %s%s", transports[m.listener[0].transport % 3u],
				    m.listener[0].huge ? ", umem in 2 MiB pages" : "");
			}
		}
		if (dump_requested) {
			dump_requested = 0;
			if (media_diagnostics)
				media_trace_request();
			report(&m, &clk);
		}
		if (tick % 100u == 99u) {
			loop_report();
			copy_report("playout", &po);
			copy_report("jack", &jack);
		}
		// the codec, each direction tried again until it is attached (jack_retry.h)
		if (jc.snk.want) {
			jack_try_snk(&jc, lcfg.jack, &jack_snk);
		}
		if (mic != NULL) {
			jack_try_mic(&jc, mic);
		}
		if (opt.listener) {
			static struct deferred_report usb;
			deferred_report("USB playout", &po, &usb, tick);
		}
		if (lcfg.jack != NULL && playout_has_sink(&jack)) {
			static struct deferred_report jack_deferred;
			jack_report(&jack, tick % 100u == 99u);
			jack_latency_report(&jack, tick);
			deferred_report("jack", &jack, &jack_deferred, tick);
		}
		if (mic != NULL && jack_in_attached(mic)) {
			mic_report(mic, tick % 100u == 99u);
		}
		if (looped) {
			loop_line_report(&loop, tick % 100u == 99u);
		}
	}
	loop_report();
	if (loops) {
		rtc_poll_stopping();
	} else if (opt.rtc_cpu >= 0) {
		rtc_poll_stop(); // -Y: it polls on a thread of its own, which this stops first
	}
	// both asked before either is joined: the close of the talker's AF_XDP socket waits for an RCU grace period, and no
	// listener is to spin on through it
	if (need_src) {
		atomic_store(&tk.stop, true);
	}
	if (opt.listener) {
		atomic_store(&ls.stop, true);
	}
	if (need_src && opt.pace_ns < 0 && !opt.link_mbps) {
		atomic_store(&link_stop, true);
		pthread_join(link_thread, NULL);
	}
	if (need_src) {
		talker_stop(&tk);
		talker_report(&tk, &m);
	}
	if (opt.listener) {
		listener_stop(&ls);
	}
	if (loops) {
		rtc_poll_stop(); // both loops have stopped, their sockets are closed
	}
	if (opt.listener) {
		listener_report(&ls, m.listener);
		playout_stop(&po);
		playout_report(&po, &m.playout);
	}
	if (telemetry) {
		// both threads have stopped: their last records
		media_tm_roll(&(struct mtm_tick){.now = milan_mono_ns(), .gptp_now = gptp_now(&clk), .clock = &mclock,
						 .talker_loop = loops ? &lp[0] : NULL, .listener_loop = loops ? &lp[1] : NULL});
	}
	if (opt.rtc_cpu >= 0 || loops) {
		// both loops have stopped: with their stats, each one's last bank, records and end line
		uint64_t late[MILAN_MEDIA_MAX_AAF];
		for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i) {
			late[i] = m.listener[i].late_timestamp;
		}
		rtc_poll_end(opt.listener ? late : NULL, MILAN_MEDIA_MAX_AAF);
	}
	if (looped) {
		// both of its threads have stopped
		loop_line_report(&loop, true);
		loopback_close(&loop);
	}
	if (lcfg.jack != NULL) {
		playout_stop(&jack);
		jack_report(&jack, true);
	}
	if (opt.crf) {
		crf_rx_stop(&crf);
		crf_rx_report(&crf, &m.crf);
	}
	report(&m, &clk);
	if (media_diagnostics)
		media_trace_stop();
	if (src != NULL) {
		src->close(src);
	}
	if (snk != NULL) {
		snk->close(snk);
	}
	if (jack_snk != NULL) {
		jack_snk->close(jack_snk);
	}
	if (mic != NULL && jack_in_attached(mic)) {
		mic_report(mic, true);
	}
	jack_in_close(mic);
	gptp_time_close(&clk);
	return 0;
}

// The last thread gives the process's memory back, 29 MB of it. At a stop CPU 0 is full while the streams still come in,
// and there that took up to 9 s. The talker's loop has left its CPU by then. One that may not go there ends where it is
static void end_on_talker_cpu(void)
{
	cpu_set_t cpu;
	if (opt.cpu < 0) {
		return;
	}
	CPU_ZERO(&cpu);
	CPU_SET(opt.cpu, &cpu);
	(void)sched_setaffinity(0, sizeof cpu, &cpu);
}

int main(int argc, char **argv)
{
	sigemptyset(&stop_signals);
	sigaddset(&stop_signals, SIGTERM);
	sigaddset(&stop_signals, SIGINT);
	int rc = run(argc, argv);
	if (then != STAY_STOPPED && !stop_requested) {
		return start_again(argv);       // on every CPU it may use: the next start takes this one's over
	}
	end_on_talker_cpu();
	return rc;
}
