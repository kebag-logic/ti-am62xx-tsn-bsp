// SPDX-License-Identifier: Apache-2.0
// davinci_mdio's manual mode and mdio-bitbang, compiled on the host by test-mdio-manual-timing.py from a kernel
// tree, against a model of the bus between the CPU and the MDIO module and of a clause 22 PHY.
//
// mdio-manual-timing-extracted.inc holds, unchanged from the tree: davinci_mdio's MANUAL_IF bit definitions, its
// manual-mode accessors and their mdiobb_ops; mdio-bitbang's delays and its clause 22 read and write.
//
// The bus: CPU time advances by ndelay() and by MMIO. A write is posted: the CPU goes on after POST_NS, and the
// write reaches the module REQ_NS later plus a random extra delay of up to the run's congestion. A read reaches the
// module REQ_NS after it is issued, never before an earlier write (accesses to one device arrive in order), and the
// CPU has its value RESP_NS after that. The pins follow MANUAL_IF when a write reaches the module.
//
// The PHY (IEEE 802.3 22.2.4.5): it samples MDIO at each MDC rising edge, needs 32 preamble ones, decodes ST, OP,
// PHYAD and REGAD, drives the second turnaround bit and the data of a read, and takes the data of a write. Its MDIO
// output changes TCO_NS after the rising edge that launches it (DP83867: 0-10 ns; 802.3 22.3.4 allows 300 ns).
//
// Each run (400 reads, one write after every 8) prints one line: "R|variant|congestion|tco|reads|ok|right|left|ffff|
// other|writes_ok|edges_min|edges_max|high_min|low_min|sample_min|setup_min|hold_min|read_ns|readback_warnings|
// host_edges|pin_edges|early|late". Values are classified as one bit early (right), one bit late (left), 0xffff or
// other; edges are the MDC rising edges of one read; times are in ns at the pins (read_ns: CPU time of one read);
// host_edges and pin_edges count the rising edges mdio-bitbang asked for and those at the pins over the run; early
// and late count the samples that saw the PHY's output for an earlier or a later rising edge than the last one.
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define __iomem
#define BIT(n) (1UL << (n))
#define EXPORT_SYMBOL(s)
#define container_of(p, type, member) ((type *)((char *)(p) - offsetof(type, member)))
#include <stddef.h>
struct module;
#define THIS_MODULE ((struct module *)0)
struct device { int unused; };
struct mdiobb_ctrl;
struct mdiobb_ops {
	struct module *owner;
	void (*set_mdc)(struct mdiobb_ctrl *ctrl, int level);
	void (*set_mdio_dir)(struct mdiobb_ctrl *ctrl, int output);
	void (*set_mdio_data)(struct mdiobb_ctrl *ctrl, int value);
	int (*get_mdio_data)(struct mdiobb_ctrl *ctrl);
};
struct mdiobb_ctrl { const struct mdiobb_ops *ops; u8 op_c22_read, op_c22_write; };
struct mii_bus { void *priv; u32 phy_ignore_ta_mask; };
struct davinci_mdio_regs { u32 manualif; };
struct davinci_mdio_data {
	struct mdiobb_ctrl bb_ctrl;
	struct davinci_mdio_regs __iomem *regs;
	struct device *dev;
	u32 manualif;
};
static int readback_warnings;
#define dev_warn_ratelimited(d, ...) ((void)(d), ++readback_warnings)
static int test_bit(int nr, const unsigned long *addr) { return (int)((*addr >> nr) & 1); }

// ---- the bus and the pins -------------------------------------------------------------------------------------
#define REQ_NS 75.0
#define RESP_NS 75.0
#define POST_NS 5.0
static double now;                       // CPU time
static double last_arrival;              // the last access to reach the module
static double congestion;                // a write's extra delay: up to this
static double tco;                       // the PHY's MDC-to-MDIO output delay
static u32 module_reg;                   // MANUAL_IF at the module (MDCLK_O, OE, PIN as written)
static u32 rng = 2463534242u;

static double random_delay(void)
{
	rng ^= rng << 13;
	rng ^= rng >> 17;
	rng ^= rng << 5;
	return congestion * (double)(rng % 1000u) / 999.0;
}

// the PHY
static struct {
	int ones, state, bits, op, adr, reg, cell;
	u32 shift;
	u16 regs[32];
	bool drive_prev, drive_new;          // its MDIO driver: before and after change_at
	int val_prev, val_new;
	double change_at;
} phy;
enum { IDLE, ST, HEADER, TA_READ, DATA_READ, TA_WRITE, DATA_WRITE };
#define PHYAD 0

