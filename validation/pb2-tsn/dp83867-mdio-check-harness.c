// SPDX-License-Identifier: Apache-2.0
// A DP83867's status reads with missed and failed MDIO reads (ethcap-patches/0048 to 0050), compiled on the host
// by test-dp83867-mdio-check.py, once with the patched driver and once with the driver without them ("before").
// dp83867-mdio-extracted.inc holds, unchanged from a kernel tree: the driver's defines, private struct and
// read_status path; phylib's genphy_update_link, genphy_read_status, genphy_read_status_fixed,
// genphy_read_master_slave and genphy_read_lpa; and the state machine that reports the link to the MAC:
// phy_check_link_status, phy_process_error, phy_error_precise and _phy_state_machine.
//
// The model (IEEE 802.3 22.2.4, DP83867 datasheet SNLS484J tables 8-1, 8-2, 8-16): BMCR 0x1140 (autonegotiation)
// or a forced speed; BMSR's link bit latches low until read; autonegotiation complete while the link is up; PHYSTS
// speed, duplex and link; CTRL1000, STAT1000 and LPA of a 1000BASE-T link partner. A fault replaces the nth read of
// a register within one poll by a value or an error, so a read added in one driver moves no other fault. A read the
// PHY does not answer returns 0xffff (mdio-bitbang) and reaches nothing in the PHY, unless it is "consumed": the PHY
// did the read (its latch updates) and the host missed the answer. The link can change between polls, or at a read
// within a poll. A poll is one run of _phy_state_machine, and of the error work it triggers; the MAC is told the
// link through phy_link_up and phy_link_down (phylink). The MAC counts good frames received (ethtool
// get_eth_mac_stats, 32 bits): with traffic on, 2000 while the driver sleeps (0050's 250 ms) with the wire up, at any
// speed (a MAC that would count frames of a new duplex). Link changes and BMSR readers can be put in that sleep; a
// driver that does not sleep meets them at the end of the poll.
//
// Each poll prints one line: "T|variant|mode|scenario|tag|step|field=value|...". Every scenario is also run in mode
// "clean", without the faults and link changes marked repairable: the BMCR read 0048 reads again, the BMSR reading
// 0049 reads again or 0050 does not use. The test compares the lines: every scenario is the same with and without the
// patches, except those tagged "repaired" (0048), "debounced" (0049) and "vetoed" (0050), which with the patches are
// the clean scenario. Scenarios tagged "new mode" are the same, and end with the MAC at the speed and duplex the link
// came back at.
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef unsigned long long u64;
#define BIT(n) (1UL << (n))
#define GENMASK(h, l) (((~0UL) << (l)) & (~0UL >> (8 * sizeof(long) - 1 - (h))))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define EXPORT_SYMBOL(s)
#define fallthrough __attribute__((fallthrough))
#define MII_BMCR 0x00
#define MII_BMSR 0x01
#define MII_LPA 0x05
#define MII_CTRL1000 0x09
#define MII_STAT1000 0x0a
#define MII_PHYSID2 0x03
#define PHYSTS 0x11
#define BMCR_SPEED1000 0x0040
#define BMCR_FULLDPLX 0x0100
#define BMCR_ANRESTART 0x0200
#define BMCR_ANENABLE 0x1000
#define BMCR_SPEED100 0x2000
#define BMSR_LSTATUS 0x0004
#define BMSR_ANEGCOMPLETE 0x0020
#define CTL1000_PREFER_MASTER 0x0400
#define CTL1000_AS_MASTER 0x0800
#define CTL1000_ENABLE_MASTER 0x1000
#define LPA_1000MSRES 0x4000
#define LPA_1000MSFAIL 0x8000
#define AUTONEG_DISABLE 0
#define AUTONEG_ENABLE 1
#define PHY_POLL -1
#define SPEED_UNKNOWN -1
#define SPEED_10 10
#define SPEED_100 100
#define SPEED_1000 1000
#define DUPLEX_HALF 0
#define DUPLEX_FULL 1
#define DUPLEX_UNKNOWN 0xff
#define ETH_TP_MDI_INVALID 0
#define ETH_TP_MDI 1
#define ETH_TP_MDI_X 2
enum {
	MASTER_SLAVE_CFG_UNSUPPORTED, MASTER_SLAVE_CFG_UNKNOWN, MASTER_SLAVE_CFG_MASTER_PREFERRED,
	MASTER_SLAVE_CFG_SLAVE_PREFERRED, MASTER_SLAVE_CFG_MASTER_FORCE, MASTER_SLAVE_CFG_SLAVE_FORCE,
};
enum {
	MASTER_SLAVE_STATE_UNSUPPORTED, MASTER_SLAVE_STATE_UNKNOWN, MASTER_SLAVE_STATE_MASTER,
	MASTER_SLAVE_STATE_SLAVE, MASTER_SLAVE_STATE_ERR,
};

