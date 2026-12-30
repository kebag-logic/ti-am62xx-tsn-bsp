// SPDX-License-Identifier: Apache-2.0
// A PHY driver's own read of the partner's modes, for every value STAT1000 can have (stat1000_table.py).
//
// The driver's function and phylib's genphy_read_lpa come unchanged from the kernel tree, in table.inc. OWN(phydev) is
// the driver's, and HELD its count of held polls. It must do what phylib's does, but for a STAT1000 value that is no answer: there it reads once more.
//
// verdict() and expected() say what is right a second time, without the driver's masks. Prints the first case that is
// not so and exits with 1.
#include <errno.h>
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
#define dev_warn_ratelimited(dev, ...) ((void)(dev), warnings++)
#define phydev_err(p, ...) ((void)(p), errors++)

enum { OLD = 7 };                       // the partner's modes from before the call
struct mdio_device { int dev; };
struct modes { int stat1000, lpa; };            // what the two conversions were given last
struct phy_device {
	void *priv;
	struct mdio_device mdio;
	int link, autoneg, autoneg_complete, is_gigabit_capable, speed, duplex, pause, asym_pause;
	int master_slave_state;
	struct modes *lp_advertising;
};

// ---- the bus: STAT1000 gives stat[0], then stat[1]; the reads are noted in order
static int stat[2], lpa_value, errors, warnings;
static struct { int count, reg[8]; } reads;

static int phy_read(struct phy_device *p, u32 reg)
{
	int nth = 0;

	(void)p;
	for (int i = 0; i < reads.count; i++)
		nth += reads.reg[i] == (int)reg;
	if (reads.count == ARRAY_SIZE(reads.reg) || (reg == MII_STAT1000 && nth >= 2)) {
		puts("a third read of STAT1000, or no end of reads");
		exit(1);
	}
	reads.reg[reads.count++] = reg;
	switch (reg) {
	case MII_STAT1000: return stat[nth];
	case MII_LPA:      return lpa_value;
	case MII_CTRL1000: return ADVERTISE_1000FULL;
	default:           abort();
	}
}

static void linkmode_zero(struct modes *m) { *m = (struct modes){0}; }
static void mii_stat1000_mod_linkmode_lpa_t(struct modes *m, u32 value) { m->stat1000 = value; }
static void mii_lpa_mod_linkmode_lpa_t(struct modes *m, u32 value) { m->lpa = value; }

#include "table.inc"

// ---- one call
struct outcome {
	int ret, errors, link, held;
	struct modes modes;
	int count, reg[8];
};

static struct outcome call(int (*read_lpa)(struct phy_device *), int first, int second, int lpa, int flags)
{
	struct modes modes = {OLD, OLD};
	PRIV priv = {0};
	struct phy_device phydev = { .priv = &priv, .link = 1, .autoneg = flags & 1 ? AUTONEG_ENABLE : AUTONEG_DISABLE,
				     .autoneg_complete = !!(flags & 2), .is_gigabit_capable = !!(flags & 4),
				     .lp_advertising = &modes };
	struct outcome o;

	stat[0] = first;
	stat[1] = second;
	lpa_value = lpa;
	errors = warnings = 0;
	memset(&reads, 0, sizeof(reads));
	o.ret = read_lpa(&phydev);
	o.errors = errors;
	o.link = phydev.link;
	o.held = priv.HELD;
	o.modes = modes;
	o.count = reads.count;
	memcpy(o.reg, reads.reg, sizeof(o.reg));
	return o;
}

static void show(const char *who, const struct outcome *o)
{
	printf("  %s: returns %d, link %d, held %d, error lines %d, modes from 0x%04x and 0x%04x, reads", who, o->ret,
	       o->link, o->held, o->errors, o->modes.stat1000, o->modes.lpa);
	for (int i = 0; i < o->count; i++)
		printf(" %d", o->reg[i]);
	puts("");
}

static void same(struct outcome mine, struct outcome right, const char *what, int first, int second, int lpa, int flags)
{
	if (!memcmp(&mine, &right, sizeof(mine)))
		return;
	printf("%s: STAT1000 %#x, then %#x, LPA %#x, flags %d\n", what, first, second, lpa, flags);
	show("driver", &mine);
	show("right ", &right);
	exit(1);
}

// ---- what is right, in plain numbers
enum verdict { BUS_ERROR, GOOD, REAL_FAULT, NO_ANSWER };

static enum verdict verdict(int word)
{
	if (word < 0)
		return BUS_ERROR;
	if (word < 32768)                       // the fault bit is the highest of the 16
		return GOOD;
	if (word / 256 % 4)                     // the two reserved bits, 9 and 8, are 0 in every answer
		return NO_ANSWER;
	return word / 1024 % 4 ? REAL_FAULT : NO_ANSWER;        // no fault without the partner's offer, bits 11 and 10
}

static struct outcome expected(int first, int second, int lpa)
{
	struct outcome o = { .link = 1, .modes = {OLD, OLD}, .count = 1, .reg = {MII_STAT1000} };
	bool again = verdict(first) == NO_ANSWER;
	int word = again ? second : first;

	if (again)
		o.reg[o.count++] = MII_STAT1000;
	switch (verdict(word)) {
	case BUS_ERROR:
		o.ret = word;
		return o;
	case REAL_FAULT:
		o.ret = -ENOLINK;
		o.errors = 1;
		return o;
	default:
		break;
	}
	if (again) {                            // held: no link at this poll, and no modes of the partner
		o.ret = o.held = 1;
		o.link = 0;
		o.modes = (struct modes){0, 0};
		return o;
	}
	o.modes.stat1000 = word;
	o.reg[o.count++] = MII_LPA;
	if (lpa < 0)
		o.ret = lpa;
	else
		o.modes.lpa = lpa;
	return o;
}

int main(void)
{
	static const int some[] = {0, 0x3c00, 0x7800, 0x8000, 0xbc00, 0x8001, 0x8400, 0x8800, 0xf001, 0xf801, 0x8803, 0x8100, 0x8200,
				   0xfffe, 0xffff, -EIO};
	static const int partner[] = {0, 0x4441, 0xffff, -EIO};
	enum { ALL_SET = 7 };
	unsigned long n = 0;

	for (int w = -1; w < 65536; w++) {
		int word = w < 0 ? -EIO : w;

		for (unsigned i = 0; i < ARRAY_SIZE(some); i++, n += 2) {
			same(call(OWN, word, some[i], 0x4441, ALL_SET), expected(word, some[i], 0x4441),
			     "first value", word, some[i], 0x4441, ALL_SET);
			same(call(OWN, some[i], word, 0x4441, ALL_SET), expected(some[i], word, 0x4441),
			     "second value", some[i], word, 0x4441, ALL_SET);
		}
		// where the first value is good, and wherever STAT1000 is not looked at: as phylib, call for call
		for (int flags = 0; flags <= ALL_SET; flags++) {
			for (unsigned i = 0; i < ARRAY_SIZE(partner); i++, n++) {
				if (flags != ALL_SET || verdict(word) == GOOD || word < 0)
					same(call(OWN, word, 0x3c00, partner[i], flags),
					     call(genphy_read_lpa, word, 0x3c00, partner[i], flags),
					     "not as phylib", word, 0x3c00, partner[i], flags);
			}
			same(call(OWN, 0x3c00, 0x3c00, word, flags), call(genphy_read_lpa, 0x3c00, 0x3c00, word, flags),
			     "not as phylib", 0x3c00, 0x3c00, word, flags);
			n++;
		}
	}
	printf("%lu calls\n", n);
	return 0;
}
