// SPDX-License-Identifier: Apache-2.0
// The polls of an RTL8211F (ethcap-patches/0066 and 0067), compiled on the host against a model of the chip's link registers.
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
#define clamp(v, low, high) ((v) < (low) ? (low) : (v) > (high) ? (high) : (v))
#define ERR_PTR(e) ((void *)(long)(e))
#define dev_warn_ratelimited(dev, format, ...) printf("log " format, ##__VA_ARGS__)
#define phydev_err(p, format, ...) printf("log " format, ##__VA_ARGS__)
// the kernel's %pe prints an error's name
#define phydev_warn(p, format, ...) printf("log " format, ##__VA_ARGS__)

// one poll a second
#define HZ 1000
static unsigned long jiffies;
#define time_before(a, b) ((long)((a) - (b)) < 0)

#define MDIO_MMD_AN 7
#define MDIO_AN_EEE_ADV 60
#define MDIO_EEE_100TX 2
#define MDIO_EEE_1000T 4
#define EEE_REGISTER 31                  // where the model keeps MMD 7.60: a poll reads no register 31

enum { PHY_NOLINK, PHY_RUNNING, PHY_ERROR };
struct mdio_device { int dev; };
struct phy_device {
	void *priv;
	struct mdio_device mdio;
	bool polled, is_gigabit_capable;
	int state, link, autoneg, autoneg_complete, speed, duplex, pause, asym_pause;
	int master_slave_get, master_slave_set, master_slave_state, mdix;
	u32 lp_advertising, advertising, advertising_eee;
	struct { bool eee_enabled; } eee_cfg;
};

// ---- the chip
static struct { bool up; int speed, duplex; } chip, partner;
static bool silent, restarting, choice_failed, choice_failed_once, no_link_bit;
static bool slave, partner_half;        // this end's role at 1000 Mb/s; the partner offers half duplex there too
static bool latched_down;               // BMSR shows a loss until it is read
static bool link_bit_lost, training;    // one sign of a loss alone: BMSR's link bit, autonegotiation not complete
static int reads[32];                   // of each register, in this poll
static bool reset_line = true, in_reset;
static int resets_needed = 1;           // a silent chip answers again after so many
static int set_ups_lost;                // so many set-ups after a reset fail, though the chip answers
// the chip's offer: registers 4 and 9, and MMD 7.60; and BMCR, which a forced speed is written to
static u16 offer_4, offer_9, offer_eee, bmcr;
static int lost_writes[8], writes;      // these writes of them have no effect, the first one after a reset being 1
static struct { int reg, nth, value; } faults[8];
static int fault_count;