struct device { int unused; };
struct mdio_device { struct device dev; };
struct net_device;
enum ethtool_mac_stats_src { ETHTOOL_MAC_STATS_SRC_AGGREGATE, ETHTOOL_MAC_STATS_SRC_EMAC, ETHTOOL_MAC_STATS_SRC_PMAC };
#define ETHTOOL_STAT_NOT_SET (~0ULL)
struct ethtool_eth_mac_stats {
	enum ethtool_mac_stats_src src;
	union {
		struct { u64 FramesTransmittedOK, FramesReceivedOK, OctetsReceivedOK; };
		struct { u64 FramesTransmittedOK, FramesReceivedOK, OctetsReceivedOK; } stats;
	};
};
struct ethtool_ops {
	int (*begin)(struct net_device *d);
	void (*complete)(struct net_device *d);
	void (*get_eth_mac_stats)(struct net_device *d, struct ethtool_eth_mac_stats *s);
};
struct net_device { const struct ethtool_ops *ethtool_ops; };
static inline void ethtool_stats_init(u64 *stats, unsigned int n)
{
	while (n--) {
		stats[n] = ETHTOOL_STAT_NOT_SET;
	}
}
#define netif_device_present(d) ((void)(d), 1)
struct ethtool_stats { u32 n_stats; };
struct phy_device;
struct phy_driver { int (*cable_test_get_status)(struct phy_device *p, bool *finished); };
#include "dp83867-mdio-states.inc"     // enum phy_state, from include/linux/phy.h
struct phy_device {
	void *priv;
	int irq;
	struct mdio_device mdio;
	struct net_device *attached_dev;
	const struct phy_driver *drv;
	enum phy_state state;
	int lock;
	int link, autoneg, autoneg_complete, is_gigabit_capable, loopback_enabled;
	int speed, duplex, pause, asym_pause, mdix;
	int master_slave_get, master_slave_state;
	int lp_advertising;
	u32 phy_id;
	bool eee_active, enable_tx_lpi;
	struct { bool tx_lpi_enabled; } eee_cfg;
};

// ---- the model -------------------------------------------------------------------------------------------------
static bool wire_up = true;             // the link as the PHY has it now
static bool latched_down;               // BMSR's link bit latched low since its last read
static int wire_speed = SPEED_1000;
static int wire_duplex = DUPLEX_FULL;   // autonegotiated duplex (PHYSTS bit 13)
static bool forced;                     // BMCR: autonegotiation off, wire_speed full duplex
static int reads[32];                   // reads of each register in this poll
static int cur_poll;
static bool clean;                      // mode "clean": repairable faults are not injected
static bool traffic;                    // frames on the wire while it is up
static u32 mac_frames;                  // the MAC's good frames received
static int waited;                      // ms the driver slept in this poll
static bool has_reset;                  // the device tree gives the PHY a reset line (the cap; not the SK)
static bool wedged;                     // the PHY answers no MDIO read: each reads as the released bus, 0xffff
static int wedge_clears;                // a reset pulse ends the wedge after this many polls (0: at once; -1: never)
static int wedge_left;                  // polls left until the wedge ends, after a pulse
static int relink_at;                   // the poll the link is back at, after a reset or an autonegotiation restart
static int pulses, inits, anegs, restarts, init_fails, setup_calls;
static bool configured;                 // set up as at attach; a reset pulse puts the PHY back on its reset values
static int phy_id2;                     // the silicon's PHYIDR2
static int relapse_polls;               // after a pulse, the PHY answers one read, then is silent this many polls
static int relapse_reads;
static int rewedge_after;               // after each set-up, the PHY is silent again this many polls later (0: no)
static int rewedge_at;
static int step_ms;                     // time from one poll to the next (phylib: 1000; ethtool -r: 0)
#define HZ 250
static unsigned long jiffies = (unsigned long)(-300 * HZ);    // as the kernel starts it: wraps 5 minutes in
static enum { MAC_COUNTS, MAC_NO_COUNT, MAC_BEGIN_FAILS, MAC_DETACHED } mac_kind;
static struct window_event {
	int poll;
	bool reader;                        // a BMSR read by another reader; or the link changes
	bool up;
	int speed;
} window[4];
static unsigned n_window;
static bool window_done;
static struct fault {
	int poll, reg, nth, value;
	bool consumed;                      // the PHY did the read: its latch updates
	int wire_up, wire_speed;            // or, with value -1000: the link changes at this read
} faults[16];
static unsigned n_faults;

static void add(struct fault f)
{
	assert(n_faults < ARRAY_SIZE(faults));
	f.poll = cur_poll + 1;
	faults[n_faults++] = f;
}

// at the next poll, the nth read of reg returns value (0xffff: a missed read, -EIO: an error)
static void inject(int reg, int nth, int value) { add((struct fault){.reg = reg, .nth = nth, .value = value}); }
// the same, a read 0048 or 0049 reads again: left out in mode "clean"
static void inject_r(int reg, int nth, int value)
{
	if (!clean) {
		inject(reg, nth, value);
	}
}
static void inject_consumed(int reg, int nth) { add((struct fault){.reg = reg, .nth = nth, .value = 0xffff, .consumed = true}); }
// a read the PHY did, its value taken with one bit wrong
static void inject_consumed_as(int reg, int nth, int value)
{
	add((struct fault){.reg = reg, .nth = nth, .value = value, .consumed = true});
}

static void wire(bool up, int speed)
{
	if (!up) {
		latched_down = true;
	}
	wire_up = up;
	wire_speed = speed;
}
// the same, left out in mode "clean"
static void wire_r(bool up, int speed)
{
	if (!clean) {
		wire(up, speed);
	}
}

// at the next poll, the link changes just before the nth read of reg
static void wire_at(int reg, int nth, bool up, int speed)
{
	add((struct fault){.reg = reg, .nth = nth, .value = -1000, .wire_up = up, .wire_speed = speed});
}

