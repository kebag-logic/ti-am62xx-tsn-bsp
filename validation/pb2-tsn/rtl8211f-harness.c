// SPDX-License-Identifier: Apache-2.0
// The RTL8211F's set-up (ethcap-patches/0060) from probe to attach, compiled on the host against a model of the
// chip's registers. test-rtl8211f.py extracts the functions unchanged from the kernel tree into extracted.inc.
//
// The model knows what the public kernel source names: the page select (0x1f), PHYCR1 and PHYCR2, the delay and
// wake-up pages. What the source does not say is an option: whether a soft reset restores the EEE bit.
//
// Prints one line per event: every register write with its page, each log line, each step's result, the registers.
#include <errno.h>
#include <linux/mii.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint16_t u16;
typedef uint32_t u32;
#define BIT(n) (1UL << (n))
#define GENMASK(h, l) (((~0UL) << (l)) & (~0UL >> (8 * sizeof(long) - 1 - (h))))
#define FIELD_PREP(mask, value) (((value) << __builtin_ctzl(mask)) & (mask))
#define GFP_KERNEL 0
#define PHY_INTERRUPT_DISABLED 0
#define PHY_INTERRUPT_ENABLED 1
#define PHY_ALWAYS_CALL_SUSPEND 8
#define IS_ERR(p) false
#define PTR_ERR(p) 0
#define ERR_PTR(e) (e)
#define str_enable_disable(v) ((v) ? "enable" : "disable")
#define str_enabled_disabled(v) ((v) ? "enabled" : "disabled")
#define dev_err_probe(d, e, ...) (e)
// the kernel's %pe prints an error's name: the text up to it is enough here
#define phydev_err(p, format, ...) printf("log err " format, ##__VA_ARGS__)
#define phydev_warn(p, format, ...) printf("log warn " format, ##__VA_ARGS__)
#define phydev_dbg(p, ...) ((void)0)
#define dev_err(d, ...) ((void)0)
#define devm_kzalloc(dev, size, flags) calloc(1, size)
#define devm_clk_get_optional_enabled(dev, name) NULL
#define clk_disable_unprepare(clk) ((void)0)
#define phy_interrupt_is_valid(p) false
#define device_property_read_bool(d, name) false
#define device_set_wakeup_capable(d, on) ((void)0)
#define devm_pm_set_wake_irq(d, irq) ((void)0)
#define device_may_wakeup(d) false
#define phy_may_wakeup(p) false
#define phy_interface_zero(i) ((void)0)
#define phy_scan_fixups(p) 0

enum { PHY_INTERFACE_MODE_RGMII, PHY_INTERFACE_MODE_RGMII_ID, PHY_INTERFACE_MODE_RGMII_RXID, PHY_INTERFACE_MODE_RGMII_TXID };

struct clk;
struct ethtool_ops { bool wol_enabled; };
struct net_device { struct ethtool_ops *ethtool; };
struct device { void *of_node; };
struct mdio_device { struct device dev; };
struct phy_device;
struct phy_driver {
	u32 phy_id, flags;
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
	int irq, autoneg, interrupts, interface, possible_interfaces;
	bool suspended, wol_enabled, autonomous_eee_disabled;
};

// ---- the chip
#define PAGE_SELECT 0x1f
#define INTERRUPT_PAGE 0xa42            // where the driver writes the interrupt sources
static u32 chip_id;
static bool silent;
static char faults[16];                 // the next ID reads: x no answer, l a bit late, h half an answer, E error
static int fault_at;
static int page;
static u16 low[16];                     // registers 0 to 15, the same on each page
static struct { int page; u32 reg; u16 value; } paged[64];
static int paged_count;
static bool reset_restores_eee, eee_stuck, aldps_stuck;
static char properties[256];            // the device tree's, each between spaces

static u16 *cell(int at, u32 r)
{
	if (r < 16)
		return &low[r];
	for (int i = 0; i < paged_count; i++) {
		if (paged[i].page == at && paged[i].reg == r)
			return &paged[i].value;
	}
	paged[paged_count].page = at;
	paged[paged_count].reg = r;
	return &paged[paged_count++].value;
}

