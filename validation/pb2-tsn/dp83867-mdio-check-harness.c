// SPDX-License-Identifier: Apache-2.0
// A polled DP83867's status reads with missed and failed MDIO reads (ethcap-patches/0048), compiled on the host by
// test-dp83867-mdio-check.py. dp83867-mdio-extracted.inc holds, unchanged from a kernel tree: the driver's defines,
// private struct and read_status path (of the patched driver, or of the driver without 0048: "before"),
// phylib's genphy_update_link, genphy_read_status, genphy_read_master_slave and genphy_read_lpa, and the state
// machine that reports the link to the MAC: phy_check_link_status, phy_process_error, phy_error_precise and
// _phy_state_machine.
//
// The model (IEEE 802.3 22.2.4, DP83867 datasheet SNLS484J tables 8-1, 8-2, 8-16): BMCR 0x1140; BMSR's link bit
// latches low until read; autonegotiation complete while the link is up; PHYSTS speed, duplex and link; CTRL1000,
// STAT1000 and LPA of a 1000BASE-T link partner. Any read can be given a value or an error instead (inject): a
// read the PHY does not answer returns 0xffff (mdio-bitbang). A poll is one run of _phy_state_machine; the MAC is
// told the link through phy_link_up and phy_link_down (phylink).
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
#define BMCR_ANRESTART 0x0200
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
static int reads[32];                   // reads of each register in this poll
static struct { int reg, nth, value; } faults[8];  // the nth read from now of reg returns value
static unsigned n_faults;

static void inject(int reg, int nth, int value)
{
	assert(n_faults < ARRAY_SIZE(faults));
	faults[n_faults].reg = reg;
	faults[n_faults].nth = nth;
	faults[n_faults].value = value;
	n_faults++;
}

static void wire(bool up, int speed)
{
	if (!up) {
		latched_down = true;
	}
	wire_up = up;
	wire_speed = speed;
}