static int bmsr_now(void)
{
	int v = 0x7949;
	if (wire_up && !latched_down) {
		v |= BMSR_LSTATUS;
	}
	if (wire_up && !forced) {
		v |= BMSR_ANEGCOMPLETE;
	}
	latched_down = !wire_up;
	return v;
}

// a BMSR read between two polls by another reader (an MII ioctl, a register dump): it takes the latch
static void bmsr_reader(void) { (void)bmsr_now(); }

// at the next poll, while the driver sleeps (or after the poll), the link changes, or another reader reads BMSR
static void in_window_wire(bool up, int speed)
{
	assert(n_window < ARRAY_SIZE(window));
	window[n_window++] = (struct window_event){.poll = cur_poll + 1, .up = up, .speed = speed};
}
static void in_window_reader(void)
{
	assert(n_window < ARRAY_SIZE(window));
	window[n_window++] = (struct window_event){.poll = cur_poll + 1, .reader = true};
}
static void window_events(void)
{
	if (window_done) {
		return;
	}
	window_done = true;
	for (unsigned k = 0; k < n_window; ++k) {
		if (window[k].poll != cur_poll) {
			continue;
		}
		if (window[k].reader) {
			bmsr_reader();
		} else {
			wire(window[k].up, window[k].speed);
		}
	}
}

static void msleep(unsigned ms)
{
	waited += ms;
	window_events();
	if (traffic && wire_up) {
		mac_frames += 2000;
	}
}

// the MAC's ethtool operations (am65-cpsw: the port's rx_good_frames, read as is)
static int mac_begin(struct net_device *d) { (void)d; return mac_kind == MAC_BEGIN_FAILS ? -EIO : 0; }
static void mac_complete(struct net_device *d) { (void)d; }
static void mac_get_eth_mac_stats(struct net_device *d, struct ethtool_eth_mac_stats *s)
{
	(void)d;
	if (s->src == ETHTOOL_MAC_STATS_SRC_AGGREGATE) {
		s->FramesReceivedOK = mac_frames;
	}
}
static const struct ethtool_ops mac_ops = {
	.begin = mac_begin, .complete = mac_complete, .get_eth_mac_stats = mac_get_eth_mac_stats,
};
static const struct ethtool_ops mac_ops_no_count = { .begin = mac_begin, .complete = mac_complete };
static struct net_device mac;

static int phy_read_model(struct phy_device *p, u32 r)
{
	(void)p;
	reads[r]++;
	if (wedged) {
		return 0xffff;
	}
	for (unsigned k = 0; k < n_faults; ++k) {
		struct fault *f = &faults[k];
		if (f->poll != cur_poll || f->reg != (int)r || f->nth != reads[r]) {
			continue;
		}
		if (f->value == -1000) {
			wire(f->wire_up, f->wire_speed);
			continue;
		}
		if (f->consumed && r == MII_BMSR) {
			bmsr_now();
		}
		return f->value;
	}
	switch (r) {
	case MII_BMCR:
		if (forced) {
			return BMCR_FULLDPLX | (wire_speed == SPEED_1000 ? BMCR_SPEED1000 : wire_speed == SPEED_100 ? BMCR_SPEED100 : 0);
		}
		return 0x1140;
	case MII_BMSR:
		return bmsr_now();
	case MII_CTRL1000:
		return 0x0300;
	case MII_STAT1000:
		return wire_up && !forced ? 0x3c00 : 0;
	case MII_PHYSID2:
		return phy_id2;
	case MII_LPA:
		return wire_up && !forced ? 0xc1e1 : 0;
	case PHYSTS:
		if (!wire_up) {
			return 0x0002;
		}
		return (wire_speed == SPEED_1000 ? 0x8000 : wire_speed == SPEED_100 ? 0x4000 : 0) |
		       (wire_duplex == DUPLEX_FULL ? 0x2000 : 0) | 0x0f02;
	default:
		return 0;
	}
}

static int phy_read(struct phy_device *p, u32 r)
{
	int v = phy_read_model(p, r);

	if (relapse_reads && !--relapse_reads) {
		wedged = true;
		wedge_left = relapse_polls;
	}
	return v;
}

static bool phy_polling_mode(struct phy_device *p) { return p->irq == PHY_POLL; }
static void phy_resolve_aneg_linkmode(struct phy_device *p) { p->speed = wire_speed; p->duplex = wire_duplex; }
#define mii_stat1000_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define mii_lpa_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define linkmode_zero(adv) ((void)(adv))
static int warnings;
#define phydev_err(p, ...) ((void)(p))
// a stand-in clock: each read of it 25 us later
static u64 fake_ns;
static u64 ktime_get_ns(void) { return fake_ns += 25000; }
#define dev_warn_ratelimited(d, ...) ((void)(d), ++warnings, fprintf(stderr, __VA_ARGS__))

// the MAC side and the state machine's work
static int carrier, mac_speed, mac_duplex, ups, downs, error_rc, queued, retrigger;
#define lockdep_assert_held(l) ((void)(l))
#define mutex_is_locked(l) 1
#define phy_read_status(p) dp83867_read_status(p)
#define phy_check_downshift(p) ((void)(p))
#define genphy_c45_eee_is_active(p, x) 0
#define phy_link_up(p) (ups++, carrier = 1, mac_speed = (p)->speed, mac_duplex = (p)->duplex)
#define phy_link_down(p) (downs++, carrier = 0)
#define phy_trigger_machine(p) (retrigger = 1)
#define WARN(c, fmt, fn, rc) (error_rc = (rc))
#define phy_update_stats(p) 0
#define phy_abort_cable_test(p) ((void)(p))
#define ethnl_cable_test_finished(p) ((void)(p))
#define netif_testing_off(d) ((void)(d))
#define phy_process_state_change(p, s) ((void)(p), (void)(s))
#define phy_get_next_update_time(p) 0
#define phy_queue_state_machine(p, t) (queued = 1)
static int _phy_start_aneg(struct phy_device *p) { (void)p; return 0; }

