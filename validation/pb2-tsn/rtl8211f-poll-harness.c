// SPDX-License-Identifier: Apache-2.0
// The polls of an RTL8211F (ethcap-patches/0066), compiled on the host against a model of the chip's link registers.
// test-rtl8211f-poll.py extracts the driver's functions and phylib's unchanged from the kernel tree into extracted.inc.
//
// The model has one link and the six registers that a poll reads. BMSR keeps a loss, and STAT1000 a conflict of master
// and slave, until the register is read. A fault replaces the nth read of a poll, whatever register that is.
//
// Each line of the input is a run of its own, each word of it a step. Prints one line per event at the MAC and one per
// poll, then "end".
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
#define dev_warn_ratelimited(dev, format, ...) printf("log " format, ##__VA_ARGS__)
#define phydev_err(p, format, ...) printf("log " format, ##__VA_ARGS__)
#define phydev_warn(p, format, ...) printf("log " format, ##__VA_ARGS__)

enum { PHY_NOLINK, PHY_RUNNING, PHY_ERROR };
struct mdio_device { int dev; };
struct phy_device {
	void *priv;
	struct mdio_device mdio;
	bool polled, is_gigabit_capable;
	int state, link, autoneg, autoneg_complete, speed, duplex, pause, asym_pause;
	int master_slave_get, master_slave_state;
	u32 lp_advertising;             // STAT1000 above, LPA below: phylib's conversion is not the subject
};

// ---- the chip
struct model { bool up, slave, restarting, training, conflict; int speed, duplex; u16 role_set, lpa; };
static struct model chip;
static bool latched_down, latched_conflict, silent;

// what goes wrong in the next poll
enum kind { VALUE, MISSED, LATE, EARLY, OTHER, OTHER_LATE };
static struct { int nth, kind, value; } faults[8];
static struct { int nth; char step[16]; } changes[4];   // the chip changes just before the nth read, or after a shorter poll
static int fault_count, change_count, reads;
static int read_of[32];

static u16 physr(void)
{
	if (!chip.up)
		return 0;
	// bit 2 is the link bit in U-Boot's driver, which this one does not use
	return (chip.speed == 1000 ? 0x20 : chip.speed == 100 ? 0x10 : 0) | (chip.duplex ? 8 : 0) | 4 |
	       (chip.speed == 1000 && !chip.slave ? 0x800 : 0);
}

static u16 bmsr(void)
{
	u16 value = 0x7949;             // what the chip can do; autonegotiation incomplete, no link

	if (chip.up)
		value |= (chip.training ? 0 : BMSR_ANEGCOMPLETE) | (latched_down ? 0 : BMSR_LSTATUS);
	latched_down = !chip.up;
	return value;
}

static u16 stat1000(void)
{
	static unsigned int idle_errors;        // it may differ at each read
	u16 value = latched_conflict || chip.conflict ? LPA_1000MSFAIL : 0;

	latched_conflict = false;
	if (chip.up && chip.speed == 1000)
		value |= LPA_1000LOCALRXOK | LPA_1000REMRXOK | LPA_1000FULL | (chip.slave ? 0 : LPA_1000MSRES) | (++idle_errors & 3);
	return value;
}

static u16 chip_read(u32 reg)
{
	switch (reg) {
	case MII_BMCR:     return BMCR_ANENABLE | BMCR_SPEED1000 | BMCR_FULLDPLX | (chip.restarting ? BMCR_ANRESTART : 0);
	case MII_BMSR:     return bmsr();
	case MII_CTRL1000: return ADVERTISE_1000FULL | chip.role_set;
	case MII_STAT1000: return stat1000();
	case MII_LPA:      return chip.up ? LPA_LPACK | ADVERTISE_CSMA | chip.lpa : 0;
	case MII_RESV2:    return physr();
	default:           abort();
	}
}

static void change_chip(const char *s);

static int phy_read(struct phy_device *p, u32 reg)
{
	int nth = ++reads;

	(void)p;
	read_of[reg]++;
	for (int i = 0; i < change_count; i++)
		if (changes[i].nth == nth)
			change_chip(changes[i].step);
	if (silent)
		return 0xffff;
	for (int i = 0; i < fault_count; i++) {
		if (faults[i].nth != nth)
			continue;
		puts("fault");
		switch (faults[i].kind) {
		case MISSED:     return 0xffff;                           // the chip did not see it: its latches stay
		case OTHER:      return chip_read(faults[i].value);       // that register answers
		case OTHER_LATE: return (chip_read(faults[i].value) << 1 | 1) & 0xffff;
		case LATE:       return (chip_read(reg) << 1 | faults[i].value) & 0xffff;
		case EARLY:      return chip_read(reg) >> 1 | faults[i].value << 15;
		default:         chip_read(reg); return faults[i].value;
		}
	}
	return chip_read(reg);
}

// ---- what phylib's functions need
static bool phy_polling_mode(struct phy_device *p) { return p->polled; }
#define linkmode_zero(mode) ((mode) = 0)
#define mii_stat1000_mod_linkmode_lpa_t(mode, value) ((mode) = ((mode) & 0xffff) | ((value) & (LPA_1000FULL | LPA_1000HALF)) << 16)
#define mii_lpa_mod_linkmode_lpa_t(mode, value) ((mode) = ((mode) & 0xffff0000) | ((value) & ~LPA_SLCT))