static int id_read(u32 r)
{
	u16 right = r == MII_PHYSID1 ? chip_id >> 16 : chip_id & 0xffff;
	char fault = fault_at < (int)sizeof(faults) ? faults[fault_at] : 0;

	if (r == MII_PHYSID2 && fault)
		fault_at++;
	switch (fault) {
	case 'x': return 0xffff;
	case 'l': return right >> 1 | 0x8000;
	case 'h': return r == MII_PHYSID1 ? right : 0xffff;
	case 'E': return -EIO;
	default:  return right;
	}
}

static int read_reg(u32 r)
{
	if (r == MII_PHYSID1 || r == MII_PHYSID2) {
		int v = silent ? 0xffff : id_read(r);

		printf("id-read %u %x\n", r, v);
		return v;
	}
	return silent ? 0xffff : r == PAGE_SELECT ? page : *cell(page, r);
}

static int write_reg(u32 r, u16 v)
{
	if (r == PAGE_SELECT) {
		printf("page %x\n", v);
		if (!silent)
			page = v;
		return 0;
	}
	printf("write %x.%u %04x\n", page, r, v);
	if (silent)
		return 0;
	if (r == MII_BMCR && v & BMCR_RESET) {
		v &= ~BMCR_RESET;
		if (reset_restores_eee)
			*cell(0, RTL8211F_PHYCR2_REG) |= PHY_EEE_BIT;
	}
	if (page == 0 && r == RTL8211F_PHYCR2_REG && eee_stuck)
		v |= PHY_EEE_BIT;
	if (page == 0 && r == RTL8211F_PHYCR1_REG && aldps_stuck)
		v |= ALDPS_BIT;
	*cell(page, r) = v;
	return 0;
}

static int phy_read(struct phy_device *p, u32 r) { (void)p; return read_reg(r); }
static int phy_write(struct phy_device *p, u32 r, u16 v) { (void)p; return write_reg(r, v); }

static int phy_modify_changed(struct phy_device *p, u32 r, u16 mask, u16 set)
{
	int old = phy_read(p, r), new = (old & ~mask) | set;

	if (old < 0 || new == old)
		return old < 0 ? old : 0;
	return phy_write(p, r, new) ?: 1;
}

static int phy_modify(struct phy_device *p, u32 r, u16 mask, u16 set)
{
	int ret = phy_modify_changed(p, r, mask, set);

	return ret < 0 ? ret : 0;
}

static int phy_set_bits(struct phy_device *p, u32 r, u16 set) { return phy_modify(p, r, 0, set); }

static int phy_write_paged(struct phy_device *p, int at, u32 r, u16 v)
{
	int before = phy_read(p, PAGE_SELECT);

	phy_write(p, PAGE_SELECT, at);
	phy_write(p, r, v);
	return phy_write(p, PAGE_SELECT, before);
}

static int phy_modify_paged_changed(struct phy_device *p, int at, u32 r, u16 mask, u16 set)
{
	int before = phy_read(p, PAGE_SELECT), ret;

	phy_write(p, PAGE_SELECT, at);
	ret = phy_modify_changed(p, r, mask, set);
	phy_write(p, PAGE_SELECT, before);
	return ret;
}

static int phy_modify_paged(struct phy_device *p, int at, u32 r, u16 mask, u16 set)
{
	int ret = phy_modify_paged_changed(p, at, r, mask, set);

	return ret < 0 ? ret : 0;
}

static int phy_read_paged(struct phy_device *p, int at, u32 r)
{
	(void)p;
	return silent ? 0xffff : *cell(at, r);
}

static int phy_poll_reset(struct phy_device *p) { return phy_read(p, MII_BMCR) & BMCR_RESET ? -ETIMEDOUT : 0; }
static int genphy_setup_forced(struct phy_device *p) { (void)p; return 0; }
static int genphy_suspend(struct phy_device *p) { return phy_modify(p, MII_BMCR, 0, BMCR_PDOWN); }

static bool of_property_read_bool(void *node, const char *name)
{
	char spaced[64];

	(void)node;
	snprintf(spaced, sizeof(spaced), " %s ", name);
	return strstr(properties, spaced);
}