// the reset line and the set-up after it (0053)
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define jiffies_to_msecs(j) ((unsigned int)((j) * 1000 / HZ))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define phydev_warn(p, ...) ((void)(p), ++warnings, fprintf(stderr, __VA_ARGS__))
static bool phy_device_has_reset(struct phy_device *p) { (void)p; return has_reset; }
// the link restarts: down, back 3 polls later (autonegotiation of a 1000BASE-T link)
static void relink(void)
{
	wire_up = false;
	latched_down = true;
	relink_at = cur_poll + 3;
}
static void phy_device_reset(struct phy_device *p, int value)
{
	(void)p;
	assert(has_reset);
	if (!value) {
		return;
	}
	pulses++;
	configured = false;
	relink();
	if (wedged && wedge_clears >= 0) {
		wedge_left = wedge_clears;
		wedged = wedge_left > 0;
		if (!wedged && relapse_polls) {
			relapse_reads = 1;
		}
	}
}
static int phy_init_hw(struct phy_device *p);   // after the driver: it clears the driver's wedge state
static int phy_config_aneg(struct phy_device *p) { (void)p; assert(inits); anegs++; return 0; }
static int genphy_restart_aneg(struct phy_device *p) { (void)p; assert(anegs); restarts++; relink(); return 0; }
static bool phy_interface_is_rgmii(struct phy_device *p) { (void)p; return true; }
// RGMIIDCTL: the cap's delays (RX 1.75 ns, TX 2.00 ns) once set up, the reset value (2.00 ns both) before
static int phy_read_mmd(struct phy_device *p, int devad, u32 r)
{
	(void)p;
	assert(devad == 0x1f && r == 0x0086);
	return wedged ? 0xffff : configured ? 0x0076 : 0x0077;
}

#include "dp83867-mdio-extracted.inc"

static struct dp83867_private priv;

// phylib's attach path: soft reset, then config_init, which clears the wedge state; its writes reach an answering PHY
// only. setup_calls counts the calls, inits those that returned 0.
static int phy_init_hw(struct phy_device *p)
{
	(void)p;
	setup_calls++;
	if (init_fails > 0) {
		init_fails--;
		return -EIO;
	}
#ifdef HAVE_WEDGE
	priv.wedge_polls = 0;
	priv.wedge_setup_pending = false;
#endif
	if (!wedged) {
		configured = true;
		if (rewedge_after) {
			rewedge_at = cur_poll + rewedge_after;
		}
	}
	inits++;
	return 0;
}

#ifndef HAVE_STATS
static void dp83867_get_stats(struct phy_device *p, struct ethtool_stats *s, u64 *data)
{
	(void)p;
	(void)s;
	memset(data, 0, 12 * sizeof(*data));
}
#endif

#ifdef VARIANT_BEFORE
#define VARIANT "before"
#else
#define VARIANT "patched"
#endif

// ---- the scenarios ---------------------------------------------------------------------------------------------
static struct phy_device phy;
static const char *scenario, *tag;

// a PHY with the link up and reported, polled (irq PHY_POLL) or interrupt-driven (irq > 0)
static void start(int irq, bool force, int speed)
{
	memset(&priv, 0, sizeof priv);
	priv.rx_id_delay = 6;
	priv.tx_id_delay = 7;
	memset(&phy, 0, sizeof phy);
	phy.priv = &priv;
	phy.phy_id = 0x2000a231;
	phy.irq = irq;
	mac.ethtool_ops = mac_kind == MAC_NO_COUNT ? &mac_ops_no_count : &mac_ops;
	phy.attached_dev = mac_kind == MAC_DETACHED ? NULL : &mac;
	n_window = 0;
	phy.autoneg = force ? AUTONEG_DISABLE : AUTONEG_ENABLE;
	phy.is_gigabit_capable = 1;
	forced = force;
	n_faults = 0;
	cur_poll = 0;
	wire_up = true;
	latched_down = false;
	wire_speed = speed;
	wire_duplex = DUPLEX_FULL;
	has_reset = true;
	wedged = false;
	wedge_clears = 0;
	wedge_left = 0;
	relink_at = 0;
	pulses = inits = anegs = restarts = init_fails = setup_calls = 0;
	configured = true;
	phy_id2 = 0xa231;
	relapse_polls = relapse_reads = rewedge_after = rewedge_at = 0;
	step_ms = 1000;
	phy.state = PHY_NOLINK;
	error_rc = 0;
	ups = downs = 0;
	enum phy_state_work w = _phy_state_machine(&phy);
	assert(w == PHY_STATE_WORK_NONE && phy.state == PHY_RUNNING && carrier && ups == 1 && mac_speed == speed);
	ups = downs = warnings = 0;
}

