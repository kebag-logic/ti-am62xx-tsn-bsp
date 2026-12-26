// SPDX-License-Identifier: Apache-2.0
// The DP83867 driver's ID check (ethcap-patches/0059) from probe to the polls, compiled on the host against a model
// of the chip on the MDIO bus. test-dp83867-id-check.py extracts the functions unchanged from the kernel tree into
// extracted.inc, once with 0059 and once without (WITHOUT_0059), and compares what the two write.
//
// Prints one line per event: every register write, every ID read, each log line, the reset line, each step's result.
#include <errno.h>
#include <linux/mdio.h>
#include <linux/mii.h>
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
#define min(a, b) ((a) < (b) ? (a) : (b))
#define EPROBE_DEFER 517
#define GFP_KERNEL 0
#define HZ 100
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define jiffies_to_msecs(j) ((unsigned int)((j) * 1000 / HZ))
#define usleep_range(a, b) ((void)0)
#define PHY_INTERRUPT_DISABLED 0
#define PHY_INTERRUPT_ENABLED 1
#define PHY_ALWAYS_CALL_SUSPEND 8
#define phydev_info(p, ...) printf("log info " __VA_ARGS__)
#define phydev_warn(p, ...) printf("log warn " __VA_ARGS__)
#define phydev_err(p, ...) printf("log err " __VA_ARGS__)
#define dev_warn_ratelimited(d, ...) printf("log warn " __VA_ARGS__)
#define devm_kzalloc(dev, size, flags) calloc(1, size)
#define phy_interrupt_is_valid(p) ((p)->irq > 0)
#define phy_interface_is_rgmii(p) true
#define phy_may_wakeup(p) false
#define phy_interface_zero(i) ((void)0)
#define phy_scan_fixups(p) 0

struct gpio_desc;
struct ethtool_ops { bool wol_enabled; };
struct net_device { struct ethtool_ops *ethtool; };
struct device { void *of_node; };
struct mdio_device { struct device dev; };
struct phy_device;
struct phy_driver {
	u32 phy_id_mask, flags;
	int (*soft_reset)(struct phy_device *);
	int (*config_init)(struct phy_device *);
	int (*config_intr)(struct phy_device *);
	int (*suspend)(struct phy_device *);
	int (*disable_autonomous_eee)(struct phy_device *);
};
struct phy_device {
	void *priv;
	const struct phy_driver *drv;
	struct net_device *attached_dev;
	struct mdio_device mdio;
	u32 phy_id;
	int irq, autoneg, link, interrupts, possible_interfaces;
	bool suspended, wol_enabled, autonomous_eee_disabled;
};

// ---- the chip: its ID, and how its next reads fail
static u32 chip_id;
static bool reset_line, boot_training, int_output;
static int probe_error;                  // what the device tree's own set-up returns
static char faults[16];                  // the next ID reads: x no answer, l a bit late, e a bit early, h half, E error
static int fault_at;
static bool silent;                      // answers nothing
static bool wakes_after_reset;           // a silent chip answers again after a pulse on its reset line
static u16 reg[32];
static u16 rgmii_delays;
static unsigned long jiffies = 1000;

static u64 ktime_get_ns(void) { static u64 ns; return ns += 1000; }

static int id_read(u32 r)
{
	u16 right = r == MII_PHYSID1 ? chip_id >> 16 : chip_id & 0xffff;
	char fault = fault_at < (int)sizeof(faults) ? faults[fault_at] : 0;

	if (r == MII_PHYSID2 && fault)
		fault_at++;
	switch (silent ? 'x' : fault) {
	case 'x': return 0xffff;
	case 'l': return right >> 1 | 0x8000;
	case 'e': return (u16)(right << 1 | 1);
	case 'h': return r == MII_PHYSID1 ? right : 0xffff;
	case 'E': return -EIO;
	default:  return right;
	}
}

static int phy_read(struct phy_device *p, u32 r)
{
	int v;

	(void)p;
	if (r != MII_PHYSID1 && r != MII_PHYSID2)
		return silent ? 0xffff : reg[r];
	v = id_read(r);
	printf("id-read %u %x\n", r, v);
	return v;
}

static int phy_write(struct phy_device *p, u32 r, u16 v)
{
	(void)p;
	printf("write %u %04x\n", r, v);
	if (!silent)
		reg[r] = v;
	return 0;
}

static int phy_modify(struct phy_device *p, u32 r, u16 mask, u16 set)
{
	return phy_write(p, r, (phy_read(p, r) & ~mask) | set);
}

static int phy_read_mmd(struct phy_device *p, int dev, u32 r)
{
	(void)p; (void)r;
	return silent ? 0xffff : dev == MDIO_MMD_AN ? 0 : rgmii_delays;
}

static int phy_write_mmd(struct phy_device *p, int dev, u32 r, u16 v)
{
	(void)p;
	printf("write-mmd %d %x %04x\n", dev, r, v);
	return 0;
}

static int phy_modify_mmd(struct phy_device *p, int dev, u32 r, u16 mask, u16 set)
{
	(void)mask;
	return phy_write_mmd(p, dev, r, set);
}