// phy_device_reset is the reset line, which this driver leaves to phylib
static void phy_device_reset(struct phy_device *p, int value) { (void)p; (void)value; }

#include "extracted.inc"

// ---- phylib's steps around the driver
static const struct phy_driver driver = {
	.phy_id = 0x001cc916,
	.flags = PHY_ALWAYS_CALL_SUSPEND,
	.config_init = CONFIG_INIT,
	.config_intr = rtl8211f_config_intr,
	.suspend = rtl8211f_suspend,
	.disable_autonomous_eee = rtl8211f_disable_autonomous_eee,
};
static struct ethtool_ops ethtool;
static struct net_device eth0 = { &ethtool };

static void probe(struct phy_device *phydev)
{
	int ret;

	puts("step probe");
	ret = rtl8211f_probe(phydev);
	if (!ret)
		phydev->drv->config_intr(phydev);    // phy_probe: phy_disable_interrupts
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

static void attach(struct phy_device *phydev)
{
	int ret;

	puts("step attach");
	phydev->attached_dev = &eth0;
	ret = phy_init_hw(phydev);
	if (ret) {                                   // phy_attach_direct: phy_detach
		phy_suspend(phydev);
		phydev->attached_dev = NULL;
	}
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

static void registers(void)
{
	printf("registers page %x phycr1 %04x phycr2 %04x txcr %04x rxcr %04x wol %04x iner %04x\n", page,
	       *cell(0, RTL8211F_PHYCR1), *cell(0, RTL8211F_PHYCR2), *cell(RTL8211F_RGMII_PAGE, RTL8211F_TXCR),
	       *cell(RTL8211F_RGMII_PAGE, RTL8211F_RXCR), *cell(RTL8211F_WOL_PAGE, RTL8211F_WOL_SETTINGS_EVENTS),
	       *cell(INTERRUPT_PAGE, RTL821x_INER));
}

// harness ID FAULTS STEPS [option or device tree property]...
// STEPS: p probe, a attach, S the chip goes silent, A it answers
int main(int argc, char **argv)
{
	struct phy_device phydev = { .drv = &driver, .phy_id = 0x001cc916, .irq = -1, .autoneg = AUTONEG_ENABLE,
				     .interface = PHY_INTERFACE_MODE_RGMII_RXID };

	chip_id = strtoul(argv[1], NULL, 16);
	strncpy(faults, argv[2], sizeof(faults) - 1);
	strcpy(properties, " ");
	low[MII_BMCR] = BMCR_ANENABLE;
	// a chip as strapped or as a loader left it: all this patch and the driver must turn round
	*cell(0, RTL8211F_PHYCR1) = 0x0210 | RTL8211F_ALDPS_PLL_OFF | RTL8211F_ALDPS_ENABLE | RTL8211F_ALDPS_XTAL_OFF;
	*cell(0, RTL8211F_PHYCR2) = 0x0043 | RTL8211F_PHYCR2_PHY_EEE_ENABLE;
	*cell(RTL8211F_RGMII_PAGE, RTL8211F_TXCR) = RTL8211F_TX_DELAY;
	*cell(RTL8211F_WOL_PAGE, RTL8211F_WOL_SETTINGS_EVENTS) = RTL8211F_WOL_EVENT_MAGIC;
	*cell(INTERRUPT_PAGE, RTL821x_INER) = RTL8211F_INER_LINK_STATUS;
	for (int i = 4; i < argc; i++) {
		reset_restores_eee |= !strcmp(argv[i], "reset-restores-eee");
		eee_stuck |= !strcmp(argv[i], "eee-stuck");
		aldps_stuck |= !strcmp(argv[i], "aldps-stuck");
		strcat(strcat(properties, argv[i]), " ");
	}
	registers();
	for (const char *s = argv[3]; *s; s++) {
		switch (*s) {
		case 'p': probe(&phydev); break;
		case 'a': attach(&phydev); break;
		case 'S': silent = true; break;
		case 'A': silent = false; break;
		}
	}
	registers();
	return 0;
}
