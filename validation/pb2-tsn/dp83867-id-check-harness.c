// SPDX-License-Identifier: Apache-2.0
// The DP83867 driver's ID check (ethcap-patches/0059) from probe to the polls, compiled on the host against a model
// of the chip on the MDIO bus. test-dp83867-id-check.py extracts the functions unchanged from the kernel tree into
// extracted.inc, once with 0059 and once without (WITHOUT_0059), and compares what the two write.
//
// Prints one line per event: every register write on the bus, those that select an extended (MMD) register included,
// every ID read, each sleep and log line, the reset line, each step's result.
#include <errno.h>
#include <linux/ethtool.h>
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
#define ARRAY_SIZE(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define EPROBE_DEFER 517
#define GFP_KERNEL 0
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((long)(p))
#define ERR_PTR(e) ((void *)(long)(e))
#define HZ 100
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define jiffies_to_msecs(j) ((unsigned int)((j) * 1000 / HZ))
#define usleep_range(a, b) printf("sleep %d us\n", a)
#define msleep(a) printf("sleep %d ms\n", a)
#define atomic_read(a) (*(a))
#define PHY_POLL -1
#define PHY_INTERRUPT_DISABLED 0
#define PHY_INTERRUPT_ENABLED 1
#define PHY_ALWAYS_CALL_SUSPEND 8
#define PHY_INTERFACE_MODE_SGMII 4
#define PHY_INTERFACE_MODE_RGMII_ID 8
#define PHY_INTERFACE_MODE_RGMII_RXID 9
#define PHY_INTERFACE_MODE_RGMII_TXID 10
#define GPIOD_IN 1
// include/dt-bindings/net/ti-dp83867.h
#define DP83867_PHYCR_FIFO_DEPTH_4_B_NIB 1
#define DP83867_RGMIIDCTL_2_00_NS 7
#define DP83867_CLK_O_SEL_REF_CLK 0xc
#define DP83867_CLK_O_SEL_OFF 0xffffffff
#define phydev_info(p, ...) printf("log info " __VA_ARGS__)
#define phydev_warn(p, ...) printf("log warn " __VA_ARGS__)
#define phydev_err(p, ...) printf("log err " __VA_ARGS__)
#define phydev_err_probe(p, err, ...) (printf("log err " __VA_ARGS__), err)
#define dev_warn_ratelimited(d, ...) printf("log warn " __VA_ARGS__)
#define devm_kzalloc(dev, size, flags) calloc(1, size)
#define kfree(p) ((void)(p))
#define phy_interrupt_is_valid(p) ((p)->irq > 0)
#define phy_interface_is_rgmii(p) true
#define phy_can_wakeup(p) false
#define device_may_wakeup(d) false
#define phy_interface_zero(i) ((void)0)
#define phy_scan_fixups(p) 0
#define phy_disable_eee(p) ((void)0)     // only what is advertised later: no access

struct gpio_desc { int unused; };
struct nvmem_cell;
struct ethtool_ops { bool wol_enabled; };
struct net_device { struct ethtool_ops *ethtool; };
struct device_node { int unused; };
struct device { struct device_node *of_node; };
struct mdio_device { struct device dev; };
struct phy_device;
struct phy_driver {
	u32 phy_id, phy_id_mask, flags;
	int (*soft_reset)(struct phy_device *);
	int (*config_init)(struct phy_device *);
	int (*config_intr)(struct phy_device *);
	int (*suspend)(struct phy_device *);
	void (*get_wol)(struct phy_device *, struct ethtool_wolinfo *);
	int (*disable_autonomous_eee)(struct phy_device *);
};
struct phy_device {
	void *priv;
	const struct phy_driver *drv;
	struct net_device *attached_dev;
	struct mdio_device mdio;
	u32 phy_id;
	int irq, autoneg, link, interrupts, interface, mdix_ctrl, possible_interfaces;
	bool suspended, wol_enabled, autonomous_eee_disabled;
};

// ---- the PHY's node in the device tree: "name" or "name=value"
static char **props;
static int props_n;

static const char *property(const char *name)
{
	size_t n = strlen(name);

	for (int i = 0; i < props_n; i++)
		if (!strncmp(props[i], name, n) && (!props[i][n] || props[i][n] == '='))
			return props[i] + n;
	return NULL;
}

static bool of_property_present(struct device_node *node, const char *name) { (void)node; return property(name); }
static bool of_property_read_bool(struct device_node *node, const char *name) { (void)node; return property(name); }
static int of_property_read_u32(struct device_node *node, const char *name, u32 *out)
{
	const char *p = property(name);

	(void)node;
	if (!p || !*p)
		return -EINVAL;
	*out = strtoul(p + 1, NULL, 0);
	return 0;
}
static struct nvmem_cell *of_nvmem_cell_get(struct device_node *n, const char *name) { (void)n; (void)name; return ERR_PTR(-ENOENT); }
static void *nvmem_cell_read(struct nvmem_cell *c, size_t *len) { (void)c; (void)len; return ERR_PTR(-EIO); }
static void nvmem_cell_put(struct nvmem_cell *c) { (void)c; }