static bool phy_driving(double at) { return at >= phy.change_at ? phy.drive_new : phy.drive_prev; }
static int phy_value(double at) { return at >= phy.change_at ? phy.val_new : phy.val_prev; }

static int line_at(double at)
{
	if (module_reg & BIT(1)) {
		return (int)(module_reg & 1);
	}
	if (phy_driving(at)) {
		return phy_value(at);
	}
	return 1;                            // the pull-up
}

static void phy_output(double at, bool drive, int val)
{
	phy.drive_prev = phy_driving(at);
	phy.val_prev = phy_value(at);
	phy.drive_new = drive;
	phy.val_new = val;
	phy.change_at = at + tco;
}

// one MDC rising edge at the PHY
static void phy_rising(double at)
{
	int in = line_at(at);
	switch (phy.state) {
	case IDLE:
		if (in) {
			phy.ones++;
		} else if (phy.ones >= 32) {
			phy.state = ST;
		} else {
			phy.ones = 0;
		}
		return;
	case ST:
		phy.ones = 0;
		phy.state = in ? HEADER : IDLE;
		phy.bits = 0;
		phy.shift = 0;
		return;
	case HEADER:
		phy.shift = phy.shift << 1 | (u32)in;
		if (++phy.bits < 12) {
			return;
		}
		phy.op = (int)(phy.shift >> 10);
		phy.adr = (int)(phy.shift >> 5 & 31);
		phy.reg = (int)(phy.shift & 31);
		phy.state = phy.adr != PHYAD ? IDLE : phy.op == 2 ? TA_READ : phy.op == 1 ? TA_WRITE : IDLE;
		phy.cell = 0;
		return;
	case TA_READ:                        // the first turnaround bit: launch the second, a zero
		phy_output(at, true, 0);
		phy.state = DATA_READ;
		return;
	case DATA_READ:
		if (phy.cell < 16) {
			phy_output(at, true, phy.regs[phy.reg] >> (15 - phy.cell) & 1);
			phy.cell++;
			return;
		}
		phy_output(at, false, 1);
		phy.state = IDLE;
		return;
	case TA_WRITE:
		if (++phy.cell == 2) {
			phy.state = DATA_WRITE;
			phy.cell = 0;
			phy.shift = 0;
		}
		return;
	case DATA_WRITE:
		phy.shift = phy.shift << 1 | (u32)in;
		if (++phy.cell == 16) {
			phy.regs[phy.reg] = (u16)phy.shift;
			phy.state = IDLE;
		}
		return;
	}
}

// timing at the pins
static double t_mdc, t_data = -1e9, t_rise = -1e9;
static double high_min, low_min, sample_min, setup_min, hold_min;
static int edges, pin_edges, host_edges, early, late, host_mdc;
static double rise_times[128];
static bool host_drives_edge;            // the last rising edge sampled the host's data

static void reach_module(double at, u32 v)
{
	u32 old = module_reg;
	if ((v ^ old) & (BIT(0) | BIT(1))) {
		if (host_drives_edge && at - t_rise < hold_min) {
			hold_min = at - t_rise;
		}
		t_data = at;
	}
	module_reg = v;
	if ((v ^ old) & BIT(2)) {
		if (v & BIT(2)) {
			if (at - t_mdc < low_min) {
				low_min = at - t_mdc;
			}
			host_drives_edge = (v & BIT(1)) != 0;
			if (host_drives_edge && at - t_data < setup_min) {
				setup_min = at - t_data;
			}
			t_rise = at;
			if (edges < (int)(sizeof rise_times / sizeof rise_times[0])) {
				rise_times[edges] = at;
			}
			edges++;
			pin_edges++;
			phy_rising(at);
		} else if (at - t_mdc < high_min) {
			high_min = at - t_mdc;
		}
		t_mdc = at;
	}
}

static void writel(u32 v, u32 __iomem *addr)
{
	(void)addr;
	double at = now + REQ_NS + random_delay();
	if (at <= last_arrival) {
		at = last_arrival + 1;
	}
	last_arrival = at;
	reach_module(at, v);
	now += POST_NS;
}

static bool sampling;                    // the next read is mdio-bitbang's sample of MDIO

static u32 readl(const u32 __iomem *addr)
{
	(void)addr;
	double at = now + REQ_NS;
	if (at <= last_arrival) {
		at = last_arrival + 1;
	}
	last_arrival = at;
	now = at + RESP_NS;
	if (sampling && at - t_rise < sample_min) {
		sample_min = at - t_rise;
	}
	if (sampling && edges > 0 && edges <= (int)(sizeof rise_times / sizeof rise_times[0])) {
		int seen = -1;                   // the last rising edge whose output the PHY has put on MDIO
		for (int j = 0; j < edges; ++j) {
			if (rise_times[j] + tco <= at) {
				seen = j;
			}
		}
		early += seen < edges - 1;
		late += seen > edges - 1;
	}
	return (module_reg & ~1u) | (u32)line_at(at);
}