// what the partner offers, as LPA and STAT1000 said it: not a mode after a downshift
static void phy_resolve_aneg_linkmode(struct phy_device *p)
{
	p->speed = p->lp_advertising >> 16 ? 1000 : 100;
	p->duplex = p->lp_advertising >> 16 || p->lp_advertising & LPA_100FULL;
	p->pause = !!(p->lp_advertising & LPA_PAUSE_CAP);
	p->asym_pause = !!(p->lp_advertising & LPA_PAUSE_ASYM);
}

static int genphy_read_status_fixed(struct phy_device *p) { p->speed = 100; p->duplex = 1; return 0; }
static void ethtool_puts(uint8_t **data, const char *name) { strcpy((char *)*data, name); *data += ETH_GSTRING_LEN; }

#include "extracted.inc"

// ---- phylib's phy_check_link_status and the MAC
static void poll(struct phy_device *phydev)
{
	int ret;

	reads = 0;
	memset(read_of, 0, sizeof(read_of));
	ret = phydev->state == PHY_ERROR ? 0 : READ_STATUS(phydev);
	for (int i = 0; i < change_count; i++)
		if (changes[i].nth > reads)
			change_chip(changes[i].step);
	fault_count = change_count = 0;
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
	printf("poll link %d speed %d duplex %d pause %d%d role %d set %d partner %x reads %d:", phydev->link, phydev->speed,
	       phydev->duplex, phydev->pause, phydev->asym_pause, phydev->master_slave_state, phydev->master_slave_get,
	       phydev->lp_advertising, reads);
	for (int i = 0; i < 32; i++)
		if (read_of[i])
			printf(" %d*%d", i, read_of[i]);
	puts("");
}

static void change_chip(const char *s)
{
	int a, b;

	if (sscanf(s, "up=%d,%d", &a, &b) == 2) {
		chip.up = true;
		chip.speed = a;
		chip.duplex = b;
		chip.conflict = false;
	} else if (!strcmp(s, "down")) {
		chip.up = false;
		latched_down = true;
	} else if (!strcmp(s, "drop"))          // lost and back between two polls; with up= after it, at another mode
		latched_down = true;
	else if (!strcmp(s, "slave") || !strcmp(s, "master"))
		chip.slave = s[0] == 's';
	else if (!strcmp(s, "restart") || !strcmp(s, "restarted"))
		chip.restarting = !s[7];
	else if (!strcmp(s, "training"))        // autonegotiation not complete, while the link bit still shows a link
		chip.training = true;
	else if (!strcmp(s, "conflict"))        // both ends want the same role, until up=
		chip.conflict = true;
	else if (!strcmp(s, "conflict-once"))
		latched_conflict = true;
	else if (!strcmp(s, "silent") || !strcmp(s, "answers"))
		silent = s[0] == 's';
	else if (sscanf(s, "role-set=%i", &a) == 1)
		chip.role_set = a;
	else if (sscanf(s, "partner=%i", &a) == 1)
		chip.lpa = a;
	else
		abort();
}

static void step(struct phy_device *phydev, const char *s)
{
	int a, b, c;

	if (sscanf(s, "bad=%d,%d,%i", &a, &b, &c) == 3) {
		faults[fault_count].nth = a;
		faults[fault_count].kind = b;
		faults[fault_count++].value = c;
	} else if (sscanf(s, "at=%d,%15s", &a, changes[change_count].step) == 2)
		changes[change_count++].nth = a;
	else if (!strcmp(s, "open-again")) {    // eth0 closed and opened
		phydev->link = 0;
		phydev->state = PHY_NOLINK;
	} else if (!strcmp(s, "interrupts"))
		phydev->polled = false;
	else if (!strcmp(s, "forced") || !strcmp(s, "negotiated"))
		phydev->autoneg = s[0] == 'n' ? AUTONEG_ENABLE : AUTONEG_DISABLE;
	else if (!strcmp(s, "poll"))
		poll(phydev);
	else
		change_chip(s);
}

static void print_statistics(struct phy_device *phydev)
{
#ifdef STATISTICS
	uint8_t names[2][ETH_GSTRING_LEN];
	u64 values[2];

	if (rtl8211f_get_sset_count(phydev) != 1)
		abort();
	rtl8211f_get_strings(phydev, names[0]);
	rtl8211f_get_stats(phydev, NULL, values);
	printf("statistics %s %llu\n", (char *)names[0], (unsigned long long)values[0]);
#endif
}

int main(void)
{
	static char line[4096];

	while (fgets(line, sizeof(line), stdin)) {
		struct rtl821x_priv priv = { 0 };
		struct phy_device phydev = { .priv = &priv, .polled = true, .is_gigabit_capable = true, .state = PHY_NOLINK,
					     .autoneg = AUTONEG_ENABLE, .speed = -1, .duplex = -1 };

		chip = (struct model){ .lpa = LPA_100FULL };
		latched_down = true;
		latched_conflict = silent = false;
		fault_count = change_count = 0;
		for (char *s = strtok(line, " \n"); s; s = strtok(NULL, " \n"))
			step(&phydev, s);
		print_statistics(&phydev);
		puts("end");
	}
	return 0;
}
