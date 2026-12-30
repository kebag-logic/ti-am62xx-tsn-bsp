// SPDX-License-Identifier: Apache-2.0
// The polls of an RTL8211F (ethcap-patches/0066), compiled on the host against a model of the chip's link registers.
// test-rtl8211f-poll.py extracts the driver's functions and phylib's unchanged from the kernel tree into extracted.inc.
//
// The model has one link, with a speed and a duplex, and the registers a poll reads: BMCR, BMSR with its latched link
// bit, CTRL1000, STAT1000, LPA and PHYSR. A fault replaces the nth read of one register in one poll.
//
// Each argument is one step; prints one line per poll, and one per event at the MAC.
#include <errno.h>
#include <linux/ethtool.h>
#include <linux/mii.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT(n) (1UL << (n))
#define GENMASK(h, l) (((~0UL) << (l)) & (~0UL >> (8 * sizeof(long) - 1 - (h))))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define fallthrough __attribute__((fallthrough))
#define dev_warn_ratelimited(dev, format, ...) printf("log " format, ##__VA_ARGS__)
#define phydev_err(p, format, ...) printf("log " format, ##__VA_ARGS__)

enum { PHY_NOLINK, PHY_RUNNING, PHY_ERROR };
struct mdio_device { int dev; };
struct phy_device {
	void *priv;
	struct mdio_device mdio;
	bool polled, is_gigabit_capable;
	int state, link, autoneg, autoneg_complete, speed, duplex, pause, asym_pause;
	int master_slave_get, master_slave_state, mdix;
	u32 lp_advertising;
};

// ---- the chip
static struct { bool up; int speed, duplex; } chip, partner;
static bool silent, restarting, choice_failed, choice_failed_once, no_link_bit;
static bool slave, partner_half;        // this end's role at 1000 Mb/s; the partner offers half duplex there too
static u16 set_role;                    // CTRL1000's bits for a role that the user set
static bool latched_down;               // BMSR shows a loss until it is read
static bool link_bit_lost, training;    // one sign of a loss alone: BMSR's link bit, autonegotiation not complete
static int reads[32];                   // of each register, in this poll
static struct { int reg, nth, value; } faults[8];
static int fault_count;

static u16 physr(void)
{
	u16 speed = chip.speed == 1000 ? 0x20 : chip.speed == 100 ? 0x10 : 0;

	if (!chip.up)
		return 0;
	return speed | (chip.duplex ? 8 : 0) | (no_link_bit ? 0 : 4) | (chip.speed == 1000 && !slave ? 0x800 : 0);
}

static u16 bmsr(void)
{
	u16 value = 0x7949;             // what the chip can do; autonegotiation incomplete, no link

	if (chip.up)
		value |= (training ? 0 : BMSR_ANEGCOMPLETE) | (latched_down || link_bit_lost ? 0 : BMSR_LSTATUS);
	latched_down = !chip.up;
	return value;
}

// both receivers good, as on a healthy link; a read clears the fault bit
static u16 stat1000(void)
{
	u16 value = choice_failed || choice_failed_once ? LPA_1000MSFAIL : 0;

	choice_failed_once = false;
	if (chip.speed == 1000)
		value |= LPA_1000LOCALRXOK | LPA_1000REMRXOK | LPA_1000FULL | (partner_half ? LPA_1000HALF : 0) |
			 (slave ? 0 : LPA_1000MSRES);
	return value;
}

static u16 chip_read(u32 reg)
{
	switch (reg) {
	case MII_BMCR:     return BMCR_ANENABLE | BMCR_SPEED1000 | BMCR_FULLDPLX | (restarting ? BMCR_ANRESTART : 0);
	case MII_BMSR:     return bmsr();
	case MII_CTRL1000: return ADVERTISE_1000FULL | set_role;
	case MII_STAT1000: return stat1000();
	case MII_LPA:      return LPA_100FULL | LPA_LPACK;
	case MII_RESV2:    return physr();
	default:           abort();
	}
}

static int phy_read(struct phy_device *p, u32 reg)
{
	int value = chip_read(reg), nth = ++reads[reg];

	(void)p;
	if (silent)
		return 0xffff;
	for (int i = 0; i < fault_count; i++) {
		if (faults[i].reg == (int)reg && faults[i].nth == nth) {
			puts("fault");
			// -1: every bit one place late; -2: one place early; else the value itself
			return faults[i].value == -1 ? (value << 1 | 1) & 0xffff : faults[i].value == -2 ? value >> 1 : faults[i].value;
		}
	}
	return value;
}