static void ndelay(unsigned long ns) { now += (double)ns; }

#include "mdio-manual-timing-extracted.inc"

// the rising edges mdio-bitbang asks for
static void (*set_mdc_tree)(struct mdiobb_ctrl *ctrl, int level);
static void count_mdc(struct mdiobb_ctrl *ctrl, int level)
{
	host_edges += level && !host_mdc;
	host_mdc = level;
	set_mdc_tree(ctrl, level);
}

// get_mdio_data is the only accessor that samples
static int sample_mdio(struct mdiobb_ctrl *ctrl)
{
	sampling = true;
	int v = davinci_get_mdio_data(ctrl);
	sampling = false;
	return v;
}

static int classify(u16 got, u16 want)
{
	if (got == want) {
		return 0;
	}
	if (got == 0xffff) {
		return 3;
	}
	for (int p = 15; p >= 0; --p) {
		u16 low = (u16)((1u << (p + 1)) - 1);
		if (got == (u16)((want & ~low) | (((want << 1) | 1) & low))) {
			return 2;                    // one bit late from bit p: the PHY one MDC edge ahead
		}
		if (got == (u16)((want & ~low) | ((want >> 1) & low))) {
			return 1;                    // one bit early: the sample before the PHY's output
		}
	}
	return 4;
}

int main(void)
{
	static const double congestions[] = {0, 500, 2000};
	static const double tcos[] = {10, 300};
	struct mdiobb_ops ops = davinci_mdiobb_ops;
	ops.get_mdio_data = sample_mdio;
	set_mdc_tree = ops.set_mdc;
	ops.set_mdc = count_mdc;
	for (unsigned c = 0; c < sizeof congestions / sizeof congestions[0]; ++c) {
		for (unsigned k = 0; k < sizeof tcos / sizeof tcos[0]; ++k) {
			struct davinci_mdio_regs regs = {0};
			struct davinci_mdio_data data = {.regs = &regs};
			struct mii_bus bus = {.priv = &data.bb_ctrl};
			data.bb_ctrl.ops = &ops;
			data.bb_ctrl.op_c22_read = MDIO_READ;
			data.bb_ctrl.op_c22_write = MDIO_WRITE;
			memset(&phy, 0, sizeof phy);
			phy.change_at = -1;
			phy.val_prev = phy.val_new = 1;
			module_reg = 0;
			now = last_arrival = t_mdc = 0;
			t_data = t_rise = -1e9;
			congestion = congestions[c];
			tco = tcos[k];
			high_min = low_min = sample_min = setup_min = hold_min = 1e9;
			readback_warnings = 0;
			pin_edges = host_edges = early = late = host_mdc = 0;
			int count[5] = {0}, writes_ok = 0, edges_min = 1 << 30, edges_max = 0, reads = 0;
			double read_ns = 0;
			for (int n = 0; n < 400; ++n) {
				int reg = n % 32;
				phy.regs[reg] = (u16)(0xa5c3u * (unsigned)(n + 1) ^ 0x1140u);
				u16 want = phy.regs[reg];
				edges = 0;
				double start = now;
				int got = mdiobb_read_c22(&bus, PHYAD, reg);
				read_ns += now - start;
				reads++;
				edges_min = edges < edges_min ? edges : edges_min;
				edges_max = edges > edges_max ? edges : edges_max;
				count[classify((u16)got, want)]++;
				if (n % 8 == 7) {
					u16 value = (u16)(0x2281u + (unsigned)n);
					mdiobb_write_c22(&bus, PHYAD, 0x14, value);
					writes_ok += phy.regs[0x14] == value;
				}
				now += 2000;             // the gap between transactions
			}
			printf("R|%s|%.0f|%.0f|%d|%d|%d|%d|%d|%d|%d|%d|%d|%.0f|%.0f|%.0f|%.0f|%.0f|%.0f|%d|%d|%d|%d|%d\n",
			       VARIANT, congestion, tco, reads, count[0], count[1], count[2], count[3], count[4], writes_ok,
			       edges_min, edges_max, high_min, low_min, sample_min, setup_min, hold_min, read_ns / reads,
			       readback_warnings, host_edges, pin_edges, early, late);
		}
	}
	return 0;
}
