// SPDX-License-Identifier: Apache-2.0
// The RTL8211F's set-up (ethcap-patches/0060) from probe to attach, compiled on the host against a model of the
// chip's registers. test-rtl8211f.py extracts the functions unchanged from the kernel tree into extracted.inc.
//
// The model knows what the public kernel source names: the page select (0x1f), PHYCR1 and PHYCR2, the delay and
// wake-up pages. What the source does not say is an option: whether a soft reset restores the EEE bit.
// Closing the port asserts the PHY's reset, as rev D's tree has it: the next opening finds the power-on values.
//
// Prints one line per event: every register write with its page, each log line, each step's result, the registers.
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
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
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
#define phydev_info(p, format, ...) printf("info " format, ##__VA_ARGS__)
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

enum { PHY_INTERFACE_MODE_RGMII, PHY_INTERFACE_MODE_RGMII_ID, PHY_INTERFACE_MODE_RGMII_RXID, PHY_INTERFACE_MODE_RGMII_TXID,
       PHY_INTERFACE_MODE_SGMII };
#define phy_interface_is_rgmii(p) ((p)->interface <= PHY_INTERFACE_MODE_RGMII_TXID)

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
	int (*probe)(struct phy_device *);
	int (*suspend)(struct phy_device *);
	int (*read_page)(struct phy_device *);
	int (*write_page)(struct phy_device *, int);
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
#define HOME_PAGE 0xa43                 // the page after a reset: here any but 0, the value of an empty field
#define RGMII_PAGE 0xd08                // where the driver sets the delays
#define INTERRUPT_PAGE 0xa42            // where the driver writes the interrupt sources
static u32 chip_id;
static bool silent;
static char faults[16];                 // the next ID reads: x no answer, l a bit late, h half an answer, E error
static int fault_at;
// what goes wrong, counted from 1; 0 for nothing
static int bad_page_read, bad_page_reads = 1;   // that read of the page register, or so many running
static int bad_page_also, page_reads;          // one more read of it that goes wrong, by its number
static unsigned int bad_page_value = 0x8000;
static int bad_phycr1_read, bad_phycr2_read;    // that read of PHYCR1 or PHYCR2 goes wrong
static int bad_delay_read, bad_delay_reads = 1; // that read of the two registers with the RGMII delays, or so many running
static char bad_how = 'x';                      // x no answer, u the bits one place up, d one place down
static unsigned int changes_itself;             // bits of PHYCR2 that a soft reset sets, and that no write clears
static unsigned int reset_clears;               // bits of PHYCR2 that a soft reset clears; a write sets them again
static int lost_home;                           // that write of the home page to the page register has no effect
static int lost_delay_page;                     // the same for the page of the RGMII delays
static int lost_write;                          // that write of another register has no effect
// bits of PHYCR1, PHYCR2 and the delay registers that stay as they are, whatever is written; also at power on
static unsigned int high1, low1, high2, low2, high_tx, low_rx;
static bool reset_line = true, in_reset;
static int page = HOME_PAGE;
static u16 low[16];                     // registers 0 to 15, the same on each page
static struct { int page; u32 reg; u16 value; } paged[64];
static int paged_count;
static bool reset_restores_eee;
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

static bool goes_wrong(int *countdown)
{
	return *countdown && !--*countdown;
}

static u16 misread(u16 right)
{
	switch (bad_how) {
	case 'u': return right << 1 | 1;
	case 'd': return right >> 1;
	default:  return 0xffff;
	}
}

// the countdown is over, for so many reads running
static bool wrong_now(int *countdown, int *running)
{
	if (*countdown > 1) {
		--*countdown;
		return false;
	}
	return *countdown && *running && (*running)--;
}

static int read_reg(u32 r)
{
	if (in_reset)
		puts("access in reset");
	if (r == MII_PHYSID1 || r == MII_PHYSID2) {
		int v = silent ? 0xffff : id_read(r);

		printf("id-read %u %x\n", r, v);
		return v;
	}
	if (silent)
		return 0xffff;
	if (r == PAGE_SELECT) {
		bool wrong = wrong_now(&bad_page_read, &bad_page_reads);

		return wrong | (++page_reads == bad_page_also) ? (int)bad_page_value : page;
	}
	if (r == RTL8211F_PHYCR1_REG && page == HOME_PAGE) {
		puts("phycr1-read");
		if (goes_wrong(&bad_phycr1_read))
			return misread(*cell(page, r));
	}
	if (r == RTL8211F_PHYCR2_REG && page == HOME_PAGE) {
		puts("phycr2-read");
		if (goes_wrong(&bad_phycr2_read))
			return misread(*cell(page, r));
	}
	if (page == RGMII_PAGE) {
		puts("delay-read");
		if (wrong_now(&bad_delay_read, &bad_delay_reads))
			return misread(*cell(page, r));
	}
	return *cell(page, r);
}