// ---- the chip: its ID, how its next reads fail, and a DP83867's registers (SNLS484J)
static u32 chip_id;
static char faults[32];                  // the next ID reads: r right, x no answer, h half an answer, E error,
static int fault_at;                     // b another ID, l or L a bit late, e or d a bit early; right when none is left
static bool silent;                      // answers nothing
static bool wakes_after_reset;           // a silent chip answers again after a pulse on its reset line
static bool gpio_defers;                 // the INT pin's GPIO has no driver yet
static u16 reg[32], mmd[32][0x10000];
static u16 mmd_dev, mmd_reg;             // what registers 13 and 14 select
static unsigned long jiffies = 1000;

#define CFG3 0x1e
#define CTRL 0x1f
#define CFG3_INT_OE 0x80
#define CFG3_FORCE_INTERRUPT 0x40

static u64 ktime_get_ns(void) { static u64 ns; return ns += 1000; }

static void power_on_values(void)
{
	memset(reg, 0, sizeof(reg));
	memset(mmd, 0, sizeof(mmd));
	reg[MII_BMCR] = 0x1140;
	reg[MII_ADVERTISE] = 0x01e1;
	reg[MII_CTRL1000] = 0x0300;
	reg[0x10] = 0x5048;
	reg[CFG3] = 0x0002;
	mmd[MDIO_MMD_VEND2][0x32] = 0x00d0;
	mmd[MDIO_MMD_VEND2][0x86] = 0x0077;
	mmd[MDIO_MMD_AN][MDIO_AN_EEE_ADV] = 0x0006;
}