static bool phy_id_compare(u32 id1, u32 id2, u32 mask) { return !((id1 ^ id2) & mask); }
static bool phy_device_has_reset(struct phy_device *p) { (void)p; return reset_line; }
static void phy_device_reset(struct phy_device *p, int value)
{
	static int line;

	(void)p;
	if (!reset_line)
		return;
	printf("reset-line %d\n", value);
	if (line && !value && wakes_after_reset)
		silent = false;
	line = value;
}

static bool of_property_read_bool(void *node, const char *name)
{
	(void)node;
	return !strcmp(name, "kebag-logic,boot-training") && boot_training;
}

static int genphy_restart_aneg(struct phy_device *p) { return phy_modify(p, MII_BMCR, 0, BMCR_ANENABLE | BMCR_ANRESTART); }
static int genphy_suspend(struct phy_device *p) { return phy_modify(p, MII_BMCR, 0, BMCR_PDOWN); }
static int phy_config_aneg(struct phy_device *p) { return phy_write(p, MII_ADVERTISE, 0x0101); }
static int phy_init_hw(struct phy_device *phydev);

struct dp83867_private;
static int dp83867_of_init(struct phy_device *phydev);
static int dp83867_int_poll_probe(struct phy_device *phydev) { (void)phydev; return probe_error; }
static int dp83867_int_output_set(struct phy_device *p, u16 bits) { return phy_write(p, 0x1e, bits); }
static int dp83867_int_output_powerup(struct phy_device *p) { return phy_modify(p, MII_BMCR, BMCR_PDOWN, 0); }

#include "extracted.inc"

static int dp83867_of_init(struct phy_device *phydev)
{
	struct dp83867_private *dp83867 = phydev->priv;

	dp83867->rx_id_delay = 6;
	dp83867->tx_id_delay = 7;
	dp83867->int_output = int_output;
	return 0;
}

// the driver's config_init, which 0059 does not change: some writes, and the end of a pending set-up
static int config_init(struct phy_device *phydev)
{
	struct dp83867_private *dp83867 = phydev->priv;

	phy_write(phydev, MII_DP83867_PHYCTRL, 0x5048);
	if (!silent)
		rgmii_delays = 0x76;
	dp83867->wedge_polls = 0;
	dp83867->wedge_setup_pending = false;
	return 0;
}

// ---- phylib's steps around the driver
static const struct phy_driver driver = {
	.phy_id_mask = 0xfffffff0,
#ifdef WITHOUT_0059
	.soft_reset = dp83867_phy_reset,
#else
	.soft_reset = dp83867_soft_reset,
#endif
	.config_init = config_init,
	.config_intr = dp83867_config_intr,
	.suspend = dp83867_suspend,
};
static struct ethtool_ops ethtool;
static struct net_device eth0 = { &ethtool };

static void probe(struct phy_device *phydev)
{
	int ret;

	puts("step probe");
	phy_device_reset(phydev, 0);
	ret = dp83867_probe(phydev);
	if (!ret)
		phydev->drv->config_intr(phydev);    // phy_probe: phy_disable_interrupts
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

static int attach(struct phy_device *phydev)
{
	int ret;

	puts("step attach");
	phydev->attached_dev = &eth0;
	ret = phy_init_hw(phydev);
	if (ret) {                                   // phy_attach_direct: phy_detach
		phy_suspend(phydev);
		phydev->attached_dev = NULL;
		phy_device_reset(phydev, 1);
	}
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
	return ret;
}

static void poll(struct phy_device *phydev, int n)
{
	int physts, id;

	while (n--) {
		puts("step poll");
		jiffies += HZ;
		physts = silent ? 0xffff : 0xac02;
		phydev->link = !silent;
		id = dp83867_mdio_check(phydev);
		dp83867_mdio_wedge(phydev, physts, id);
		printf("link %d\n", phydev->link);
	}
}

// harness ID FAULTS STEPS [reset] [train] [int-output] [wakes] [defer]
// STEPS: p probe, a attach, o poll, S the chip goes silent, A it answers
int main(int argc, char **argv)
{
	struct phy_device phydev = { .drv = &driver, .phy_id = 0x2000a231, .irq = -1, .autoneg = AUTONEG_ENABLE };

	chip_id = strtoul(argv[1], NULL, 16);
	strncpy(faults, argv[2], sizeof(faults) - 1);
	for (int i = 4; i < argc; i++) {
		reset_line |= !strcmp(argv[i], "reset");
		boot_training |= !strcmp(argv[i], "train");
		int_output |= !strcmp(argv[i], "int-output");
		wakes_after_reset |= !strcmp(argv[i], "wakes");
		if (!strcmp(argv[i], "defer"))
			probe_error = -EPROBE_DEFER;
	}
	for (const char *s = argv[3]; *s; s++) {
		switch (*s) {
		case 'p': probe(&phydev); break;
		case 'a': attach(&phydev); break;
		case 'o': poll(&phydev, 1); break;
		case 'S': silent = true; break;
		case 'A': silent = false; break;
		}
	}
	return 0;
}
