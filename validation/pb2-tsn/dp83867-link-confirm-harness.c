// SPDX-License-Identifier: Apache-2.0
// The DP83867 driver's link status on a polled PHY (ethcap-patches/0048), compiled on the host against a model of
// the PHY: dp83867_read_status, dp83867_confirm_link_down and dp83867_get_stats extracted unchanged from the patched
// drivers/net/phy/dp83867.c, and phylib's genphy_update_link and genphy_read_status unchanged from
// drivers/net/phy/phy_device.c, by test-dp83867-link-confirm.py into dp83867-link-extracted.inc.
//
// The model (IEEE 802.3 22.2.4.2, DP83867 datasheet SNLS484J): BMCR 0x1140 (autonegotiation on, 1000 Mb/s full
// duplex); BMSR's link status latches low: a read shows 0 when the link failed since the last read, and clears the
// latch; autonegotiation complete while the link is up. PHYSTS (0x11) gives 1000 Mb/s, full duplex, link and MDI-X.
// A read the PHY does not answer returns 0xffff (mdio-bitbang, davinci_mdio's manual mode on the AM62x). A poll is
// phylib's: read_status, then a link change only when the link it reads differs (phy_check_link_status).
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef unsigned long long u64;
#define BIT(n) (1UL << (n))
#define GENMASK(h, l) (((~0UL) << (l)) & (~0UL >> (8 * sizeof(long) - 1 - (h))))
#define EXPORT_SYMBOL(s)
#define MII_BMCR 0x00
#define MII_BMSR 0x01
#define BMCR_ANRESTART 0x0200
#define BMSR_LSTATUS 0x0004
#define BMSR_ANEGCOMPLETE 0x0020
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
#define MASTER_SLAVE_CFG_UNSUPPORTED 0
#define MASTER_SLAVE_STATE_UNSUPPORTED 0

struct ethtool_stats { u32 n_stats; };
struct phy_device {
	void *priv;
	int irq;
	int link, autoneg, autoneg_complete, is_gigabit_capable;
	int speed, duplex, pause, asym_pause, mdix;
	int master_slave_get, master_slave_state;
};

// the model
#define PHYSTS 0x11
static u16 bmcr = 0x1140;
static bool wire_up = true;             // the link as the PHY has it now
static bool latched_down;               // BMSR's link status latched low since its last read
static int miss[32];                    // the next miss[r] reads of r return 0xffff
static int lstatus_lost;                // the next BMSR reads come back with LSTATUS 0 (a corrupt read)
static int reads[32];

static void wire(bool up)
{
	if (!up) {
		latched_down = true;
	}
	wire_up = up;
}

static int phy_read(struct phy_device *p, u32 r)
{
	(void)p;
	reads[r]++;
	if (miss[r] > 0) {
		--miss[r];
		return 0xffff;          // the PHY did not answer: nothing read, no latch cleared
	}
	switch (r) {
	case MII_BMCR:
		return bmcr;
	case MII_BMSR: {
		u16 v = 0x7949;         // capabilities, autonegotiation able, extended status
		if (wire_up && !latched_down) {
			v |= BMSR_LSTATUS;
		}
		if (wire_up) {
			v |= BMSR_ANEGCOMPLETE;
		}
		latched_down = !wire_up;
		if (lstatus_lost > 0) {
			--lstatus_lost;
			v &= (u16)~BMSR_LSTATUS;
		}
		return v;
	}
	case PHYSTS:
		return wire_up ? 0xa702 : 0x0002;       // 1000 Mb/s, full duplex, link, MDI-X; or no link
	default:
		return 0;
	}
}

static bool phy_polling_mode(struct phy_device *p) { return p->irq == PHY_POLL; }
static int genphy_read_master_slave(struct phy_device *p) { (void)p; return 0; }
static int genphy_read_lpa(struct phy_device *p) { (void)p; return 0; }
static void phy_resolve_aneg_linkmode(struct phy_device *p) { p->speed = SPEED_1000; p->duplex = DUPLEX_FULL; }
static int genphy_read_status_fixed(struct phy_device *p) { (void)p; return 0; }
static int net_ratelimit(void) { return 1; }
static int warnings;
#define phydev_warn(p, ...) ((void)(p), ++warnings, fprintf(stderr, "  dp83867: " __VA_ARGS__))

#include "dp83867-link-extracted.inc"

static struct dp83867_private priv;
static struct phy_device phy = {.priv = &priv, .irq = PHY_POLL, .autoneg = AUTONEG_ENABLE, .is_gigabit_capable = 1};
static int downs, ups;                  // phylib's link changes: each down stops the MAC (phylink mac_link_down)

static void poll(void)
{
	int was = phy.link;
	assert(dp83867_read_status(&phy) == 0);
	if (phy.link && !was) {
		ups++;
	} else if (!phy.link && was) {
		downs++;
	}
}

static u64 unconfirmed(void)
{
	u64 v[1];
	dp83867_get_stats(&phy, NULL, v);
	return v[0];
}