static u16 physr(void)
{
	bool forced = !(bmcr & BMCR_ANENABLE);  // then the link runs at BMCR's mode
	int speed = !forced ? chip.speed : bmcr & BMCR_SPEED1000 ? 1000 : bmcr & BMCR_SPEED100 ? 100 : 10;
	bool full = forced ? bmcr & BMCR_FULLDPLX : chip.duplex;

	if (!chip.up)
		return 0;
	return (speed == 1000 ? 0x20 : speed == 100 ? 0x10 : 0) | (full ? 8 : 0) | (no_link_bit ? 0 : 4) |
	       (speed == 1000 && !slave ? 0x800 : 0);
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
	case MII_BMCR:     return bmcr | (restarting ? BMCR_ANRESTART : 0);
	case MII_BMSR:     return bmsr();
	case MII_ADVERTISE: return offer_4;
	case MII_CTRL1000: return offer_9;
	case EEE_REGISTER: return offer_eee;
	case MII_STAT1000: return stat1000();
	case MII_LPA:      return LPA_100FULL | LPA_LPACK;
	case MII_RESV2:    return physr();
	case MII_PHYSID1:  return 0x001c;
	case MII_PHYSID2:  return 0xc916;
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
// the best mode both ends offer, as the partner said it: not a mode after a downshift
static void phy_resolve_aneg_linkmode(struct phy_device *p) { p->speed = partner.speed; p->duplex = partner.duplex; }
static bool phy_device_has_reset(struct phy_device *p) { (void)p; return reset_line; }

// after a reset the chip offers all it can: 10 Mb/s, half duplex, PAUSE, EEE
static void reset_values(void)
{
	offer_4 = ADVERTISE_ALL | ADVERTISE_CSMA | ADVERTISE_PAUSE_CAP | ADVERTISE_PAUSE_ASYM;
	offer_9 = ADVERTISE_1000FULL | ADVERTISE_1000HALF;
	offer_eee = MDIO_EEE_100TX | MDIO_EEE_1000T;
	bmcr = BMCR_ANENABLE | BMCR_SPEED1000 | BMCR_FULLDPLX;
	writes = 0;
}

// the chip forgets its set-up; its link needs a poll or more to come back
static void phy_device_reset(struct phy_device *p, int value)
{
	(void)p;
	if (in_reset && !value) {
		puts("reset");
		silent = silent && --resets_needed > 0;
		reset_values();
	}
	in_reset = value;
}

// phylib's offer: 100 and 1000 Mb/s full duplex, no PAUSE, no EEE, and the user's role
static u32 linkmode_adv_to_mii_adv_t(u32 mode) { return mode & 0xffff; }
static u32 linkmode_adv_to_mii_ctrl1000_t(u32 mode) { return mode >> 16; }
static u32 linkmode_to_mii_eee_cap1_t(u32 mode) { return mode; }

static void write_offer(u16 *reg, u16 mask, u16 value)
{
	writes++;
	for (int i = 0; i < 8; i++)
		if (lost_writes[i] == writes)
			return;
	if (!silent)
		*reg = (*reg & ~mask) | value;
}

static u16 role_bits(int role)
{
	return role == MASTER_SLAVE_CFG_MASTER_FORCE ? CTL1000_ENABLE_MASTER | CTL1000_AS_MASTER :
	       role == MASTER_SLAVE_CFG_SLAVE_FORCE ? CTL1000_ENABLE_MASTER :
	       role == MASTER_SLAVE_CFG_MASTER_PREFERRED ? CTL1000_PREFER_MASTER : 0;
}

static void write_role(struct phy_device *p)
{
	write_offer(&offer_9, CTL1000_ENABLE_MASTER | CTL1000_AS_MASTER | CTL1000_PREFER_MASTER, role_bits(p->master_slave_set));
}

static void write_modes(u16 mii, u16 gigabit)
{
	write_offer(&offer_4, ADVERTISE_ALL | ADVERTISE_PAUSE_CAP | ADVERTISE_PAUSE_ASYM, mii);
	write_offer(&offer_9, ADVERTISE_1000FULL | ADVERTISE_1000HALF, gigabit);
}

// include/linux/mii.h
static u16 mii_bmcr_encode_fixed(int speed, int duplex)
{
	return (speed == 1000 ? BMCR_SPEED1000 : speed == 100 ? BMCR_SPEED100 : 0) | (duplex ? BMCR_FULLDPLX : 0);
}

static int phy_modify(struct phy_device *p, u32 reg, u16 mask, u16 set)
{
	if (reg != MII_BMCR)
		abort();
	write_offer(&bmcr, mask, set);
	return 0;
}

static int genphy_setup_forced(struct phy_device *p);

// What phylib's genphy_config_aneg writes, each a write that can be lost: 1 EEE, 2 the role if the user set one, then
// registers 4 and 9. A forced speed: 1 the role, then BMCR; 1000 Mb/s still autonegotiates, with that mode alone
// offered: 1 the role, then registers 4 and 9. EEE is left as it is.
static int phy_config_aneg(struct phy_device *p)
{
	puts("offer");
	if (p->autoneg == AUTONEG_ENABLE)
		write_offer(&offer_eee, 0xffff, p->eee_cfg.eee_enabled ? p->advertising_eee : 0);
	write_role(p);
	if (p->autoneg == AUTONEG_ENABLE)
		write_modes(p->advertising, p->advertising >> 16);
	else if (p->speed < 1000)
		return genphy_setup_forced(p);
	else
		write_modes(0, p->duplex ? ADVERTISE_1000FULL : ADVERTISE_1000HALF);
	return 0;
}

static int genphy_restart_aneg(struct phy_device *p) { (void)p; puts("training"); return 0; }
static int phy_read_paged(struct phy_device *p, int page, u32 reg) { abort(); }        // no poll reads another page
static int phy_read_mmd(struct phy_device *p, int dev, u32 reg)
{
	if (dev != MDIO_MMD_AN || reg != MDIO_AN_EEE_ADV)
		abort();
	return phy_read(p, EEE_REGISTER);
}

// The steps of the driver's config_init, which test-rtl8211f.py runs: here they fail as a whole, or not.
static u32 rtl8211f_check_id(struct phy_device *p) { abort(); }
static int rtl8211f_refuse(struct phy_device *p, u32 other) { abort(); }
static int rtl8211f_note_reset_values(struct phy_device *p) { (void)p; return silent ? -EIO : 0; }
static int rtl8211f_disable_pme(struct phy_device *p) { (void)p; return 0; }
static int rtl8211f_config_init(struct phy_device *p) { (void)p; return 0; }
static int rtl8211f_settle_set_up(struct phy_device *p) { (void)p; return set_ups_lost ? -EIO : 0; }
static int phy_init_hw(struct phy_device *p);
static void ethtool_puts(uint8_t **data, const char *name) { strcpy((char *)*data, name); *data += ETH_GSTRING_LEN; }

#include "extracted.inc"

static int phy_init_hw(struct phy_device *p)
{
	int ret = rtl8211f_checked_config_init(p);

	set_ups_lost -= set_ups_lost && !silent;
	puts(ret ? "set-up failed" : "set-up");
	return ret;
}

// eth0 is closed and opened
static void open_again(struct phy_device *phydev)
{
	phydev->link = 0;
	phydev->state = PHY_NOLINK;
	phy_device_reset(phydev, 1);
	phy_device_reset(phydev, 0);
	if (phy_init_hw(phydev)) {
		phydev->state = PHY_ERROR;
		return;
	}
	phy_config_aneg(phydev);
	genphy_restart_aneg(phydev);
}

// ---- phylib's phy_check_link_status and the MAC
static void poll(struct phy_device *phydev)
{
	int ret;

	jiffies += HZ;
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
	printf("registers %x %x %x %x\n", offer_4, offer_9, offer_eee, bmcr);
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
	else if (!strcmp(s, "no-reset-line"))
		reset_line = false;
	else if (sscanf(s, "resets-needed=%d", &a) == 1)
		resets_needed = a;
	else if (sscanf(s, "set-ups-lost=%d", &a) == 1)
		set_ups_lost = a;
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
	else if (sscanf(s, "set-role=%d", &a) == 1) {
		phydev->master_slave_set = a;
		offer_9 |= role_bits(a);
	} else if (!strcmp(s, "eee")) {
		phydev->eee_cfg.eee_enabled = true;
		offer_eee = phydev->advertising_eee = MDIO_EEE_1000T;
	} else if (sscanf(s, "lost-write=%d", &a) == 1) {
		for (b = 0; lost_writes[b]; b++)
			;
		lost_writes[b] = a;
	} else if (!strcmp(s, "writes-take"))
		memset(lost_writes, 0, sizeof(lost_writes));
	else if (!strcmp(s, "open-again"))
		open_again(phydev);
	else if (!strcmp(s, "no-link-bit"))
		no_link_bit = true;
	else if (!strcmp(s, "interrupts"))
		phydev->polled = false;
	else if (sscanf(s, "forced=%d,%d", &a, &b) == 2) {      // as ethtool -s: phylib keeps the mode to write here
		phydev->autoneg = AUTONEG_DISABLE;
		phydev->speed = a;
		phydev->duplex = b;
		phy_config_aneg(phydev);
	} else if (!strcmp(s, "poll"))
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
	struct rtl821x_priv priv = { .id_right = true };
	struct phy_device phydev = { .priv = &priv, .polled = true, .is_gigabit_capable = true, .state = PHY_NOLINK,
				     .autoneg = AUTONEG_ENABLE, .speed = -1, .duplex = -1,
				     .advertising = ADVERTISE_1000FULL << 16 | ADVERTISE_100FULL };

	offer_4 = ADVERTISE_CSMA | ADVERTISE_100FULL;
	offer_9 = ADVERTISE_1000FULL;
	bmcr = BMCR_ANENABLE | BMCR_SPEED1000 | BMCR_FULLDPLX;
	for (int i = 1; i < argc; i++)
		step(&phydev, argv[i]);
	print_statistics(&phydev);
	return 0;
}