// one poll, and the error work it triggers
static void poll_once(void)
{
	memset(reads, 0, sizeof reads);
	cur_poll++;
	jiffies += step_ms * HZ / 1000;
	if (rewedge_at && cur_poll == rewedge_at) {
		wedged = true;
		rewedge_at = 0;
	}
	if (wedge_left > 0 && --wedge_left == 0) {
		wedged = false;
	}
	if (relink_at && cur_poll == relink_at) {
		wire_up = true;
		relink_at = 0;
	}
	queued = retrigger = 0;
	waited = 0;
	window_done = false;
	enum phy_state_work w = _phy_state_machine(&phy);
	if (retrigger) {
		queued = 0;
		w = _phy_state_machine(&phy);   // PHY_ERROR: the link down to the MAC, then suspend
		assert(w == PHY_STATE_WORK_SUSPEND);
	}
	window_events();
}

// one poll, then its line
static void step(const char *label)
{
	poll_once();
	u64 st[12] = {0};
	dp83867_get_stats(&phy, NULL, st);
	printf("T|%s|%s|%s|%s|%s|link=%d|downs=%d|ups=%d|carrier=%d|mac=%d|speed=%d|duplex=%d|state=%d|polling=%d"
	       "|err=%d|r_physts=%d|r_bmcr=%d|r_bmsr=%d|r_ctrl1000=%d|r_stat1000=%d|r_lpa=%d|seen=%llu|repaired=%llu"
	       "|logs=%d|debounced=%llu|vetoed=%llu|wait=%d|r_physid2=%d|checks=%llu|late=%llu|early=%llu|no_answer=%llu"
	       "|other=%llu|read_ns_min=%llu|mac_duplex=%d|resets=%llu|pulses=%d|inits=%d|restarts=%d|wedged=%d|configured=%d|setups=%d\n", VARIANT, clean ? "clean" : "faults", scenario, tag, label,
	       phy.link, downs, ups, carrier,
	       mac_speed, phy.speed, phy.duplex, phy.state, queued, error_rc, reads[PHYSTS], reads[MII_BMCR],
	       reads[MII_BMSR], reads[MII_CTRL1000], reads[MII_STAT1000], reads[MII_LPA], st[0], st[1], warnings,
	       st[2], st[3], waited, reads[MII_PHYSID2], st[4], st[5], st[6], st[7], st[8], st[9], mac_duplex,
	       st[11], pulses, inits, restarts, wedged, configured, setup_calls);
}

#define SAME(name) scenario = name, tag = "same"
#define REPAIRED(name) scenario = name, tag = "repaired"
#define NEW_MODE(name) scenario = name, tag = "new mode"
#define DEBOUNCED(name) scenario = name, tag = "debounced"
#define VETOED(name) scenario = name, tag = "vetoed"
#define RESET(name) scenario = name, tag = "reset"
static void up(void) { start(PHY_POLL, false, SPEED_1000); }
static void down_poll(void) { up(); wire(false, SPEED_1000); step("link fails"); }

