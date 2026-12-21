// SPDX-License-Identifier: Apache-2.0
// A DP83867's status reads with missed and failed MDIO reads (ethcap-patches/0048 and 0049), compiled on the host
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
// link through phy_link_up and phy_link_down (phylink).
//
// Each poll prints one line: "T|variant|mode|scenario|tag|step|field=value|...". Every scenario is also run in mode
// "clean", without the faults and link changes marked repairable: the BMCR read 0048 reads again, the BMSR reading
// 0049 reads again. The test compares the lines: every scenario is the same with and without the patches, except
// those tagged "repaired" (0048) and "debounced" (0049), which with the patches are the clean scenario. Scenarios
// tagged "new mode" are the same, and end with the MAC at the speed the link came back at.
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
struct net_device { int unused; };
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
	bool eee_active, enable_tx_lpi;
	struct { bool tx_lpi_enabled; } eee_cfg;
};

// ---- the model -------------------------------------------------------------------------------------------------
static bool wire_up = true;             // the link as the PHY has it now
static bool latched_down;               // BMSR's link bit latched low since its last read
static int wire_speed = SPEED_1000;
static bool forced;                     // BMCR: autonegotiation off, wire_speed full duplex
static int reads[32];                   // reads of each register in this poll
static int cur_poll;
static bool clean;                      // mode "clean": repairable faults are not injected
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

static int phy_read(struct phy_device *p, u32 r)
{
	(void)p;
	reads[r]++;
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
	case MII_LPA:
		return wire_up && !forced ? 0xc1e1 : 0;
	case PHYSTS:
		if (!wire_up) {
			return 0x0002;
		}
		return (wire_speed == SPEED_1000 ? 0x8000 : wire_speed == SPEED_100 ? 0x4000 : 0) | 0x2f02;
	default:
		return 0;
	}
}

static bool phy_polling_mode(struct phy_device *p) { return p->irq == PHY_POLL; }
static void phy_resolve_aneg_linkmode(struct phy_device *p) { p->speed = wire_speed; p->duplex = DUPLEX_FULL; }
#define mii_stat1000_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define mii_lpa_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define linkmode_zero(adv) ((void)(adv))
static int warnings;
#define phydev_err(p, ...) ((void)(p))
#define dev_warn_ratelimited(d, ...) ((void)(d), ++warnings, fprintf(stderr, __VA_ARGS__))

// the MAC side and the state machine's work
static int carrier, mac_speed, ups, downs, error_rc, queued, retrigger;
#define lockdep_assert_held(l) ((void)(l))
#define mutex_is_locked(l) 1
#define phy_read_status(p) dp83867_read_status(p)
#define phy_check_downshift(p) ((void)(p))
#define genphy_c45_eee_is_active(p, x) 0
#define phy_link_up(p) (ups++, carrier = 1, mac_speed = (p)->speed)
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

#include "dp83867-mdio-extracted.inc"

#ifndef HAVE_STATS
static void dp83867_get_stats(struct phy_device *p, struct ethtool_stats *s, u64 *data)
{
	(void)p;
	(void)s;
	data[0] = data[1] = data[2] = 0;
}
#endif

#ifdef VARIANT_BEFORE
#define VARIANT "before"
#else
#define VARIANT "patched"
#endif

// ---- the scenarios ---------------------------------------------------------------------------------------------
static struct dp83867_private priv;
static struct phy_device phy;
static const char *scenario, *tag;

// a PHY with the link up and reported, polled (irq PHY_POLL) or interrupt-driven (irq > 0)
static void start(int irq, bool force, int speed)
{
	memset(&priv, 0, sizeof priv);
	memset(&phy, 0, sizeof phy);
	phy.priv = &priv;
	phy.irq = irq;
	phy.autoneg = force ? AUTONEG_DISABLE : AUTONEG_ENABLE;
	phy.is_gigabit_capable = 1;
	forced = force;
	n_faults = 0;
	cur_poll = 0;
	wire_up = true;
	latched_down = false;
	wire_speed = speed;
	phy.state = PHY_NOLINK;
	error_rc = 0;
	ups = downs = 0;
	enum phy_state_work w = _phy_state_machine(&phy);
	assert(w == PHY_STATE_WORK_NONE && phy.state == PHY_RUNNING && carrier && ups == 1 && mac_speed == speed);
	ups = downs = warnings = 0;
}

// one poll, and the error work it triggers; then its line
static void step(const char *label)
{
	memset(reads, 0, sizeof reads);
	cur_poll++;
	queued = retrigger = 0;
	enum phy_state_work w = _phy_state_machine(&phy);
	if (retrigger) {
		queued = 0;
		w = _phy_state_machine(&phy);   // PHY_ERROR: the link down to the MAC, then suspend
		assert(w == PHY_STATE_WORK_SUSPEND);
	}
	u64 st[3] = {0};
	dp83867_get_stats(&phy, NULL, st);
	printf("T|%s|%s|%s|%s|%s|link=%d|downs=%d|ups=%d|carrier=%d|mac=%d|speed=%d|duplex=%d|state=%d|polling=%d"
	       "|err=%d|r_physts=%d|r_bmcr=%d|r_bmsr=%d|r_ctrl1000=%d|r_stat1000=%d|r_lpa=%d|seen=%llu|repaired=%llu"
	       "|logs=%d|debounced=%llu\n", VARIANT, clean ? "clean" : "faults", scenario, tag, label, phy.link, downs, ups,
	       carrier,
	       mac_speed, phy.speed, phy.duplex, phy.state, queued, error_rc, reads[PHYSTS], reads[MII_BMCR],
	       reads[MII_BMSR], reads[MII_CTRL1000], reads[MII_STAT1000], reads[MII_LPA], st[0], st[1], warnings,
	       st[2]);
}

#define SAME(name) scenario = name, tag = "same"
#define REPAIRED(name) scenario = name, tag = "repaired"
#define NEW_MODE(name) scenario = name, tag = "new mode"
#define DEBOUNCED(name) scenario = name, tag = "debounced"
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

	// ---- a forced link: 0048 and 0049 change nothing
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