// ---- what phylib's functions need
static bool phy_polling_mode(struct phy_device *p) { return p->polled; }
static void linkmode_zero(u32 mode) { (void)mode; }
static void mii_stat1000_mod_linkmode_lpa_t(u32 mode, u32 value) { (void)mode; (void)value; }
static void mii_lpa_mod_linkmode_lpa_t(u32 mode, u32 value) { (void)mode; (void)value; }
static int genphy_read_status_fixed(struct phy_device *p) { p->speed = 1000; p->duplex = 1; return 0; }
// the best mode both ends offer, as the partner said it: not a mode after a downshift
static void phy_resolve_aneg_linkmode(struct phy_device *p) { p->speed = partner.speed; p->duplex = partner.duplex; }
static void ethtool_puts(uint8_t **data, const char *name) { strcpy((char *)*data, name); *data += ETH_GSTRING_LEN; }

#include "extracted.inc"

// ---- phylib's phy_check_link_status and the MAC
static void poll(struct phy_device *phydev)
{
	int ret;

	memset(reads, 0, sizeof(reads));
	ret = phydev->state == PHY_ERROR ? 0 : READ_STATUS(phydev);
	fault_count = 0;
	restarting = false;
	if (ret) {
		phydev->state = PHY_ERROR;      // phy_error_precise: the port has no link until it is opened again
		phydev->link = 0;
		printf("mac down error %d\n", ret);
	} else if (phydev->link && phydev->state == PHY_NOLINK) {
		phydev->state = PHY_RUNNING;
		printf("mac up %d %d\n", phydev->speed, phydev->duplex);
	} else if (!phydev->link && phydev->state == PHY_RUNNING) {
		phydev->state = PHY_NOLINK;
		puts("mac down");
	}
	printf("poll link %d speed %d duplex %d role %d set %d reads", phydev->link, phydev->speed, phydev->duplex,
	       phydev->master_slave_state, phydev->master_slave_get);
	for (int i = 0; i < 32; i++)
		if (reads[i])
			printf(" %d:%d", i, reads[i]);
	puts("");
}

static void set_link(int speed, int duplex)
{
	chip.up = speed;
	chip.speed = speed;
	chip.duplex = duplex;
	latched_down |= !speed;
	if (speed)
		partner = chip;
}

static void step(struct phy_device *phydev, const char *s)
{
	int a, b, c;

	if (sscanf(s, "up=%d,%d", &a, &b) == 2)
		set_link(a, b);
	else if (!strcmp(s, "down"))
		set_link(0, 0);
	else if (!strcmp(s, "drop"))            // lost and back between two polls; with up= after it, at another mode
		latched_down = true;
	else if (sscanf(s, "downshift=%d", &a) == 1)
		chip.speed = a;                 // the partner's offer stays
	else if (sscanf(s, "bad=%d,%d,%i", &a, &b, &c) == 3) {
		faults[fault_count].reg = a;
		faults[fault_count].nth = b;
		faults[fault_count++].value = c;
	} else if (sscanf(s, "mac=%d", &a) == 1) {      // the MAC and the driver took this mode as the link came up
		phydev->speed = a;
	} else if (!strcmp(s, "silent"))
		silent = true;
	else if (!strcmp(s, "answers"))
		silent = false;
	else if (!strcmp(s, "link-bit-lost"))
		link_bit_lost = true;
	else if (!strcmp(s, "training"))
		training = true;
	else if (!strcmp(s, "restart"))
		restarting = true;
	else if (!strcmp(s, "choice-failed"))
		choice_failed = true;
	else if (!strcmp(s, "choice-failed-once"))
		choice_failed_once = true;
	else if (!strcmp(s, "slave"))
		slave = true;
	else if (!strcmp(s, "partner-half"))
		partner_half = true;
	else if (!strcmp(s, "set-slave"))
		set_role = CTL1000_ENABLE_MASTER;
	else if (!strcmp(s, "no-link-bit"))
		no_link_bit = true;
	else if (!strcmp(s, "interrupts"))
		phydev->polled = false;
	else if (!strcmp(s, "forced"))
		phydev->autoneg = AUTONEG_DISABLE;
	else if (!strcmp(s, "poll"))
		poll(phydev);
	else
		abort();
}

static void print_statistics(struct phy_device *phydev)
{
#ifdef STATISTICS
	uint8_t names[8][ETH_GSTRING_LEN];
	u64 values[8];

	rtl8211f_get_strings(phydev, names[0]);
	rtl8211f_get_stats(phydev, NULL, values);
	printf("statistics");
	for (int i = 0; i < rtl8211f_get_sset_count(phydev); i++)
		printf(" %s %llu", (char *)names[i], (unsigned long long)values[i]);
	puts("");
#else
	(void)phydev;
#endif
}

int main(int argc, char **argv)
{
	struct rtl821x_priv priv = {0};
	struct phy_device phydev = { .priv = &priv, .polled = true, .is_gigabit_capable = true, .state = PHY_NOLINK,
				     .autoneg = AUTONEG_ENABLE, .speed = -1, .duplex = -1 };

	for (int i = 1; i < argc; i++)
		step(&phydev, argv[i]);
	print_statistics(&phydev);
	return 0;
}