static void scenarios(void)
{
	// ---- the one case 0048 changes: a polled, autonegotiated link that is up, BMCR read with a reserved bit and
	// the restart bit set, read again valid, then BMSR up
	REPAIRED("BMCR 0xffff once");
	up(); inject_r(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	REPAIRED("BMCR 0xffff at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMCR, 1, 0xffff); step("poll"); } step("next poll");
	REPAIRED("BMCR 0x2281 (0x1140 sampled a bit late)");
	up(); inject_r(MII_BMCR, 1, 0x2281); step("poll");
	REPAIRED("BMCR 0xffff and PHYSTS 0xffff in one poll");
	up(); inject_r(MII_BMCR, 1, 0xffff); inject(PHYSTS, 1, 0xffff); step("poll"); step("next poll");
	REPAIRED("BMCR 0xffff, STAT1000 0xffff at the next poll");
	up(); inject_r(MII_BMCR, 1, 0xffff); step("poll"); inject(MII_STAT1000, 1, 0xffff); inject(MII_STAT1000, 2, 0xffff);
	step("next poll");
	REPAIRED("BMCR 0xffff on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMCR, 1, 0xffff); step("poll");
	REPAIRED("drop over, same speed, BMSR read between polls, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); bmsr_reader(); inject_r(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll");

	// ---- the link back at another speed between two polls: phylib gives the MAC the new speed only at a link up,
	// so a BMCR read again valid with BMSR up is not used when PHYSTS shows the new speed
	NEW_MODE("back at 100, BMSR read between polls, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); bmsr_reader(); inject(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll"); step("second poll");
	NEW_MODE("back at 100, BMSR latch consumed read up, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff);
	inject_consumed_as(MII_BMSR, 1, 0x796d); step("poll"); step("next poll"); step("second poll");
	NEW_MODE("back at 100, BMCR 0xffff, latch low");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	step("second poll");
	NEW_MODE("BMSR missed at a drop and at 100, then BMCR 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 1, 0xffff); step("link fails, BMSR 0xffff");
	wire(true, SPEED_100); inject_consumed(MII_BMSR, 1); step("back at 100, BMSR 0xffff, latch consumed");
	inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll"); step("second poll");
	NEW_MODE("back at 100 half duplex, BMSR read between polls, BMCR 0xffff");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); wire(true, SPEED_100); wire_duplex = DUPLEX_HALF;
	bmsr_reader(); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll"); step("second poll");
	// a PHYSTS value without the resolved bit (11) names no mode: its speed bits do not stop the repair
	REPAIRED("BMCR 0xffff, PHYSTS unresolved with 100 Mb/s speed bits");
	up(); inject_r(MII_BMCR, 1, 0xffff); inject(PHYSTS, 1, 0x6702); step("poll"); step("next poll");
	// phylib misses this one with or without 0048: no read shows the link down
	SAME("back at 100, BMSR read between polls");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); bmsr_reader(); step("poll"); step("next poll");

	// ---- the BMCR read again, but the first value used: the same as before
	SAME("BMCR 0xffff, read again 0xffff");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0xffff); step("poll"); step("next poll");
	SAME("BMCR 0xffff twice, at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0xffff); step("poll"); }
	step("next poll");
	SAME("BMCR 0xffff, read again -EIO");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, -EIO); step("poll"); step("next poll");
	SAME("BMCR 0xffff, read again 0x1340 (a real restart)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0x1340); step("poll"); step("next poll");
	SAME("BMCR 0xffff, read again 0x1141 (reserved bit)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0x1141); step("poll");
	SAME("BMCR 0xffff, read again valid, BMSR 0xffff, link up");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link fails, BMCR 0xffff, valid again, BMSR 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll");
	step("next poll");
	SAME("link down, BMCR 0xffff then BMSR 0xffff at 3 polls");
	up(); wire(false, SPEED_1000);
	for (int n = 0; n < 3; ++n) { inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll"); }
	SAME("BMCR 0xffff, valid again, BMSR -EIO");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, -EIO); step("poll"); step("next poll");
	SAME("BMCR 0xffff, valid again, BMSR with bit 15 (0xf96d)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xf96d); step("poll");
	SAME("link fails, BMCR 0xffff, valid again, BMSR low");
	up(); wire(false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("drop over by the poll, BMCR 0xffff, latch low");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll");
	SAME("drop over, BMCR 0xffff, latch low, STAT1000 #2 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff);
	inject(MII_STAT1000, 2, 0xffff); step("poll"); step("next poll");
	SAME("drop over, BMCR 0xffff, latch low, LPA -EIO");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); inject(MII_LPA, 1, -EIO);
	step("poll");
	SAME("back at 100, BMCR and BMSR missed, latch consumed");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff); inject_consumed(MII_BMSR, 1);
	step("poll"); step("next poll"); step("second poll");
	SAME("link down, BMCR 0xffff (link was down: not read again)");
	down_poll(); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link trains at the BMCR read, BMCR 0xffff");
	down_poll(); wire_at(MII_BMCR, 1, true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	step("second poll");
	SAME("link trains at the BMCR read, BMCR valid");
	down_poll(); wire_at(MII_BMCR, 1, true, SPEED_1000); step("poll"); step("next poll");

	// ---- BMCR values 0048 does not read again
	SAME("BMCR 0x1141 (reserved bit, no restart)");
	up(); inject(MII_BMCR, 1, 0x1141); step("poll");
	SAME("BMCR 0x1141 twice");
	up(); inject(MII_BMCR, 1, 0x1141); inject(MII_BMCR, 2, 0x1141); step("poll");
	SAME("BMCR 0x1340 (a real restart)");
	up(); inject(MII_BMCR, 1, 0x1340); step("poll"); step("next poll");
	SAME("BMCR 0x9140 (reset in progress)");
	up(); inject(MII_BMCR, 1, 0x9140); step("poll");

	// ---- what 0048 does not touch; 0049 reads a link-down BMSR reading again
	SAME("steady link");
	up(); step("poll"); step("poll"); step("poll");
	SAME("link fails, back");
	down_poll(); wire(true, SPEED_1000); step("back");
	SAME("BMSR 0xffff on a steady link");
	up(); inject(MII_BMSR, 1, 0xffff); step("poll");
	DEBOUNCED("BMSR 0x7969 (link low, AN complete)");
	up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("link fails, the polled BMSR read missed");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link fails, the polled BMSR read missed, latch consumed");
	up(); wire(false, SPEED_1000); inject_consumed(MII_BMSR, 1); step("poll"); step("next poll");
	SAME("link down, first of the two BMSR reads missed");
	down_poll(); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link down, second of the two BMSR reads missed");
	down_poll(); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	DEBOUNCED("drop over by the poll, same speed");
	up(); wire_r(false, SPEED_1000); wire_r(true, SPEED_1000); step("poll"); step("next poll");
	NEW_MODE("drop over by the poll, back at 100 Mb/s");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); step("poll"); step("next poll");
	SAME("PHYSTS 0xffff on a steady link");
	up(); inject(PHYSTS, 1, 0xffff); step("poll");
	SAME("back at 100, PHYSTS 0xffff");
	down_poll(); wire(true, SPEED_100); inject(PHYSTS, 1, 0xffff); step("poll"); step("next poll");
	static const struct { int reg; const char *name; } errs[] = {
		{PHYSTS, "PHYSTS -EIO"}, {MII_BMCR, "BMCR -EIO"}, {MII_BMSR, "BMSR -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(errs); ++k) {
		SAME(errs[k].name);
		up(); inject(errs[k].reg, 1, -EIO); step("poll");
	}
	SAME("link fails, PHYSTS -EIO");
	up(); wire(false, SPEED_1000); inject(PHYSTS, 1, -EIO); step("poll");
	SAME("link down, second BMSR -EIO");
	down_poll(); inject(MII_BMSR, 2, -EIO); step("poll");
	static const struct { int reg, nth, value; const char *name; } relink[] = {
		{MII_CTRL1000, 1, -EIO, "link back, CTRL1000 -EIO"}, {MII_STAT1000, 1, -EIO, "link back, STAT1000 -EIO"},
		{MII_LPA, 1, -EIO, "link back, LPA -EIO"}, {MII_STAT1000, 2, 0xffff, "link back, STAT1000 #2 0xffff"},
		{MII_CTRL1000, 2, -EIO, "link back, STAT1000 #2 0xffff, CTRL1000 #2 -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(relink); ++k) {
		SAME(relink[k].name);
		down_poll(); wire(true, SPEED_100);
		if (k == 4) {
			inject(MII_STAT1000, 2, 0xffff);
		}
		inject(relink[k].reg, relink[k].nth, relink[k].value); step("poll");
	}

	// ---- a polled BMSR reading that would take the link down: read again (0049)
	DEBOUNCED("BMSR 0x794d (AN not complete) once");
	up(); inject_r(MII_BMSR, 1, 0x794d); step("poll"); step("next poll");
	DEBOUNCED("BMSR 0x7969 at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMSR, 1, 0x7969); step("poll"); } step("next poll");
	DEBOUNCED("BMSR 0x7969 on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again 0x7969");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, 0x7969); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again 0xffff");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again -EIO");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, -EIO); step("poll"); step("next poll");
	SAME("cable pulled for 3 polls, then back");
	up(); wire(false, SPEED_1000); step("pulled"); step("still out"); step("still out");
	wire(true, SPEED_1000); step("back"); step("next poll");
	SAME("link fails, BMSR read again -EIO");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, -EIO); step("poll"); step("next poll");
	SAME("link fails, BMSR read again 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	// a real loss, the second BMSR read one bit early from bit 5 or 6 (0x7949 -> 0x7964, 0x7924): link up, AN complete
	SAME("link fails, BMSR read again one bit early 0x7964");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7964); step("poll"); step("next poll");
	SAME("link fails, BMSR read again one bit early 0x7924");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7924); step("poll"); step("next poll");

	// ---- the MAC receiving frames (streams, gPTP): a link-down BMSR reading is not used while the count rises (0050)
	traffic = true;
	VETOED("streams, BMSR 0x7969 once");
	up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x7969, read again 0x7969");
	up(); inject_r(MII_BMSR, 1, 0x7969); inject_r(MII_BMSR, 2, 0x7969); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x794d (AN not complete) at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMSR, 1, 0x794d); step("poll"); } step("next poll");
	VETOED("streams, drop over by the poll, same speed");
	up(); wire_r(false, SPEED_1000); wire_r(true, SPEED_1000); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x7969 on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	VETOED("streams, the MAC's count wraps");
	up(); mac_frames = 0xffffff00; inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("streams, cable pulled for 3 polls, then back");
	up(); wire(false, SPEED_1000); step("pulled"); step("still out"); step("still out");
	wire(true, SPEED_1000); step("back"); step("next poll");
	SAME("streams, link fails at the poll's BMSR read");
	up(); wire_at(MII_BMSR, 1, false, SPEED_1000); step("poll"); step("next poll");
	NEW_MODE("streams, drop over by the poll, back at 100 Mb/s");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); step("poll"); step("next poll");
	NEW_MODE("streams, BMSR 0x7969, back at 100 in the wait, BMSR read meanwhile");
	up(); inject(MII_BMSR, 1, 0x7969); in_window_wire(false, SPEED_1000); in_window_wire(true, SPEED_100);
	in_window_reader(); step("poll"); step("next poll"); step("second poll");
	SAME("streams, link fails, PHYSTS read again 0xaf02 (as before the loss)");
	up(); wire(false, SPEED_1000); inject(PHYSTS, 2, 0xaf02); step("poll"); step("next poll");
	SAME("streams, BMSR 0x7969, PHYSTS read again -EIO");
	up(); inject(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, -EIO); step("poll"); step("next poll");
	DEBOUNCED("streams, BMSR 0x7969, PHYSTS read again 0xffff");
	up(); inject_r(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, 0xffff); step("poll"); step("next poll");
	SAME("streams, BMSR 0x7969, PHYSTS read again 0xa802 (resolved, link down)");
	up(); inject(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, 0xa802); step("poll"); step("next poll");
	SAME("streams, link fails, BMSR read again one bit early 0x7964");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7964); step("poll"); step("next poll");
	SAME("streams, link fails, BMSR read again one bit early 0x7924");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7924); step("poll"); step("next poll");
	static const struct { int kind; const char *name; } macs[] = {
		{MAC_NO_COUNT, "streams, a MAC with no frame count, BMSR 0x7969"},
		{MAC_BEGIN_FAILS, "streams, the MAC's ethtool begin fails, BMSR 0x7969"},
		{MAC_DETACHED, "streams, no net device attached, BMSR 0x7969"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(macs); ++k) {
		DEBOUNCED(macs[k].name);
		mac_kind = macs[k].kind; up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
		mac_kind = MAC_COUNTS;
	}
	SAME("streams, interrupt-driven, drop over by the poll");
	start(42, false, SPEED_1000); wire(false, SPEED_1000); wire(true, SPEED_1000); step("poll");
	traffic = false;
	mac_frames = 0;

	// ---- a PHY that stops answering MDIO (0053): reset through its reset line after 3 polls with no answer
	RESET("wedge, over at the reset");
	up(); wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, over 2 polls after the reset");
	up(); wedged = true; wedge_clears = 2; for (int n = 0; n < 10; ++n) { step("poll"); }
	RESET("wedge, the set-up after the reset fails once");
	up(); wedged = true; init_fails = 1; for (int n = 0; n < 9; ++n) { step("poll"); }
	RESET("wedge that a reset does not end");
	up(); wedged = true; wedge_clears = -1; for (int n = 0; n < 1000; ++n) { step("poll"); }
	RESET("wedge, over at the reset, again 10 polls later");
	up(); wedged = true; for (int n = 0; n < 12; ++n) { step("poll"); }
	wedged = true; for (int n = 0; n < 30; ++n) { step("poll"); }
	RESET("wedge, over at the reset, again 100 polls later");
	up(); wedged = true; for (int n = 0; n < 100; ++n) { step("poll"); }
	wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, no reset line (SK)");
	up(); has_reset = false; wedged = true; for (int n = 0; n < 40; ++n) { step("poll"); }
	RESET("wedge over by itself after 2 polls");
	up(); wedged = true; step("poll"); step("poll"); wedged = false; for (int n = 0; n < 4; ++n) { step("poll"); }
	RESET("wedge, the PHY back 5 polls after the pulse, linked on its reset values, PHYIDR2 misread once");
	up(); wedged = true; wedge_clears = 5; for (int n = 0; n < 7; ++n) { step("poll"); }
	inject(MII_PHYSID2, 1, 0x4463); for (int n = 0; n < 6; ++n) { step("poll"); }
	RESET("wedge, a PHY revision with PHYIDR2 0xa232");
	up(); phy_id2 = 0xa232; wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, the PHY answers one read after the pulse, then is silent 2 polls");
	up(); wedged = true; relapse_polls = 2; for (int n = 0; n < 10; ++n) { step("poll"); }
	RESET("wedge, the set-up after the reset never takes");
	up(); wedged = true; init_fails = 1000; for (int n = 0; n < 200; ++n) { step("poll"); }
	RESET("wedge, three polls inside one second (ethtool -r)");
	up(); wedged = true; step("poll"); step_ms = 0; step("ethtool -r"); step("ethtool -r"); step_ms = 1000;
	for (int n = 0; n < 6; ++n) { step("poll"); }
	RESET("PHYSTS and PHYIDR2 0xffff at 3 polls running, BMCR and BMSR answering, link up");
	up(); for (int n = 0; n < 3; ++n) { inject(PHYSTS, 1, 0xffff); inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	step("poll");
	RESET("dead PHY, one day");
	up(); wedged = true; wedge_clears = -1; for (int n = 1; n < 86400; ++n) { poll_once(); } step("one day");
	RESET("dead PHY, no reset line (SK), one hour");
	up(); has_reset = false; wedged = true; for (int n = 1; n < 3600; ++n) { poll_once(); } step("one hour");
	RESET("PHY silent again 5 polls after each set-up, one hour");
	up(); rewedge_after = 5; wedged = true; for (int n = 1; n < 3600; ++n) { poll_once(); } step("one hour");
	RESET("PHYIDR2 0xffff at 5 polls running, PHYSTS answering");
	up(); for (int n = 0; n < 5; ++n) { inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	RESET("PHYSTS and PHYIDR2 0xffff at 2 polls running");
	up(); for (int n = 0; n < 2; ++n) { inject(PHYSTS, 1, 0xffff); inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	step("poll"); step("poll");

	// ---- the MDIO check (0052): PHYIDR2 once a poll, wrong reads counted by kind; nothing else changes
	static const struct { int value; const char *name; } checks[] = {
		{0x4463, "MDIO check: PHYIDR2 one bit late from bit 15"}, {0xa263, "MDIO check: PHYIDR2 one bit late from bit 7"},
		{0x5118, "MDIO check: PHYIDR2 one bit early"}, {0xffff, "MDIO check: PHYIDR2 no answer"},
		{0x1234, "MDIO check: PHYIDR2 other"}, {-EIO, "MDIO check: PHYIDR2 -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(checks); ++k) {
		SAME(checks[k].name);
		up(); inject(MII_PHYSID2, 1, checks[k].value); step("poll"); step("next poll");
	}

	// ---- a forced link: 0048 to 0050 change nothing
	static const struct { int reg, nth, value; const char *name; } frc[] = {
		{-1, 0, 0, "forced 100, steady"}, {MII_BMCR, 1, 0xffff, "forced 100, BMCR 0xffff"},
		{MII_BMCR, 2, 0xffff, "forced 100, the fixed-speed BMCR read 0xffff"},
		{PHYSTS, 1, 0xffff, "forced 100, PHYSTS 0xffff"}, {MII_BMCR, 1, -EIO, "forced 100, BMCR -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(frc); ++k) {
		SAME(frc[k].name);
		start(PHY_POLL, true, SPEED_100);
		if (frc[k].reg >= 0) {
			inject(frc[k].reg, frc[k].nth, frc[k].value);
		}
		step("poll"); step("next poll");
	}
	SAME("forced 100, link fails and comes back");
	start(PHY_POLL, true, SPEED_100); wire(false, SPEED_100); step("link fails"); wire(true, SPEED_100); step("back");

	// ---- an interrupt-driven PHY: phylib's own read_status
	SAME("interrupt-driven, BMCR 0xffff");
	start(42, false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("interrupt-driven, drop over by the poll");
	start(42, false, SPEED_1000); wire(false, SPEED_1000); wire(true, SPEED_1000); step("poll");
}

int main(void)
{
	scenarios();
	clean = true;
	scenarios();
	return 0;
}