static void start(int irq, int autoneg)
{
	memset(&priv, 0, sizeof priv);
	memset(miss, 0, sizeof miss);
	memset(reads, 0, sizeof reads);
	lstatus_lost = 0;
	bmcr = autoneg == AUTONEG_ENABLE ? 0x1140 : 0x0140;
	wire_up = true;
	latched_down = false;
	phy.irq = irq;
	phy.autoneg = autoneg;
	phy.link = 0;
	ups = downs = 0;
	poll();                 // the link comes up
	assert(phy.link && ups == 1 && downs == 0);
	ups = downs = warnings = 0;
}

int main(void)
{
	// phylib alone: one BMCR read of 0xffff is an autonegotiation restart, so the link reads down
	start(PHY_POLL, AUTONEG_ENABLE);
	miss[MII_BMCR] = 1;
	assert(genphy_update_link(&phy) == 0 && phy.link == 0);
	puts("PASS phylib, polled: one BMCR read of 0xffff (a missed read) reads as the link going down");

	// the missed reads a polled PHY's link status can meet: each kept up, counted, logged
	static const struct {
		const char *what;
		int reg, misses, lost;
	} once[] = {
		{"BMCR read missed", MII_BMCR, 1, 0},
		{"BMSR read with LSTATUS 0", MII_BMSR, 0, 1},
	};
	for (size_t k = 0; k < sizeof once / sizeof once[0]; ++k) {
		start(PHY_POLL, AUTONEG_ENABLE);
		for (int n = 0; n < 3; ++n) {
			poll();
		}
		if (once[k].misses) {
			miss[once[k].reg] = once[k].misses;
		}
		lstatus_lost = once[k].lost;
		poll();
		assert(phy.link && downs == 0 && unconfirmed() == 1 && warnings == 1);
		assert(phy.speed == SPEED_1000 && phy.duplex == DUPLEX_FULL && phy.mdix == ETH_TP_MDI_X);
		poll();
		assert(phy.link && downs == 0 && unconfirmed() == 1);
		printf("PASS polled, %s once: the link stays up (no link change), counted 1, logged once\n", once[k].what);
	}

	// misses that never read as a drop: nothing to confirm, nothing counted
	start(PHY_POLL, AUTONEG_ENABLE);
	miss[MII_BMSR] = 1;
	poll();
	miss[PHYSTS] = 1;
	poll();
	assert(phy.link && downs == 0 && unconfirmed() == 0 && warnings == 0 && phy.speed == SPEED_1000);
	puts("PASS polled, BMSR or PHYSTS read missed: no drop read, none counted");

	// a real failure: the link fails and stays down (break_link_timer holds it at least 1.2 s, longer than a poll)
	start(PHY_POLL, AUTONEG_ENABLE);
	wire(false);
	poll();
	assert(!phy.link && downs == 1 && unconfirmed() == 0 && warnings == 0);
	poll();
	poll();
	assert(!phy.link && downs == 1);
	wire(true);
	poll();
	assert(phy.link && ups == 1 && downs == 1 && unconfirmed() == 0);
	puts("PASS polled, a real link failure: reported down at the first poll that reads it, up when it is back");

	// a real failure read at the very poll whose BMCR read also missed: still down at that poll
	start(PHY_POLL, AUTONEG_ENABLE);
	wire(false);
	miss[MII_BMCR] = 1;
	poll();
	assert(!phy.link && downs == 1 && unconfirmed() == 0);
	puts("PASS polled, a real failure and a missed BMCR read at the same poll: reported down at that poll");

	// two missed reads in a row (the confirming read missed too): reported down, as without the confirmation
	start(PHY_POLL, AUTONEG_ENABLE);
	miss[MII_BMCR] = 2;
	poll();
	assert(!phy.link && downs == 1 && unconfirmed() == 0);
	poll();
	assert(phy.link && ups == 1);
	puts("PASS polled, the first and the confirming BMCR read both missed: reported down, up at the next poll");

	// out of scope, phylib's behaviour unchanged: an interrupt-driven PHY, or a link without autonegotiation
	start(42, AUTONEG_ENABLE);
	miss[MII_BMCR] = 1;
	poll();
	assert(!phy.link && downs == 1 && unconfirmed() == 0);
	start(PHY_POLL, AUTONEG_DISABLE);
	lstatus_lost = 1;
	poll();
	assert(!phy.link && downs == 1 && unconfirmed() == 0);
	puts("PASS an interrupt-driven PHY or a forced link: a drop read once is reported, as before");

	// the cost: a poll that reads no drop makes the three reads it made before; one that read a drop not confirmed,
	// one BMCR, BMSR and PHYSTS read more
	start(PHY_POLL, AUTONEG_ENABLE);
	memset(reads, 0, sizeof reads);
	for (int n = 0; n < 10; ++n) {
		poll();
	}
	assert(reads[MII_BMCR] == 10 && reads[MII_BMSR] == 10 && reads[PHYSTS] == 10);
	miss[MII_BMCR] = 1;
	poll();
	assert(reads[MII_BMCR] == 12 && reads[MII_BMSR] == 11 && reads[PHYSTS] == 12);
	puts("PASS a poll that reads no drop: BMCR, BMSR, PHYSTS once each, as before; a drop not confirmed: one of each more");
	return 0;
}