static int phy_read(struct phy_device *p, u32 r)
{
	(void)p;
	reads[r]++;
	int fault = 0;
	bool faulted = false;
	for (unsigned k = 0; k < n_faults; ++k) {
		if (faults[k].reg == (int)r && --faults[k].nth == 0) {
			fault = faults[k].value;
			faulted = true;
		}
	}
	if (faulted) {
		return fault;                   // a missed read reaches nothing in the PHY: no latch cleared
	}
	switch (r) {
	case MII_BMCR:
		return 0x1140;
	case MII_BMSR: {
		int v = 0x7949;
		if (wire_up && !latched_down) {
			v |= BMSR_LSTATUS;
		}
		if (wire_up) {
			v |= BMSR_ANEGCOMPLETE;
		}
		latched_down = !wire_up;
		return v;
	}
	case MII_CTRL1000:
		return 0x0300;
	case MII_STAT1000:
		return wire_up ? 0x3c00 : 0;
	case MII_LPA:
		return wire_up ? 0xc1e1 : 0;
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
static int genphy_read_status_fixed(struct phy_device *p) { (void)p; return 0; }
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
	data[0] = data[1] = 0;
}
#endif

// ---- the cases -------------------------------------------------------------------------------------------------
static struct dp83867_private priv;
static struct phy_device phy;

static void start(int irq)
{
	memset(&priv, 0, sizeof priv);
	memset(&phy, 0, sizeof phy);
	phy.priv = &priv;
	phy.irq = irq;
	phy.autoneg = AUTONEG_ENABLE;
	phy.is_gigabit_capable = 1;
	n_faults = 0;
	wire_up = true;
	latched_down = false;
	wire_speed = SPEED_1000;
	phy.state = PHY_NOLINK;
	error_rc = 0;
	ups = downs = 0;
	// the link comes up
	enum phy_state_work w = _phy_state_machine(&phy);
	assert(w == PHY_STATE_WORK_NONE && phy.state == PHY_RUNNING && carrier && ups == 1);
	ups = downs = warnings = 0;
}

// one poll, and the error work it triggers: whether polling goes on
static void poll(void)
{
	memset(reads, 0, sizeof reads);
	queued = retrigger = 0;
	enum phy_state_work w = _phy_state_machine(&phy);
	if (retrigger) {
		queued = 0;
		w = _phy_state_machine(&phy);   // PHY_ERROR: the link down to the MAC, then suspend
		assert(w == PHY_STATE_WORK_SUSPEND);
	}
}

struct result {
	int downs, ups, carrier, mac_speed, state, polling, bmcr, physts, error;
};

static struct result now(void)
{
	u64 st[2];
	dp83867_get_stats(&phy, NULL, st);
	return (struct result){downs, ups, carrier, mac_speed, phy.state, queued, (int)st[0], (int)st[1], error_rc};
}

static const char *state_name(int s)
{
	return s == PHY_RUNNING ? "RUNNING" : s == PHY_NOLINK ? "NOLINK" : s == PHY_ERROR ? "ERROR" : "?";
}

#ifdef VARIANT_BEFORE
#define VARIANT "before"
#define EXPECT(before, fixed) before
#else
#define VARIANT "0048"
#define EXPECT(before, fixed) fixed
#endif

// the end state of a case: MAC link changes, carrier, MAC speed, PHY state, polling, the driver's counters
static void check(const char *name, struct result want)
{
	struct result r = now();
	printf("%-6s | %-55s | downs %d ups %d carrier %d mac %4d %-7s polling %d | invalid bmcr %d physts %d | err %3d"
	       " | log %d\n", VARIANT, name, r.downs, r.ups, r.carrier, r.mac_speed, state_name(r.state), r.polling,
	       r.bmcr, r.physts, r.error, warnings);
	if (memcmp(&r, &want, sizeof r) != 0) {
		fprintf(stderr, "FAIL %s %s: want downs %d ups %d carrier %d mac %d %s polling %d bmcr %d physts %d err %d\n",
		        VARIANT, name, want.downs, want.ups, want.carrier, want.mac_speed, state_name(want.state),
		        want.polling, want.bmcr, want.physts, want.error);
		exit(1);
	}
}

#define R(d, u, c, m, s, p, b, ph, e) ((struct result){d, u, c, m, s, p, b, ph, e})
#define UP_CLEAN R(0, 0, 1, 1000, PHY_RUNNING, 1, 0, 0, 0)
#define PHY_ERRORED(m) R(1, 0, 0, m, PHY_ERROR, 0, 0, 0, -EIO)

int main(void)
{
	// steady: one PHYSTS, BMCR and BMSR read per poll, in both
	start(PHY_POLL);
	for (int n = 0; n < 3; ++n) {
		poll();
	}
	assert(reads[PHYSTS] == 1 && reads[MII_BMCR] == 1 && reads[MII_BMSR] == 1 && reads[MII_STAT1000] == 0);
	check("steady link, 3 polls (PHYSTS, BMCR, BMSR once each)", UP_CLEAN);

	// a missed BMCR read (0xffff): without 0048 it is taken for a restart, the link goes down for a poll
	start(PHY_POLL);
	inject(MII_BMCR, 1, 0xffff);
	poll();
	check("BMCR 0xffff once", EXPECT(R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0), R(0, 0, 1, 1000, PHY_RUNNING, 1, 1, 0, 0)));
	assert(reads[MII_BMCR] == EXPECT(1, 2) && reads[MII_BMSR] == EXPECT(0, 1));
	poll();
	check("  next poll", EXPECT(R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0), R(0, 0, 1, 1000, PHY_RUNNING, 1, 1, 0, 0)));

	// one missed BMCR read at each of three polls running
	start(PHY_POLL);
	for (int n = 0; n < 3; ++n) {
		inject(MII_BMCR, 1, 0xffff);
		poll();
		if (n < 2) {
			n_faults = 0;
		}
	}
	n_faults = 0;
	poll();
	check("BMCR 0xffff at 3 polls running",
	      EXPECT(R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0),
	             R(0, 0, 1, 1000, PHY_RUNNING, 1, 3, 0, 0)));

	// two BMCR reads missed in a row: before, down for two polls; the fix reads again, down for one (as phylib)
	start(PHY_POLL);
	inject(MII_BMCR, 1, 0xffff);
	inject(MII_BMCR, 2, 0xffff);
	poll();
	check("two BMCR reads in a row 0xffff",
	      EXPECT(R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0),
	             R(1, 0, 0, 1000, PHY_NOLINK, 1, 2, 0, 0)));
	poll();
	check("  next poll", EXPECT(R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0), R(1, 1, 1, 1000, PHY_RUNNING, 1, 2, 0, 0)));
	poll();
	check("  third poll", EXPECT(R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0), R(1, 1, 1, 1000, PHY_RUNNING, 1, 2, 0, 0)));

	// any reserved bit, not only 0xffff: read again
	start(PHY_POLL);
	inject(MII_BMCR, 1, 0x1141);
	poll();
	check("BMCR with a reserved bit (0x1141), no restart bit",
	      EXPECT(UP_CLEAN,
	             R(0, 0, 1, 1000, PHY_RUNNING, 1, 1, 0, 0)));

	// BMSR is not checked: a missed polled BMSR reads link up, in both
	start(PHY_POLL);
	inject(MII_BMSR, 1, 0xffff);
	poll();
	check("BMSR 0xffff on a steady link", UP_CLEAN);

	// a real drop, its low BMSR read: down at that poll, in both; the latch read once
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	assert(reads[MII_BMSR] == 1);
	check("link fails: low BMSR at the next poll", R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0));
	wire(true, SPEED_1000);
	poll();
	check("  link back", R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0));

	// a real drop whose polled BMSR read missed: one poll late, in both (BMSR is never read again)
	start(PHY_POLL);
	wire(false, SPEED_1000);
	inject(MII_BMSR, 1, 0xffff);
	poll();
	check("link fails, the polled BMSR read missed", UP_CLEAN);
	poll();
	check("  next poll", R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0));

	// link down, the first of the two BMSR reads missed: reads up for a poll, in both
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	inject(MII_BMSR, 1, 0xffff);
	poll();
	check("link down, first of the two BMSR reads missed", R(1, 1, 1, 10, PHY_RUNNING, 1, 0, 0, 0));
	poll();
	check("  next poll", R(2, 1, 0, 10, PHY_NOLINK, 1, 0, 0, 0));

	// link down, the second of the two BMSR reads missed: the same
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	inject(MII_BMSR, 2, 0xffff);
	poll();
	check("link down, second of the two BMSR reads missed", R(1, 1, 1, 10, PHY_RUNNING, 1, 0, 0, 0));

	// a drop that is over by the poll: the latch reports it, the MAC gets down, then up at the new speed, in both
	start(PHY_POLL);
	wire(false, SPEED_1000);
	wire(true, SPEED_1000);
	poll();
	poll();
	check("drop over by the poll, same speed", R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0));
	start(PHY_POLL);
	wire(false, SPEED_1000);
	wire(true, SPEED_100);
	poll();
	check("drop over by the poll, back at 100 Mb/s", R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0));
	poll();
	check("  next poll: the MAC at 100", R(1, 1, 1, 100, PHY_RUNNING, 1, 0, 0, 0));

	// errors are returned as before: PHY_ERROR, the MAC told down, polling stops
	static const int errs[] = {PHYSTS, MII_BMCR, MII_BMSR};
	static const char *const err_names[] = {"PHYSTS -EIO", "BMCR -EIO", "BMSR -EIO"};
	for (unsigned k = 0; k < ARRAY_SIZE(errs); ++k) {
		start(PHY_POLL);
		inject(errs[k], 1, -EIO);
		poll();
		check(err_names[k], PHY_ERRORED(1000));
	}
	// the second BMCR read fails: in the fix, that poll's error; before, the next poll's BMCR read
	start(PHY_POLL);
	inject(MII_BMCR, 1, 0xffff);
	inject(MII_BMCR, 2, -EIO);
	poll();
	check("BMCR 0xffff, then BMCR -EIO",
	      EXPECT(R(1, 0, 0, 1000, PHY_NOLINK, 1, 0, 0, 0),
	             R(1, 0, 0, 1000, PHY_ERROR, 0, 1, 0, -EIO)));
	poll();
	check("  next poll", EXPECT(R(1, 0, 0, 1000, PHY_ERROR, 0, 0, 0, -EIO), R(1, 0, 0, 1000, PHY_ERROR, 0, 1, 0, -EIO)));
	// errors on the link partner's registers when the link comes back, in both
	static const int lp[] = {MII_CTRL1000, MII_STAT1000, MII_LPA};
	static const char *const lp_names[] = {"link back, CTRL1000 -EIO", "link back, STAT1000 -EIO", "link back, LPA -EIO"};
	for (unsigned k = 0; k < ARRAY_SIZE(lp); ++k) {
		start(PHY_POLL);
		wire(false, SPEED_1000);
		poll();
		wire(true, SPEED_1000);
		inject(lp[k], 1, -EIO);
		poll();
		check(lp_names[k], R(2, 0, 0, 1000, PHY_ERROR, 0, 0, 0, -EIO));
	}
	// STAT1000 0xffff when the link comes back: master/slave failed, -ENOLINK, PHY_ERROR, in both (phylib)
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	wire(true, SPEED_1000);
	inject(MII_STAT1000, 2, 0xffff);
	poll();
	check("link back, STAT1000 0xffff in genphy_read_lpa", R(2, 0, 0, 1000, PHY_ERROR, 0, 0, 0, -ENOLINK));
	// a missed BMCR, then a missed STAT1000: before, the relink poll reads STAT1000 and stops; the fix never relinks
	start(PHY_POLL);
	inject(MII_BMCR, 1, 0xffff);
	inject(MII_STAT1000, 3, 0xffff);
	poll();
	poll();
	check("BMCR 0xffff, then STAT1000 0xffff at the relink",
	      EXPECT(R(2, 0, 0, 1000, PHY_ERROR, 0, 0, 0, -ENOLINK), R(0, 0, 1, 1000, PHY_RUNNING, 1, 1, 0, 0)));

	// PHYSTS: a missed read when the link comes back at 100 Mb/s gave the MAC 1000 before
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	wire(true, SPEED_100);
	inject(PHYSTS, 1, 0xffff);
	poll();
	check("link back at 100, PHYSTS 0xffff",
	      EXPECT(R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0),
	             R(1, 1, 1, 100, PHY_RUNNING, 1, 0, 1, 0)));
	start(PHY_POLL);
	wire(false, SPEED_1000);
	poll();
	wire(true, SPEED_100);
	inject(PHYSTS, 1, 0xffff);
	inject(PHYSTS, 2, 0xffff);
	poll();
	check("link back at 100, PHYSTS 0xffff twice (phylib's speed)",
	      EXPECT(R(1, 1, 1, 1000, PHY_RUNNING, 1, 0, 0, 0),
	             R(1, 1, 1, 100, PHY_RUNNING, 1, 0, 2, 0)));

	start(PHY_POLL);
	inject(PHYSTS, 1, 0xffff);
	inject(PHYSTS, 2, -EIO);
	poll();
	poll();
	check("PHYSTS 0xffff, then PHYSTS -EIO",
	      EXPECT(R(1, 0, 0, 1000, PHY_ERROR, 0, 0, 0, -EIO),
	             R(1, 0, 0, 1000, PHY_ERROR, 0, 0, 1, -EIO)));

	// an interrupt-driven DP83867 keeps phylib's reads: a missed BMCR is a drop, in both
	start(42);
	inject(MII_BMCR, 1, 0xffff);
	poll();
	assert(reads[MII_BMCR] == 1);
	check("interrupt-driven PHY, BMCR 0xffff", R(1, 0, 0, 1000, PHY_NOLINK, 0, 0, 0, 0));

	return 0;
}