static int id_read(u32 r)
{
	u16 right = r == MII_PHYSID1 ? chip_id >> 16 : chip_id & 0xffff;
	char fault = fault_at < (int)sizeof(faults) ? faults[fault_at] : 0;

	if (r == MII_PHYSID2 && fault)
		fault_at++;
	switch (silent ? 'x' : fault) {
	case 'x': return 0xffff;
	case 'b': return r == MII_PHYSID1 ? 0x0141 : 0x0cc2;
	// a bit late or early, the bit shifted in the released bus's 1 or driven 0
	case 'l': return (u16)(right << 1 | 1);
	case 'L': return (u16)(right << 1);
	case 'e': return right >> 1 | 0x8000;
	case 'd': return right >> 1;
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
		return silent ? 0xffff : r == MII_MMD_DATA ? mmd[mmd_dev][mmd_reg] : reg[r];
	v = id_read(r);
	printf("id-read %u %x\n", r, v);
	return v;
}

static int phy_write(struct phy_device *p, u32 r, u16 v)
{
	static bool data;                // register 14 holds the MMD register's value, not its number

	(void)p;
	printf("write %u %04x\n", r, v);
	if (silent)
		return 0;
	if (r == MII_MMD_CTRL) {
		mmd_dev = v & MII_MMD_CTRL_DEVAD_MASK;
		data = v & MII_MMD_CTRL_NOINCR;
	} else if (r == MII_MMD_DATA) {
		*(data ? &mmd[mmd_dev][mmd_reg] : &mmd_reg) = v;
	} else if (r == CTRL && v & 0x8000) {
		power_on_values();
	} else if (r != CTRL) {
		reg[r] = r == MII_BMCR ? v & ~BMCR_ANRESTART : v;
	}
	return 0;
}

static int phy_modify(struct phy_device *p, u32 r, u16 mask, u16 set)
{
	int old = phy_read(p, r);
	u16 new = (old & ~mask) | set;

	return old < 0 ? old : new == old ? 0 : phy_write(p, r, new);
}

// phylib's way to an extended register: 13 the device, 14 the register, 13 data (mmd_phy_indirect)
static void mmd_select(struct phy_device *p, int dev, u32 r)
{
	phy_write(p, MII_MMD_CTRL, dev);
	phy_write(p, MII_MMD_DATA, r);
	phy_write(p, MII_MMD_CTRL, dev | MII_MMD_CTRL_NOINCR);
}

static int phy_read_mmd(struct phy_device *p, int dev, u32 r)
{
	mmd_select(p, dev, r);
	return phy_read(p, MII_MMD_DATA);
}

static int phy_write_mmd(struct phy_device *p, int dev, u32 r, u16 v)
{
	mmd_select(p, dev, r);
	return phy_write(p, MII_MMD_DATA, v);
}

static int phy_modify_mmd(struct phy_device *p, int dev, u32 r, u16 mask, u16 set)
{
	int old = phy_read_mmd(p, dev, r);
	u16 new = (old & ~mask) | set;

	return old < 0 ? old : new == old ? 0 : phy_write_mmd(p, dev, r, new);
}

#define phy_set_bits_mmd(p, dev, r, bits) phy_modify_mmd(p, dev, r, 0, bits)
#define phy_clear_bits_mmd(p, dev, r, bits) phy_modify_mmd(p, dev, r, bits, 0)

// the INT/PWDN pin: asserted when CFG3 makes it an output and forces it
static struct gpio_desc int_pin;
static struct gpio_desc *devm_gpiod_get(struct device *dev, const char *name, int flags)
{
	(void)dev; (void)name; (void)flags;
	return gpio_defers ? ERR_PTR(-EPROBE_DEFER) : &int_pin;
}
static int gpiod_get_value_cansleep(struct gpio_desc *pin)
{
	(void)pin;
	return !silent && reg[CFG3] & CFG3_INT_OE && reg[CFG3] & CFG3_FORCE_INTERRUPT;
}

static bool phy_id_compare(u32 id1, u32 id2, u32 mask) { return !((id1 ^ id2) & mask); }
static bool phy_device_has_reset(struct phy_device *p) { (void)p; return property("reset-gpios"); }
static void phy_device_reset(struct phy_device *p, int value)
{
	static int line;

	if (!phy_device_has_reset(p))
		return;
	printf("reset-line %d\n", value);
	if (line && !value) {
		power_on_values();
		silent &= !wakes_after_reset;
	}
	line = value;
}

static int genphy_restart_aneg(struct phy_device *p) { return phy_modify(p, MII_BMCR, BMCR_ISOLATE, BMCR_ANENABLE | BMCR_ANRESTART); }
static int genphy_suspend(struct phy_device *p) { return phy_modify(p, MII_BMCR, 0, BMCR_PDOWN); }
static int phy_config_aneg(struct phy_device *p) { return phy_modify(p, MII_ADVERTISE, 0x01e0, 0x0100); }
static int phy_init_hw(struct phy_device *phydev);
static int dp83867_phy_reset(struct phy_device *phydev);
static void phy_ethtool_get_wol(struct phy_device *p, struct ethtool_wolinfo *wol) { p->drv->get_wol(p, wol); }
static int dp83867_int_poll = 1;         // the module parameter's default

#include "extracted.inc"

// ---- phylib's steps around the driver
static const struct phy_driver driver = {
	.phy_id = DP83867_PHY_ID,
	.phy_id_mask = 0xfffffff0,
#ifdef WITHOUT_0059
	.soft_reset = dp83867_phy_reset,
#else
	.soft_reset = dp83867_soft_reset,
#endif
	.config_init = dp83867_config_init,
	.config_intr = dp83867_config_intr,
	.suspend = dp83867_suspend,
	.get_wol = dp83867_get_wol,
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

static void detach(struct phy_device *phydev)
{
	phy_suspend(phydev);
	phydev->attached_dev = NULL;
	phy_device_reset(phydev, 1);
}

static void attach(struct phy_device *phydev)
{
	int ret;

	puts("step attach");
	phydev->attached_dev = &eth0;
	ret = phy_init_hw(phydev);
	if (ret)
		detach(phydev);                      // phy_attach_direct's error path
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

static void poll(struct phy_device *phydev)
{
	int physts, id;

	puts("step poll");
	jiffies += HZ;
	physts = silent ? 0xffff : 0xac02;
	phydev->link = !silent;
	id = dp83867_mdio_check(phydev);
	dp83867_mdio_wedge(phydev, physts, id);
	printf("link %d\n", phydev->link);
}

// harness ID FAULTS STEPS [wakes] [defer] [PROPERTY[=VALUE]]...
// STEPS: p probe, a attach, o poll, d detach, S the chip goes silent
int main(int argc, char **argv)
{
	struct device_node node = { 0 };
	struct phy_device phydev = { .drv = &driver, .phy_id = DP83867_PHY_ID, .irq = PHY_POLL, .autoneg = AUTONEG_ENABLE,
				     .interface = PHY_INTERFACE_MODE_RGMII_ID, .mdio.dev.of_node = &node };

	chip_id = strtoul(argv[1], NULL, 16);
	strncpy(faults, argv[2], sizeof(faults) - 1);
	props = argv + 4;
	props_n = argc - 4;
	wakes_after_reset = property("wakes");
	gpio_defers = property("defer");
	power_on_values();
	for (const char *s = argv[3]; *s; s++) {
		switch (*s) {
		case 'p': probe(&phydev); break;
		case 'a': attach(&phydev); break;
		case 'o': poll(&phydev); break;
		case 'd': puts("step detach"); detach(&phydev); break;
		case 'S': silent = true; break;
		}
	}
	return 0;
}