static void stuck_bits(void)
{
	u16 *phycr1 = cell(HOME_PAGE, RTL8211F_PHYCR1_REG), *phycr2 = cell(HOME_PAGE, RTL8211F_PHYCR2_REG);

	*phycr1 = (*phycr1 | high1) & ~low1;
	*phycr2 = (*phycr2 | high2) & ~low2;
	*cell(RGMII_PAGE, RTL8211F_TXCR_REG) |= high_tx;
	*cell(RGMII_PAGE, RTL8211F_RXCR_REG) &= ~low_rx;
}

static int write_reg(u32 r, u16 v)
{
	if (in_reset)
		puts("access in reset");
	if (r == PAGE_SELECT) {
		printf("page %x\n", v);
		if (!silent && !(v == HOME_PAGE && goes_wrong(&lost_home)) &&
		    !(v == RGMII_PAGE && goes_wrong(&lost_delay_page)))
			page = v;
		return 0;
	}
	printf("write %x.%u %04x\n", page, r, v);
	if (silent || goes_wrong(&lost_write))
		return 0;
	if (r == MII_BMCR && v & BMCR_RESET) {
		v &= ~BMCR_RESET;
		printf("soft-reset phycr2 %04x\n", *cell(HOME_PAGE, RTL8211F_PHYCR2_REG));
		high2 |= changes_itself;
		*cell(HOME_PAGE, RTL8211F_PHYCR2_REG) &= ~reset_clears;
		if (reset_restores_eee)
			*cell(HOME_PAGE, RTL8211F_PHYCR2_REG) |= PHY_EEE_BIT;
	}
	*cell(page, r) = v;
	stuck_bits();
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

// what the driver's read_page and write_page call, with the bus lock held
#define __phy_read phy_read
#define __phy_write phy_write

// phylib's paged access, through the driver's callbacks: page before, select, access, page before again
static int phy_write_paged(struct phy_device *p, int at, u32 r, u16 v)
{
	int before = p->drv->read_page(p);

	p->drv->write_page(p, at);
	phy_write(p, r, v);
	return p->drv->write_page(p, before);
}

static int phy_modify_paged_changed(struct phy_device *p, int at, u32 r, u16 mask, u16 set)
{
	int before = p->drv->read_page(p), ret;

	p->drv->write_page(p, at);
	ret = phy_modify_changed(p, r, mask, set);
	p->drv->write_page(p, before);
	return ret;
}

static int phy_modify_paged(struct phy_device *p, int at, u32 r, u16 mask, u16 set)
{
	int ret = phy_modify_paged_changed(p, at, r, mask, set);

	return ret < 0 ? ret : 0;
}

static int phy_read_paged(struct phy_device *p, int at, u32 r)
{
	int before = p->drv->read_page(p), ret;

	p->drv->write_page(p, at);
	ret = phy_read(p, r);
	p->drv->write_page(p, before);
	return ret;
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

static void power_on_values(void);

// phylib asserts the reset line after a detach and releases it before an attach: no reset between probe and attach
static void phy_device_reset(struct phy_device *p, int value)
{
	(void)p;
	if (!reset_line)
		return;
	if (in_reset && !value)
		power_on_values();
	in_reset = value;
}

#include "extracted.inc"

// what a reset leaves, chosen so that this patch and the driver must turn all of it round
static void power_on_values(void)
{
	page = HOME_PAGE;
	low[MII_BMCR] = BMCR_ANENABLE;
	*cell(HOME_PAGE, RTL8211F_PHYCR1) = 0x0210 | RTL8211F_ALDPS_PLL_OFF | RTL8211F_ALDPS_ENABLE | RTL8211F_ALDPS_XTAL_OFF;
	*cell(HOME_PAGE, RTL8211F_PHYCR2) = 0x0043 | RTL8211F_PHYCR2_PHY_EEE_ENABLE;
	*cell(RTL8211F_RGMII_PAGE, RTL8211F_TXCR) = 0x0009 | RTL8211F_TX_DELAY;
	*cell(RTL8211F_RGMII_PAGE, RTL8211F_RXCR) = 0x0011;
	*cell(RTL8211F_WOL_PAGE, RTL8211F_WOL_SETTINGS_EVENTS) = 0;
	*cell(INTERRUPT_PAGE, RTL821x_INER) = RTL8211F_INER_LINK_STATUS;
	stuck_bits();
}

// ---- phylib's steps around the driver
// the callbacks as the driver's table names them (test-rtl8211f.py)
static const struct phy_driver driver = {
	.phy_id = 0x001cc916,
	.flags = PHY_ALWAYS_CALL_SUSPEND,
	TABLE_CALLBACKS
};
static struct ethtool_ops ethtool;
static struct net_device eth0 = { &ethtool };

static void probe(struct phy_device *phydev)
{
	int ret;

	puts("step probe");
	ret = phydev->drv->probe(phydev);
	if (!ret)
		phydev->drv->config_intr(phydev);    // phy_probe: phy_disable_interrupts
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

// phy_detach
static void detach(struct phy_device *phydev)
{
	phy_suspend(phydev);
	phydev->attached_dev = NULL;
	phy_device_reset(phydev, 1);
}

// eth0 opens; an open one is closed first
static void attach(struct phy_device *phydev)
{
	int ret;

	if (phydev->attached_dev)
		detach(phydev);
	puts("step attach");
	phydev->attached_dev = &eth0;
	ret = phy_init_hw(phydev);
	if (ret)
		detach(phydev);
	printf("result %d phy_id %08x\n", ret, phydev->phy_id);
}

static void registers(void)
{
	printf("registers page %x phycr1 %04x phycr2 %04x txcr %04x rxcr %04x wol %04x iner %04x\n", page,
	       *cell(HOME_PAGE, RTL8211F_PHYCR1), *cell(HOME_PAGE, RTL8211F_PHYCR2), *cell(RTL8211F_RGMII_PAGE, RTL8211F_TXCR),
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
	for (int i = 4; i < argc; i++) {
		reset_restores_eee |= !strcmp(argv[i], "reset-restores-eee");
		reset_line &= !!strcmp(argv[i], "no-reset-line");
		sscanf(argv[i], "bad-page=%d", &bad_page_read);
		sscanf(argv[i], "bad-page-reads=%d", &bad_page_reads);
		sscanf(argv[i], "bad-page-also=%d", &bad_page_also);
		sscanf(argv[i], "bad-page-value=%x", &bad_page_value);
		sscanf(argv[i], "bad-phycr1=%d", &bad_phycr1_read);
		sscanf(argv[i], "bad-phycr2=%d", &bad_phycr2_read);
		sscanf(argv[i], "bad-delay=%d", &bad_delay_read);
		sscanf(argv[i], "bad-delay-reads=%d", &bad_delay_reads);
		sscanf(argv[i], "bad-how=%c", &bad_how);
		sscanf(argv[i], "changes-itself=%x", &changes_itself);
		sscanf(argv[i], "reset-clears=%x", &reset_clears);
		sscanf(argv[i], "lost-home=%d", &lost_home);
		sscanf(argv[i], "lost-delay-page=%d", &lost_delay_page);
		sscanf(argv[i], "lost-write=%d", &lost_write);
		sscanf(argv[i], "interface=%d", &phydev.interface);
		sscanf(argv[i], "phycr1-high=%x", &high1);
		sscanf(argv[i], "phycr1-low=%x", &low1);
		sscanf(argv[i], "phycr2-high=%x", &high2);
		sscanf(argv[i], "phycr2-low=%x", &low2);
		sscanf(argv[i], "txcr-high=%x", &high_tx);
		sscanf(argv[i], "rxcr-low=%x", &low_rx);
		strcat(strcat(properties, argv[i]), " ");
	}
	power_on_values();
	// a wake-up event a loader left, which the driver clears once, after its first right read of the ID
	*cell(RTL8211F_WOL_PAGE, RTL8211F_WOL_SETTINGS_EVENTS) = RTL8211F_WOL_EVENT_MAGIC;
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
