// SPDX-License-Identifier: Apache-2.0
// A DP83867's status reads with missed and failed MDIO reads (ethcap-patches/0048 to 0050), compiled on the host
// by test-dp83867-mdio-check.py, once with the patched driver and once with the driver without them ("before").
// dp83867-mdio-extracted.inc holds, unchanged from a kernel tree: the driver's defines, private struct and
// read_status path; phylib's genphy_update_link, genphy_read_status, genphy_read_status_fixed,
// genphy_read_master_slave and genphy_read_lpa; and the state machine that reports the link to the MAC:
// phy_check_link_status, phy_process_error, phy_error_precise and _phy_state_machine.
//
// The model (IEEE 802.3 22.2.4, DP83867 datasheet SNLS484J tables 8-1, 8-2, 8-16): BMCR 0x1140 (autonegotiation)
// or a forced speed; BMSR's link bit latches low until read; autonegotiation complete while the link is up; PHYSTS
// speed, duplex and link; CTRL1000, STAT1000 and LPA of a 1000BASE-T link partner. A fault replaces the nth read of
// a register within one poll by a value or an error, so a read added in one driver moves no other fault. A read the
// PHY does not answer returns 0xffff (mdio-bitbang) and reaches nothing in the PHY, unless it is "consumed": the PHY
// did the read (its latch updates) and the host missed the answer. The link can change between polls, or at a read
// within a poll. A poll is one run of _phy_state_machine, and of the error work it triggers; the MAC is told the
// link through phy_link_up and phy_link_down (phylink). The MAC counts good frames received (ethtool
// get_eth_mac_stats, 32 bits): with traffic on, 2000 while the driver sleeps (0050's 250 ms) with the wire up, at any
// speed (a MAC that would count frames of a new duplex). Link changes and BMSR readers can be put in that sleep; a
// driver that does not sleep meets them at the end of the poll.
//
// Each poll prints one line: "T|variant|mode|scenario|tag|step|field=value|...". Every scenario is also run in mode
// "clean", without the faults and link changes marked repairable: the BMCR read 0048 reads again, the BMSR reading
// 0049 reads again or 0050 does not use. The test compares the lines: every scenario is the same with and without the
// patches, except those tagged "repaired" (0048), "debounced" (0049) and "vetoed" (0050), which with the patches are
// the clean scenario. Scenarios tagged "new mode" are the same, and end with the MAC at the speed and duplex the link
// came back at.
//
// The INT/PWDN pin (0055, kebag-logic,int-poll-gpios; SNLS484J tables 8-17, 8-18, 8-26): MICR, ISR (each bit latched
// on its event whether enabled or not, cleared by a read the PHY does) and CFG3; the open-drain pin is low while
// CFG3 INT_OE is set and FORCE_INTERRUPT is, or a latched ISR bit is enabled in MICR. A link change latches the link
// status bit, a link up also autonegotiation complete, a new speed or duplex its own bit. The GPIO line reads the
// pin, active low, or is stuck asserted, stuck deasserted or inverted, or the line is held low. With INT_OE clear the
// pin is a power-down input: held low, it latches BMCR's power-down (0042's model). A soft or hard reset puts CFG3,
// MICR and ISR back to 0. Writes reach an answering PHY only, and can be dropped. phylib queues the next poll after
// the time the driver's get_next_update_time gives (1 s without it); the clock advances by that time, and a poll's
// sleep is not added to it. At every poll that reads nothing over MDIO, with the pin working and no read of the
// scenario replaced, the link, speed and duplex the PHY reported must be the wire's (polls where they are not are
// counted, i1_bad). With the pin, every write is checked: MICR and CFG3 against 0055's five constants, any other
// register against the values 4.0.4 writes there in the modes without the pin (odd_writes); the first access after
// each soft reset is checked (reset_ok, reset_lost when that write is dropped, reset_bad); and each poll phylib asks
// the driver's status at must read nothing over MDIO exactly when the skip condition held as it began (skip_bad).
// The driver's last log line and its error count are in each line. The scenarios above also run in mode "pin off"
// (the pin in the device tree, int_poll 0 at boot), which must give the lines of mode "faults", and in mode "pin"
// (the pin armed), where they must keep that rule and end a "new mode" scenario at the new mode. The scenarios named
// "M..." (pin_scenarios) run in mode "no pin", then in mode "pin". The driver's probe decides whether the pin is
// used; probe_cases runs it in each combination (lines "P|...").
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdarg.h>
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
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define EXPORT_SYMBOL(s)
#define fallthrough __attribute__((fallthrough))
#define MII_BMCR 0x00
#define MII_BMSR 0x01
#define MII_LPA 0x05
#define MII_CTRL1000 0x09
#define MII_STAT1000 0x0a
#define MII_PHYSID2 0x03
#define PHYSTS 0x11
#define MICR 0x12
#define ISR 0x13
#define CFG3 0x1e
#define MICR_SPEED_CHANGED BIT(14)
#define MICR_DUPLEX_CHANGED BIT(13)
#define MICR_AUTONEG_COMPLETE BIT(11)
#define MICR_LINK_CHANGED BIT(10)
#define CFG3_INT_OE BIT(7)
#define CFG3_FORCE_INTERRUPT BIT(6)
#define CFG3_TDR_DONE BIT(1)
#define CFG3_WRITABLE 0xfbc1                // bits 15:11, 9:6, 0 (table 8-26)
#define BMCR_SPEED1000 0x0040
#define BMCR_FULLDPLX 0x0100
#define BMCR_ANRESTART 0x0200
#define BMCR_ANENABLE 0x1000
#define BMCR_PDOWN 0x0800
#define BMCR_SPEED100 0x2000
#define BMSR_LSTATUS 0x0004
#define BMSR_ANEGCOMPLETE 0x0020
#define CTL1000_PREFER_MASTER 0x0400
#define CTL1000_AS_MASTER 0x0800
#define CTL1000_ENABLE_MASTER 0x1000
#define LPA_1000HALF 0x0400
#define LPA_1000FULL 0x0800
#define LPA_1000MSRES 0x4000
#define LPA_1000MSFAIL 0x8000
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
enum {
	MASTER_SLAVE_CFG_UNSUPPORTED, MASTER_SLAVE_CFG_UNKNOWN, MASTER_SLAVE_CFG_MASTER_PREFERRED,
	MASTER_SLAVE_CFG_SLAVE_PREFERRED, MASTER_SLAVE_CFG_MASTER_FORCE, MASTER_SLAVE_CFG_SLAVE_FORCE,
};
enum {
	MASTER_SLAVE_STATE_UNSUPPORTED, MASTER_SLAVE_STATE_UNKNOWN, MASTER_SLAVE_STATE_MASTER,
	MASTER_SLAVE_STATE_SLAVE, MASTER_SLAVE_STATE_ERR,
};

struct device { const void *of_node; };
struct mdio_device { struct device dev; };
struct net_device;
enum ethtool_mac_stats_src { ETHTOOL_MAC_STATS_SRC_AGGREGATE, ETHTOOL_MAC_STATS_SRC_EMAC, ETHTOOL_MAC_STATS_SRC_PMAC };
#define ETHTOOL_STAT_NOT_SET (~0ULL)
struct ethtool_eth_mac_stats {
	enum ethtool_mac_stats_src src;
	union {
		struct { u64 FramesTransmittedOK, FramesReceivedOK, OctetsReceivedOK; };
		struct { u64 FramesTransmittedOK, FramesReceivedOK, OctetsReceivedOK; } stats;
	};
};
struct ethtool_ops {
	int (*begin)(struct net_device *d);
	void (*complete)(struct net_device *d);
	void (*get_eth_mac_stats)(struct net_device *d, struct ethtool_eth_mac_stats *s);
};
struct net_device { const struct ethtool_ops *ethtool_ops; };
static inline void ethtool_stats_init(u64 *stats, unsigned int n)
{
	while (n--) {
		stats[n] = ETHTOOL_STAT_NOT_SET;
	}
}
#define netif_device_present(d) ((void)(d), 1)
struct ethtool_stats { u32 n_stats; };
struct phy_device;
struct phy_driver { int (*cable_test_get_status)(struct phy_device *p, bool *finished); };
#include "dp83867-mdio-states.inc"     // enum phy_state, from include/linux/phy.h
struct gpio_desc { int unused; };
#define PHY_INTERRUPT_DISABLED 0
#define PHY_INTERRUPT_ENABLED 1
struct phy_device {
	void *priv;
	int irq;
	int interrupts;
	struct mdio_device mdio;
	struct net_device *attached_dev;
	const struct phy_driver *drv;
	enum phy_state state;
	int lock;
	int link, autoneg, autoneg_complete, is_gigabit_capable, loopback_enabled;
	int speed, duplex, pause, asym_pause, mdix, mdix_ctrl;
	int master_slave_get, master_slave_state;
	int lp_advertising;
	u32 phy_id;
	bool eee_active, enable_tx_lpi;
	struct { bool tx_lpi_enabled; } eee_cfg;
};

// ---- the model -------------------------------------------------------------------------------------------------
static bool wire_up = true;             // the link as the PHY has it now
static int wire_speed = SPEED_1000;
static int wire_duplex = DUPLEX_FULL;   // autonegotiated duplex (PHYSTS bit 13)
static bool forced;                     // BMCR: autonegotiation off, at wire_speed and forced_duplex
static int forced_duplex;               // BMCR's duplex, forced: as asked (ethtool_set), the PHYSTS duplex the PHY's
static int reads[32];                   // reads of each register in this poll
static int cur_poll;
static bool clean;                      // mode "clean": repairable faults are not injected
static const char *mode = "faults";     // "clean", or with 0055 "pin off", "pin", "no pin"
static bool traffic;                    // frames on the wire while it is up
static u32 mac_frames;                  // the MAC's good frames received
static int waited;                      // ms the driver slept in this poll
static bool has_reset;                  // the device tree gives the PHY a reset line (the cap; not the SK)
static bool wedged;                     // the PHY answers no MDIO read: each reads as the released bus, 0xffff
static int wedge_clears;                // a reset pulse ends the wedge after this many polls (0: at once; -1: never)
static int wedge_left;                  // polls left until the wedge ends, after a pulse
static int relink_at;                   // the poll the link is back at, after a reset or an autonegotiation restart
static int pulses, inits, anegs, restarts, init_fails, setup_calls;
static bool configured;                 // set up as at attach; a reset pulse puts the PHY back on its reset values
static int phy_id2;                     // the silicon's PHYIDR2
static int relapse_polls;               // after a pulse, the PHY answers one read, then is silent this many polls
static int relapse_reads;
static int rewedge_after;               // after each set-up, the PHY is silent again this many polls later (0: no)
static int rewedge_at;
static int step_ms;                     // time from one poll to the next (ethtool -r: 0); -1: as phylib queues it
static u16 reg_micr, reg_isr, reg_cfg3; // MICR, ISR (latched, cleared on read) and CFG3 as the PHY has them
// the GPIO reads the pin asserted or deasserted whatever it is, or reads it inverted; or the line is held low (a
// short, another driver): the GPIO reads it asserted, and the PHY sees it low too
static enum { PIN_OK, PIN_STUCK_ASSERTED, PIN_STUCK_DEASSERTED, PIN_INVERTED, PIN_HELD_LOW } pin_mode;
// BMCR power-down, latched by INT/PWDN held low while it is an input (CFG3 INT_OE clear): the PHY drops its link,
// until a BMCR write clears it (ethcap 0042's model of the held line)
static bool pdown;
static bool latched_down;               // BMSR's link bit latched low since its last read
static int dead_physts = 0x0002;        // PHYSTS with no link
static bool physts_unresolved;          // PHYSTS with the link up shows the mode not resolved (bit 11 clear)
// phylib's mode from the abilities (phy_resolve_aneg_linkmode), not the PHY's (PHYSTS): a downshift, parallel
// detection
static bool aneg_own;
static int aneg_speed, aneg_duplex;

static void pdown_update(void)
{
	if (pin_mode == PIN_HELD_LOW && !(reg_cfg3 & CFG3_INT_OE)) {
		pdown = true;
		latched_down = true;
	}
}
static bool pin_present;                // the device tree gives the PHY the pin (kebag-logic,int-poll-gpios)
static bool drop_writes;                // CFG3 and MICR writes do not reach the PHY
// planned writes that do not reach the PHY: of the writes of reg with value value, the first skip reach it, the
// next n do not
static struct drop {
	int reg, value, skip, n;
} drops[4];
static unsigned n_drops;
static bool i1_holds;                   // the pin follows the PHY's events: assert the link at polls with no MDIO
static bool faulted;                    // a read in the scenario was replaced: the PHY's answer is not the wire's
static int start_pin_mode;              // the pin's mode and dropped writes from the next start() on (its attach)
static bool start_drop_writes;
static int writes[32];                  // writes of each register in this poll
static u64 odd_writes, bmcr_writes;     // with the pin: MICR and CFG3 writes other than 0055's five constants
                                        // (MICR 0x0000, 0x6c00; CFG3 0x0080, 0x0280, 0x02c0), and BMCR writes
static bool in_use;                     // the probe took the pin: the writes are logged
static bool phylib_writes;              // phylib's own writes (genphy_resume), left out of the log
static u64 init_bmcr;                   // BMCR reads made by phy_init_hw's set-up, with the pin
static u64 i1_bad;                      // polls with no MDIO access whose link, speed or duplex is not the wire's
static bool after_reset;                // a soft reset with the pin: its first MDIO access not made yet
static u64 reset_ok, reset_bad;         // soft resets with the pin whose first access set CFG3 INT_OE, or not
static u64 reset_lost;                  // the same, that access a CFG3 INT_OE write that did not reach the PHY
static bool wrote[32][65536];           // (register, value) written with the pin not in use: 4.0.4's writes
static u64 errors;                      // phydev_err lines, kept apart from warnings
static bool pin_was_low;                // the pin low as this poll began, before any read (ISR clears)
static u64 skip_bad;                    // with the pin in use, of the polls phylib asked the driver's status at:
                                        // those with no MDIO access whose skip condition did not hold as they
                                        // began, or with MDIO access whose condition did
static unsigned status_calls;           // calls of the driver's .read_status
static char last_log[200];              // the driver's last log line, '|', '=' and the newline made spaces
static int start_duplex = DUPLEX_FULL;  // the link's duplex from the next start() on
static u64 all_reads, gpio_reads, micr_set, force_writes, i1_checked;      // in the scenario: MDIO reads, GPIO reads, MICR
                                                              // writes other than 0, polls the link was checked at
static unsigned long next_interval;     // the time phylib queued the next poll after
static unsigned long t0;                // jiffies at the scenario's start
static struct timed_event {
	unsigned long ms;                   // from the scenario's start
	bool up;
	int speed, duplex;
} timed[256];
static unsigned n_timed;
static struct gpio_desc pin_line;

// the INT/PWDN pin, open drain: low while INT_OE is set and FORCE_INTERRUPT or an enabled latched event holds it
static bool pin_low(void)
{
	return (reg_cfg3 & CFG3_INT_OE) && ((reg_cfg3 & CFG3_FORCE_INTERRUPT) || (reg_isr & reg_micr));
}

// the GPIO line the pin is wired to, active low: 1 when asserted (the pin low), as gpiolib reports it
static int line_value(void)
{
	switch (pin_mode) {
	case PIN_STUCK_ASSERTED:
		return 1;
	case PIN_STUCK_DEASSERTED:
		return 0;
	case PIN_INVERTED:
		return !pin_low();
	case PIN_HELD_LOW:
		return 1;
	default:
		return pin_low();
	}
}
static bool poll_mdio;                  // this poll read or wrote over MDIO
static bool line_sampled, sampled_asserted;     // this poll read the line before any MDIO access, and what
static u64 count_bad;                   // polls whose loss counters (0057) are not as the oracle in poll_once
static int line_fails_from, line_fails_to;      // polls from..to-1: every line read fails (the GPIO chip gone)
static bool line_fails(void) { return cur_poll >= line_fails_from && cur_poll < line_fails_to; }
static int gpiod_get_value_cansleep(struct gpio_desc *d)
{
	assert(d == &pin_line);
	gpio_reads++;
	if (line_fails()) {
		return -ENODEV;         // no level: not a sample
	}
	if (!poll_mdio && !line_sampled) {
		line_sampled = true;
		sampled_asserted = line_value();
	}
	return line_value();
}
#define HZ 1000
static unsigned long jiffies = (unsigned long)(-300 * HZ);    // as the kernel starts it: wraps 5 minutes in
static enum { MAC_COUNTS, MAC_NO_COUNT, MAC_BEGIN_FAILS, MAC_DETACHED } mac_kind;
static struct window_event {
	int poll;
	bool reader;                        // a BMSR read by another reader; or the link changes
	bool up;
	int speed;
} window[4];
static unsigned n_window;
static bool window_done;
static struct fault {
	int poll, reg, nth, value;
	bool consumed;                      // the PHY did the read: its latch updates
	bool fired;                         // the poll made that read
	bool first_full;                    // at the first poll from the next on that makes that read, not the next only
	int read_poll;                      // or at this poll that reads over MDIO (read_polls), if not 0
	int wire_up, wire_speed;            // or, with value -1000: the link changes at this read
} faults[16];
static int read_polls;                  // polls that read over MDIO, from the scenario's start
static bool poll_read;                  // this poll read over MDIO
static unsigned n_faults;
static unsigned long long unfired;      // planned link changes whose read the poll did not make
static unsigned long long unread;       // planned replaced reads the poll did not make (a skipped poll reads nothing)

static void add(struct fault f)
{
	assert(n_faults < ARRAY_SIZE(faults));
	faulted |= f.value != -1000;
	f.poll = cur_poll + 1;
	faults[n_faults++] = f;
}

// at the next poll, the nth read of reg returns value (0xffff: a missed read, -EIO: an error)
static void inject(int reg, int nth, int value) { add((struct fault){.reg = reg, .nth = nth, .value = value}); }
// the same, a read 0048 or 0049 reads again: left out in mode "clean"
static void inject_r(int reg, int nth, int value)
{
	if (!clean) {
		inject(reg, nth, value);
	}
}
static void inject_consumed(int reg, int nth) { add((struct fault){.reg = reg, .nth = nth, .value = 0xffff, .consumed = true}); }
// at the first poll from the next on that reads reg, its nth read of it returns value
static void inject_full(int reg, int nth, int value)
{
	add((struct fault){.reg = reg, .nth = nth, .value = value, .first_full = true});
}
// the same, the PHY did the read
static void inject_consumed_full(int reg, int nth)
{
	add((struct fault){.reg = reg, .nth = nth, .value = 0xffff, .consumed = true, .first_full = true});
}
// at the kth poll from the next on that reads over MDIO, the nth read of reg returns value: a poll that does not
// make that read leaves it unmade
static void inject_kth(int k, int reg, int nth, int value)
{
	add((struct fault){.reg = reg, .nth = nth, .value = value, .read_poll = read_polls + k});
	faults[n_faults - 1].poll = INT_MAX;
}
// a read the PHY did, its value taken with one bit wrong
static void inject_consumed_as(int reg, int nth, int value)
{
	add((struct fault){.reg = reg, .nth = nth, .value = value, .consumed = true});
}

static void wire(bool up, int speed)
{
	if (up != wire_up) {
		reg_isr |= MICR_LINK_CHANGED;
	}
	if (up && !wire_up && !forced) {
		reg_isr |= MICR_AUTONEG_COMPLETE;
	}
	if (speed != wire_speed) {
		reg_isr |= MICR_SPEED_CHANGED;
	}
	if (!up) {
		latched_down = true;
	}
	wire_up = up;
	wire_speed = speed;
}

// the same, and the duplex
static void wire_mode(bool up, int speed, int duplex)
{
	if (duplex != wire_duplex) {
		reg_isr |= MICR_DUPLEX_CHANGED;
	}
	wire_duplex = duplex;
	wire(up, speed);
}

// the link changes this many ms after the scenario's start, before the first poll from then on
static void wire_at_ms(unsigned long ms, bool up, int speed, int duplex)
{
	assert(n_timed < ARRAY_SIZE(timed));
	timed[n_timed++] = (struct timed_event){.ms = ms, .up = up, .speed = speed, .duplex = duplex};
}

static unsigned long now_ms(void) { return (jiffies - t0) * 1000 / HZ; }
// the same, left out in mode "clean"
static void wire_r(bool up, int speed)
{
	if (!clean) {
		wire(up, speed);
	}
}

// at the next poll, the link changes just before the nth read of reg
static void wire_at(int reg, int nth, bool up, int speed)
{
	add((struct fault){.reg = reg, .nth = nth, .value = -1000, .wire_up = up, .wire_speed = speed});
}

// the same at the first poll from the next on that reads reg (with the pin, polls are skipped)
static void wire_at_full(int reg, int nth, bool up, int speed)
{
	add((struct fault){.reg = reg, .nth = nth, .value = -1000, .wire_up = up, .wire_speed = speed, .first_full = true});
}

// the PHY's link: the wire's, unless the PHY is powered down
static bool link_now(void) { return wire_up && !pdown; }

static int bmsr_now(void)
{
	int v = 0x7949;
	if (link_now() && !latched_down) {
		v |= BMSR_LSTATUS;
	}
	if (link_now() && !forced) {
		v |= BMSR_ANEGCOMPLETE;
	}
	latched_down = !link_now();
	return v;
}

// a BMSR read between two polls by another reader (an MII ioctl, a register dump): it takes the latch
static void bmsr_reader(void) { (void)bmsr_now(); }

// at the next poll, while the driver sleeps (or after the poll), the link changes, or another reader reads BMSR
static void in_window_wire(bool up, int speed)
{
	assert(n_window < ARRAY_SIZE(window));
	window[n_window++] = (struct window_event){.poll = cur_poll + 1, .up = up, .speed = speed};
}
static void in_window_reader(void)
{
	assert(n_window < ARRAY_SIZE(window));
	window[n_window++] = (struct window_event){.poll = cur_poll + 1, .reader = true};
}
static void window_events(void)
{
	if (window_done) {
		return;
	}
	window_done = true;
	for (unsigned k = 0; k < n_window; ++k) {
		if (window[k].poll != cur_poll) {
			continue;
		}
		if (window[k].reader) {
			bmsr_reader();
		} else {
			wire(window[k].up, window[k].speed);
		}
	}
}

static void msleep(unsigned ms)
{
	waited += ms;
	window_events();
	if (traffic && wire_up) {
		mac_frames += 2000;
	}
}

// the MAC's ethtool operations (am65-cpsw: the port's rx_good_frames, read as is)
static int mac_begin(struct net_device *d) { (void)d; return mac_kind == MAC_BEGIN_FAILS ? -EIO : 0; }
static void mac_complete(struct net_device *d) { (void)d; }
static void mac_get_eth_mac_stats(struct net_device *d, struct ethtool_eth_mac_stats *s)
{
	(void)d;
	if (s->src == ETHTOOL_MAC_STATS_SRC_AGGREGATE) {
		s->FramesReceivedOK = mac_frames;
	}
}
static const struct ethtool_ops mac_ops = {
	.begin = mac_begin, .complete = mac_complete, .get_eth_mac_stats = mac_get_eth_mac_stats,
};
static const struct ethtool_ops mac_ops_no_count = { .begin = mac_begin, .complete = mac_complete };
static struct net_device mac;

static int phy_read_model(struct phy_device *p, u32 r)
{
	(void)p;
	reads[r]++;
	poll_mdio = true;
	if (!poll_read) {
		poll_read = true;
		read_polls++;
	}
	if (after_reset) {
		after_reset = false;
		reset_bad++;
	}
	pdown_update();
	if (wedged) {
		return 0xffff;
	}
	for (unsigned k = 0; k < n_faults; ++k) {
		struct fault *f = &faults[k];
		bool now = f->read_poll ? !f->fired && f->read_poll == read_polls :
			   f->first_full ? !f->fired && f->poll <= cur_poll : f->poll == cur_poll;

		if (!now || f->reg != (int)r || f->nth != reads[r]) {
			continue;
		}
		f->fired = true;
		if (f->value == -1000) {
			wire(f->wire_up, f->wire_speed);
			continue;
		}
		if (f->consumed && r == MII_BMSR) {
			bmsr_now();
		}
		if (f->consumed && r == ISR) {
			reg_isr = 0;
		}
		return f->value;
	}
	switch (r) {
	case MICR:
		return reg_micr;
	case ISR: {
		int v = reg_isr;

		reg_isr = 0;
		return v;
	}
	case CFG3:
		return reg_cfg3 | CFG3_TDR_DONE;
	case MII_BMCR:
		if (forced) {
			return (forced_duplex == DUPLEX_FULL ? BMCR_FULLDPLX : 0) |
			       (wire_speed == SPEED_1000 ? BMCR_SPEED1000 : wire_speed == SPEED_100 ? BMCR_SPEED100 : 0);
		}
		return 0x1140 | (pdown ? BMCR_PDOWN : 0);
	case MII_BMSR:
		return bmsr_now();
	case MII_CTRL1000:
		return 0x0300;
	case MII_STAT1000:
		return link_now() && !forced ? 0x3c00 : 0;
	case MII_PHYSID2:
		return phy_id2;
	case MII_LPA:
		return link_now() && !forced ? 0xc1e1 : 0;
	case PHYSTS:
		if (!link_now()) {
			return dead_physts;
		}
		return (wire_speed == SPEED_1000 ? 0x8000 : wire_speed == SPEED_100 ? 0x4000 : 0) |
		       (wire_duplex == DUPLEX_FULL ? 0x2000 : 0) | (physts_unresolved ? 0x0702 : 0x0f02);
	default:
		return 0;
	}
}

static int phy_read(struct phy_device *p, u32 r)
{
	int v = phy_read_model(p, r);

	all_reads++;
	if (relapse_reads && !--relapse_reads) {
		wedged = true;
		wedge_left = relapse_polls;
	}
	return v;
}

// a planned write that does not reach the PHY (drop_next)
static bool dropped(u32 r, u16 v)
{
	for (unsigned k = 0; k < n_drops; ++k) {
		struct drop *d = &drops[k];

		if (d->reg != (int)r || d->value != v) {
			continue;
		}
		if (d->skip) {
			d->skip--;
			return false;
		}
		if (d->n) {
			d->n--;
			return true;
		}
	}
	return false;
}

// a bit-banged write reports no error; it reaches an answering PHY only
static int phy_write(struct phy_device *p, u32 r, u16 v)
{
	bool lost = wedged || (drop_writes && (r == MICR || r == CFG3)) || dropped(r, v);

	(void)p;
	writes[r]++;
	poll_mdio = true;
	if (r == MICR && v) {
		micr_set++;
	}
	if (r == CFG3 && (v & CFG3_FORCE_INTERRUPT)) {
		force_writes++;
	}
	if (after_reset) {
		after_reset = false;
		++*(!(r == CFG3 && (v & CFG3_INT_OE)) ? &reset_bad : lost ? &reset_lost : &reset_ok);
	}
	// with the pin in use: MICR and CFG3 only at 0055's five constants, any other register only at a value
	// 4.0.4 writes there in the modes without the pin (run before), BMCR never but phylib's own write
	if (!in_use) {
		wrote[r][v] = true;
	} else if ((r == MICR && v != 0x0000 && v != 0x6c00) ||
		   (r == CFG3 && v != 0x0080 && v != 0x0280 && v != 0x02c0) ||
		   (r != MICR && r != CFG3 && !wrote[r][v])) {
		odd_writes++;
	}
	if (in_use && !phylib_writes && r == MII_BMCR) {
		bmcr_writes++;
	}
	if (lost) {
		return 0;
	}
	if (r == MICR) {
		reg_micr = v & ~(BIT(9) | BIT(7));
	} else if (r == CFG3) {
		reg_cfg3 = v & CFG3_WRITABLE;
	} else if (r == MII_BMCR && !(v & BMCR_PDOWN)) {
		pdown = false;
	}
	pdown_update();
	return 0;
}

static bool phy_polling_mode(struct phy_device *p) { return p->irq == PHY_POLL; }
static void phy_resolve_aneg_linkmode(struct phy_device *p)
{
	p->speed = aneg_own ? aneg_speed : wire_speed;
	p->duplex = aneg_own ? aneg_duplex : wire_duplex;
}
#define mii_stat1000_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define mii_lpa_mod_linkmode_lpa_t(adv, v) ((void)(adv), (void)(v))
#define linkmode_zero(adv) ((void)(adv))
static int warnings;
// the driver's last log line, kept for the trace
static void keep_log(const char *fmt, ...)
{
	va_list ap;

	va_start(ap, fmt);
	vsnprintf(last_log, sizeof last_log, fmt, ap);
	va_end(ap);
	for (char *c = last_log; *c; ++c) {
		if (*c == '|' || *c == '=' || *c == '\n') {
			*c = ' ';
		}
	}
}
#define phydev_err(p, ...) ((void)(p), ++errors, keep_log(__VA_ARGS__))
// a stand-in clock: each read of it 25 us later
static u64 fake_ns;
static u64 ktime_get_ns(void) { return fake_ns += 25000; }
#define dev_warn_ratelimited(d, ...) ((void)(d), ++warnings, fprintf(stderr, __VA_ARGS__))

// the MAC side and the state machine's work
static int carrier, mac_speed, mac_duplex, ups, downs, error_rc, queued, retrigger;
#define lockdep_assert_held(l) ((void)(l))
#define mutex_is_locked(l) 1
// phy_read_status: the driver's .read_status, defined with the extracted code
#define phy_check_downshift(p) ((void)(p))
#define genphy_c45_eee_is_active(p, x) 0
// phylink gives the MAC a mode only when the carrier comes up (phylink.c:1977): an up with the carrier up already
// leaves the MAC's mode as it was
#define phy_link_up(p) (ups++, mac_speed = carrier ? mac_speed : (p)->speed, \
			mac_duplex = carrier ? mac_duplex : (p)->duplex, carrier = 1)
#define phy_link_down(p) (downs++, carrier = 0)
#define phy_trigger_machine(p) (retrigger = 1)
#define WARN(c, fmt, fn, rc) (error_rc = (rc))
#define phy_update_stats(p) 0
#define phy_abort_cable_test(p) ((void)(p))
#define ethnl_cable_test_finished(p) ((void)(p))
#define netif_testing_off(d) ((void)(d))
#define phy_process_state_change(p, s) ((void)(p), (void)(s))
static unsigned int phy_get_next_update_time(struct phy_device *p);  // after the driver
#define phy_queue_state_machine(p, t) (queued = 1, next_interval = (t))
// v7.3's _phy_start_aneg (phy.c:1099), from PHY_UP (ethtool settings applied with the link up): the driver's
// config_aneg (genphy_config_aneg below), then a started PHY's link status is read (phy_check_link_status)
static int phy_check_link_status(struct phy_device *p);
static int phy_read(struct phy_device *p, u32 r);
static int phy_config_aneg(struct phy_device *p);
static int _phy_start_aneg(struct phy_device *p)
{
	int ret = phy_config_aneg(p);

	if (ret) {
		return ret;
	}
	return phy_check_link_status(p);
}

// the INT/PWDN pin (0055)
#define READ_ONCE(x) (x)
#define __stringify_1(x) #x
#define __stringify(x) __stringify_1(x)
#define msecs_to_jiffies(m) (((m) * HZ + 999) / 1000)
#define phydev_info(p, ...) ((void)(p), ++warnings, keep_log(__VA_ARGS__), fprintf(stderr, __VA_ARGS__))
#define phy_interrupt_is_valid(p) ((p)->irq > 0)
static const char *phy_speed_to_str(int speed) { return speed == SPEED_1000 ? "1Gbps" : speed == SPEED_100 ? "100Mbps" : "10Mbps"; }
static const char *phy_duplex_to_str(unsigned int duplex) { return duplex == DUPLEX_FULL ? "Full" : "Half"; }
// the module parameter, not the driver's: before 0057 read at probe (int_poll); with 0057 the driver's
// dp83867_int_poll, the value in bit 0 and the count of writes above it, read at probe, at each set-up and at each
// poll. A write goes through the driver's setter (write_int_poll). A write planned at a poll's kth load of the word
// lands just before that load, or after the poll if it makes fewer (write_at_load)
static bool int_poll __attribute__((unused)) = true;
typedef struct { int counter; } atomic_t;
#define ATOMIC_INIT(i) {(i)}
static atomic_t dp83867_int_poll = ATOMIC_INIT(1);
static int switch_loads, write_load = -1;
static bool write_value;
static void write_int_poll(bool v);
static int __attribute__((unused)) atomic_read(const atomic_t *v)
{
	if (v == &dp83867_int_poll && write_load >= 0 && switch_loads++ == write_load) {
		write_load = -1;
		write_int_poll(write_value);
	}
	return v->counter;
}
static bool __attribute__((unused)) atomic_try_cmpxchg(atomic_t *v, int *old, int new)
{
	if (v->counter != *old) {
		*old = v->counter;
		return false;
	}
	v->counter = new;
	return true;
}
static void write_at_load(bool v, int k)
{
	write_value = v;
	write_load = k;
	switch_loads = 0;
}
// the value as at boot, no write counted
static void boot_int_poll(bool v)
{
	int_poll = v;
	dp83867_int_poll.counter = (dp83867_int_poll.counter & ~1) | v;
}
struct kernel_param { void *arg; };
static int param_set_bool(const char *val, const struct kernel_param *kp)
{
	if (!val) {
		val = "1";      // no equals means set, as the kernel's
	}
	if (strcmp(val, "0") && strcmp(val, "1")) {
		return -EINVAL;
	}
	*(bool *)kp->arg = val[0] == '1';
	return 0;
}
static int dp83867_ack_interrupt(struct phy_device *p);
// the probe's device tree and GPIO request (probe_cases): the property given, the request's result
static bool probe_prop;
static long probe_gpio_err;
static u64 gpio_requests;
#define EPROBE_DEFER 517
#define GPIOD_IN 0
#define ERR_PTR(e) ((void *)(long)(e))
#define PTR_ERR(x) ((long)(x))
#define IS_ERR(x) ((unsigned long)(x) >= (unsigned long)-4095)
static bool of_property_present(const void *node, const char *name)
{
	(void)node;
	assert(!strcmp(name, "kebag-logic,int-poll-gpios"));
	return probe_prop;
}
static struct gpio_desc *devm_gpiod_get(struct device *dev, const char *con, int flags)
{
	(void)dev;
	assert(!strcmp(con, "kebag-logic,int-poll") && flags == GPIOD_IN);
	gpio_requests++;
	return probe_gpio_err ? ERR_PTR(probe_gpio_err) : &pin_line;
}

// the reset line and the set-up after it (0053)
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define jiffies_to_msecs(j) ((unsigned int)((j) * 1000 / HZ))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define phydev_warn(p, ...) ((void)(p), ++warnings, keep_log(__VA_ARGS__), fprintf(stderr, __VA_ARGS__))
static bool phy_device_has_reset(struct phy_device *p) { (void)p; return has_reset; }
// the link restarts: down, back 3 polls later (autonegotiation of a 1000BASE-T link)
static void relink(void)
{
	wire(false, wire_speed);
	relink_at = cur_poll + 3;
}
static void phy_device_reset(struct phy_device *p, int value)
{
	(void)p;
	assert(has_reset);
	if (!value) {
		return;
	}
	pulses++;
	configured = false;
	reg_cfg3 = reg_micr = reg_isr = 0;
	pdown_update();
	relink();
	if (wedged && wedge_clears >= 0) {
		wedge_left = wedge_clears;
		wedged = wedge_left > 0;
		if (!wedged && relapse_polls) {
			relapse_reads = 1;
		}
	}
}
static int phy_init_hw(struct phy_device *p);   // after the driver: it clears the driver's wedge state
// phy_config_aneg: the driver's config_aneg, after a set-up (0053's) or at PHY_UP
static int dp83867_config_aneg(struct phy_device *p);
static int phy_config_aneg(struct phy_device *p) { assert(inits || p->state == PHY_UP); return dp83867_config_aneg(p); }
// dp83867_config_mdix, BMCR's MDI-X setting: not modelled
static int dp83867_config_mdix(struct phy_device *p, u8 ctrl) { (void)p; (void)ctrl; return 0; }
// genphy_config_aneg (phy_device.c:2328). Autonegotiation off: genphy_setup_forced writes BMCR with the speed and
// duplex asked (phylib's write; modelled when it changes BMCR). A duplex change keeps the link (whether the PHY
// does is a silicon question, left open), PHYSTS showing the new duplex; any other change takes the link down,
// back 3 polls later. On: genphy_config_advert's BMSR read (at PHY_UP only: 0053's set-up rows count their reads
// without it), the advertisement unchanged; BMCR without autonegotiation (a forced link before) restarts it
static int genphy_config_aneg(struct phy_device *p)
{
	anegs++;
	if (p->autoneg != AUTONEG_ENABLE) {
		if (forced && p->speed == wire_speed && p->duplex == forced_duplex) {
			return 0;
		}
		bool keep = forced && p->speed == wire_speed;

		phylib_writes = true;
		phy_write(p, MII_BMCR, (p->duplex == DUPLEX_FULL ? BMCR_FULLDPLX : 0) |
				       (p->speed == SPEED_100 ? BMCR_SPEED100 : 0));
		phylib_writes = false;
		forced = true;
		forced_duplex = p->duplex;
		if (keep) {
			wire_mode(wire_up, wire_speed, p->duplex);
			return 0;
		}
		if (wire_up) {
			relink();
		}
		wire_speed = p->speed;
		wire_duplex = p->duplex;
		return 0;
	}
	if (p->state == PHY_UP) {
		(void)phy_read(p, MII_BMSR);
	}
	if (forced) {
		forced = false;
		restarts++;
		if (wire_up) {
			relink();
		}
	}
	return 0;
}
static int genphy_restart_aneg(struct phy_device *p) { (void)p; assert(anegs); restarts++; relink(); return 0; }
static bool phy_interface_is_rgmii(struct phy_device *p) { (void)p; return true; }
// genphy_resume: phy_clear_bits(BMCR, PDOWN), phylib's write
static int genphy_resume(struct phy_device *p)
{
	int v = phy_read(p, MII_BMCR);

	phylib_writes = true;
	phy_write(p, MII_BMCR, v & ~BMCR_PDOWN);
	phylib_writes = false;
	return 0;
}
static int genphy_suspend(struct phy_device *p) { (void)p; return 0; }
// RGMIIDCTL: the cap's delays (RX 2.25 ns, TX 2.00 ns) once set up, the reset value (2.00 ns both) before
static int phy_read_mmd(struct phy_device *p, int devad, u32 r)
{
	(void)p;
	assert(devad == 0x1f && r == 0x0086);
	return wedged ? 0xffff : configured ? 0x0078 : 0x0077;
}

#include "dp83867-mdio-extracted.inc"

static struct dp83867_private priv;

// phylib's attach path: soft reset (CFG3, MICR and ISR back to 0), then config_init, which clears the wedge state
// and writes CFG3 (with 0055, arms the pin of a PHY in use), then config_intr; its writes reach an answering PHY
// only. setup_calls counts the calls, inits those that returned 0. The test checks config_init's CFG3 lines against
// the driver, and takes the soft reset's lines of 0055 from it.
static int phy_init_hw(struct phy_device *p)
{
	int bmcr_before = reads[MII_BMCR];

	setup_calls++;
	if (init_fails > 0) {
		init_fails--;
		return -EIO;
	}
	if (!wedged) {
		reg_cfg3 = reg_micr = reg_isr = 0;
		pdown_update();
	}
#ifdef HAVE_INT_POLL
	// the soft reset's lines of 0055 (dp83867_phy_reset), taken from the driver: the first access after the reset
	after_reset = priv.int_gpio != NULL;
	dp83867_soft_reset_int_poll(p);
#endif
#ifdef HAVE_WEDGE
	priv.wedge_polls = 0;
	priv.wedge_setup_pending = false;
#endif
#ifdef HAVE_INT_POLL_SETUP
	if (priv.int_gpio) {
		dp83867_int_poll_setup(p, atomic_read(&dp83867_int_poll));
	} else
#elif defined(HAVE_INT_POLL)
	if (priv.int_gpio) {
		dp83867_int_poll_arm(p);
	} else
#endif
	{
		int val = phy_read(p, CFG3);

		phy_write(p, CFG3, val | BIT(9));
	}
	(void)dp83867_config_intr(p);
	if (in_use) {
		init_bmcr += reads[MII_BMCR] - bmcr_before;
	}
	if (!wedged) {
		configured = true;
		if (rewedge_after) {
			rewedge_at = cur_poll + rewedge_after;
		}
	}
	inits++;
	return 0;
}

// phylib's next poll: the driver's get_next_update_time with 0055, PHY_STATE_TIME (1 s) without it
static unsigned int phy_get_next_update_time(struct phy_device *p)
{
#ifdef HAVE_INT_POLL
	return dp83867_get_next_update_time(p);
#else
	(void)p;
	return HZ;
#endif
}

#ifndef HAVE_STATS
static void dp83867_get_stats(struct phy_device *p, struct ethtool_stats *s, u64 *data)
{
	(void)p;
	(void)s;
	memset(data, 0, 12 * sizeof(*data));
}
#endif

#ifdef VARIANT_BEFORE
#define VARIANT "before"
#else
#define VARIANT "patched"
#endif

// ---- the scenarios ---------------------------------------------------------------------------------------------
static struct phy_device phy;
static const char *scenario, *tag;

// a PHY with the link up and reported, polled (irq PHY_POLL) or interrupt-driven (irq > 0)
static void start(int irq, bool force, int speed)
{
	for (unsigned k = 0; k < n_faults; ++k) {
		// planned at the first poll that reads it: made. In modes "pin" and "no pin" the test checks the count
		// of those not made (pending) at each scenario's end instead: without the pin, a second PHYSTS read is
		// 0055's
		assert(!strcmp(mode, "pin") || !strcmp(mode, "no pin") || !faults[k].first_full || faults[k].fired);
	}
	odd_writes = bmcr_writes = reset_ok = reset_bad = reset_lost = init_bmcr = i1_bad = errors = skip_bad = 0;
	count_bad = 0;
	after_reset = in_use = false;
	last_log[0] = 0;
	n_drops = 0;
	read_polls = 0;
	memset(&priv, 0, sizeof priv);
	priv.rx_id_delay = 8;
	priv.tx_id_delay = 7;
	memset(&phy, 0, sizeof phy);
	phy.priv = &priv;
	phy.phy_id = 0x2000a231;
	phy.irq = irq;
	mac.ethtool_ops = mac_kind == MAC_NO_COUNT ? &mac_ops_no_count : &mac_ops;
	phy.attached_dev = mac_kind == MAC_DETACHED ? NULL : &mac;
	n_window = 0;
	phy.autoneg = force ? AUTONEG_DISABLE : AUTONEG_ENABLE;
	phy.is_gigabit_capable = 1;
	forced = force;
	n_faults = 0;
	cur_poll = 0;
	wire_up = true;
	latched_down = false;
	wire_speed = speed;
	wire_duplex = start_duplex;
	forced_duplex = start_duplex;
	start_duplex = DUPLEX_FULL;
	has_reset = true;
	wedged = false;
	wedge_clears = 0;
	wedge_left = 0;
	relink_at = 0;
	pulses = inits = anegs = restarts = init_fails = setup_calls = 0;
	configured = true;
	phy_id2 = 0xa231;
	relapse_polls = relapse_reads = rewedge_after = rewedge_at = 0;
	step_ms = -1;
	reg_micr = reg_isr = 0;
	reg_cfg3 = BIT(9);      // config_init's ROBUST_AUTO_MDIX, as after the attach
	pdown = false;
	dead_physts = 0x0002;
	physts_unresolved = aneg_own = false;
	pin_mode = start_pin_mode;
	drop_writes = start_drop_writes;
	start_pin_mode = PIN_OK;
	start_drop_writes = false;
	i1_holds = true;
	faulted = false;
	n_timed = 0;
	t0 = jiffies;
	next_interval = HZ;
#ifdef HAVE_INT_POLL
	// the driver's probe decides (probe_cases tests it); phylib's attach then sets the PHY up
	probe_prop = pin_present;
	probe_gpio_err = 0;
	assert(dp83867_int_poll_probe(&phy) == 0);
	if (priv.int_gpio) {
		in_use = true;
		phy.state = PHY_READY;
		phy_init_hw(&phy);
	}
#endif
	pulses = inits = anegs = restarts = init_fails = setup_calls = 0;
	phy.state = PHY_NOLINK;
	error_rc = 0;
	ups = downs = 0;
	carrier = 0;            // the MAC down before the attach
	enum phy_state_work w = _phy_state_machine(&phy);
	// the link up and given to the MAC; a line held low at the attach may power the PHY down (M32: tested there)
	assert(w == PHY_STATE_WORK_NONE);
	assert(pin_mode == PIN_HELD_LOW || (phy.state == PHY_RUNNING && carrier && ups == 1 && mac_speed == speed));
	ups = downs = warnings = 0;
	all_reads = gpio_reads = micr_set = force_writes = i1_checked = unfired = unread = 0;
	line_fails_from = line_fails_to = 0;
}

// ethtool -s with the PHY started (phy_ethtool_ksettings_set, phy.c:1194): the settings kept, PHY_UP; phylib's
// state machine runs at once (phy_trigger_machine: the caller's next poll, step_ms 0)
static void ethtool_set(int autoneg, int speed, int duplex)
{
	phy.autoneg = autoneg;
	if (autoneg == AUTONEG_DISABLE) {
		phy.speed = speed;
		phy.duplex = duplex;
	}
	phy.state = PHY_UP;
}

// ip link set down, then up: the MAC driver disconnects the PHY (the link down to the MAC) and connects it again:
// phy_attach_direct sets it up (phy_init_hw), then phy_start resumes it through the driver (phy.c:1726,
// dp83867_resume, genphy_resume: BMCR's power-down cleared, phylib's write) and sets PHY_UP
static void port_cycle(void)
{
	if (carrier) {
		phy_link_down(&phy);
	}
	phy.link = 0;
	phy_init_hw(&phy);
	dp83867_resume(&phy);
	phy.state = PHY_UP;
}

// a write of dp83867.int_poll (sysfs), through the driver's setter with 0057's count of writes
static void write_int_poll(bool v)
{
#ifdef HAVE_INT_POLL_SET
	static const struct kernel_param kp = {.arg = NULL};

	assert(dp83867_int_poll_set(v ? "1" : "0", &kp) == 0);
#else
	boot_int_poll(v);
#endif
}

// phylib sets the PHY up between two polls (phy_init_hw, as at an attach), the first BMCR read in it replaced
static void init_with_bmcr(int value)
{
	memset(reads, 0, sizeof reads);
	add((struct fault){.reg = MII_BMCR, .nth = 1, .value = value});
	faults[n_faults - 1].poll = cur_poll;
	phy_init_hw(&phy);
}

// of the writes of reg with value value from now on, the first skip reach the PHY, the next n do not
static void drop_next(int reg, int value, int skip, int n)
{
	assert(n_drops < ARRAY_SIZE(drops));
	drops[n_drops++] = (struct drop){.reg = reg, .value = value, .skip = skip, .n = n};
}

// in the next set-up between two polls (setup_cycle), the nth read of reg returns value
static void inject_setup(int reg, int nth, int value)
{
	add((struct fault){.reg = reg, .nth = nth, .value = value});
	faults[n_faults - 1].poll = cur_poll;
}

// the port down and up between two polls, its reads counted from 0 (inject_setup)
static void setup_cycle(void)
{
	memset(reads, 0, sizeof reads);
	port_cycle();
}

// one poll, and the error work it triggers
static void poll_once(void)
{
	memset(reads, 0, sizeof reads);
	memset(writes, 0, sizeof writes);
	poll_read = false;
	cur_poll++;
	jiffies += step_ms >= 0 ? (unsigned long)step_ms * HZ / 1000 : next_interval;
	for (unsigned k = 0; k < n_timed; ++k) {
		if (timed[k].ms != ~0UL && timed[k].ms <= now_ms()) {
			wire_mode(timed[k].up, timed[k].speed, timed[k].duplex);
			timed[k].ms = ~0UL;
		}
	}
	pin_was_low = pin_low();
#ifdef HAVE_INT_POLL
	// RS-G1, the skip condition as the poll begins: armed, autonegotiation on, running with the link up, the line
	// read deasserted, before the next full poll
	bool may_skip = priv.int_armed && phy.autoneg == AUTONEG_ENABLE && phy.state == PHY_RUNNING && phy.link &&
			!line_fails() && !line_value() && time_before(jiffies, priv.int_next_full);
#endif
#ifdef HAVE_INT_POLL_FORCED
	// with 0058: autonegotiation on or off
	may_skip = priv.int_armed && phy.state == PHY_RUNNING && phy.link && !line_fails() && !line_value() &&
		   time_before(jiffies, priv.int_next_full);
#endif
#ifdef HAVE_INT_POLL_SET
	// with 0057, and no write of dp83867.int_poll since the last set-up
	may_skip = may_skip && priv.int_switch == dp83867_int_poll.counter;
#endif
	poll_mdio = line_sampled = false;
#ifdef HAVE_LOSS_UNSAMPLED
	int downs0 = downs, link0 = phy.link, running0 = phy.state == PHY_RUNNING;
	u64 f0 = priv.int_link_down_flagged, u0 = priv.int_link_down_unflagged, s0 = priv.int_link_down_unsampled;
#endif
	status_calls = 0;
	if (rewedge_at && cur_poll == rewedge_at) {
		wedged = true;
		rewedge_at = 0;
	}
	if (wedge_left > 0 && --wedge_left == 0) {
		wedged = false;
	}
	if (relink_at && cur_poll == relink_at) {
		wire(true, wire_speed);
		relink_at = 0;
	}
	queued = retrigger = 0;
	waited = 0;
	window_done = false;
	enum phy_state_work w = _phy_state_machine(&phy);
	if (retrigger) {
		queued = 0;
		w = _phy_state_machine(&phy);   // PHY_ERROR: the link down to the MAC, then suspend
		assert(w == PHY_STATE_WORK_SUSPEND);
	}
	int mdio = 0;
	for (unsigned r = 0; r < ARRAY_SIZE(reads); ++r) {
		mdio += reads[r] + writes[r];
	}
#ifdef HAVE_LOSS_UNSAMPLED
	// M40, at every poll: each loss phylib reports of a link up before the poll counted once, error work left out;
	// by the line read before any MDIO access: asserted, flagged; deasserted in phylib's running state,
	// unflagged; not read, or deasserted before a set-up at PHY_UP (M42), unsampled
	if (in_use) {
		u64 df = priv.int_link_down_flagged - f0, du = priv.int_link_down_unflagged - u0;
		u64 ds = priv.int_link_down_unsampled - s0;

		count_bad += (link0 && !retrigger && df + du + ds != (u64)(downs - downs0)) || (!link0 && df + du + ds) ||
			     (df && !(line_sampled && sampled_asserted)) ||
			     (du && !(line_sampled && !sampled_asserted && running0)) ||
			     (ds && line_sampled && (sampled_asserted || running0));
	}
#endif
#ifdef HAVE_INT_POLL
	if (in_use && status_calls && !mdio != may_skip) {
		skip_bad++;
	}
#endif
	// I1: a poll that reads nothing over MDIO leaves the link, speed and duplex the wire's, at the PHY and the MAC
	if (!mdio && pin_present && i1_holds && !faulted && phy.state != PHY_ERROR) {
		i1_checked++;
		i1_bad += phy.link != wire_up || (phy.link && (phy.speed != wire_speed || phy.duplex != wire_duplex)) ||
			  carrier != wire_up || (carrier && (mac_speed != wire_speed || mac_duplex != wire_duplex));
	}
	window_events();
	// a link change or replaced read planned for this poll's nth read of a register the poll did not make
	for (unsigned k = 0; k < n_faults; ++k) {
		if (faults[k].poll == cur_poll && !faults[k].fired && !faults[k].first_full) {
			++*(faults[k].value == -1000 ? &unfired : &unread);
		}
	}
	// a write planned at a load this poll did not make lands after it
	if (write_load >= 0) {
		write_load = -1;
		write_int_poll(write_value);
	}
}

// 0055's event and safety polls running
#ifdef HAVE_INT_POLL
static unsigned full_run(void) { return priv.int_full_run; }
#else
static unsigned full_run(void) { return 0; }
#endif

// 0053's state: polls silent running, a set-up after a reset still to do
#ifdef HAVE_WEDGE
static int wedge_polls(void) { return (int)priv.wedge_polls; }
static int setup_pending(void) { return priv.wedge_setup_pending; }
#else
static int wedge_polls(void) { return 0; }
static int setup_pending(void) { return 0; }
#endif

// one poll, then its line
static void step(const char *label)
{
	poll_once();
	u64 st[32] = {0};
	int n_reads = 0;
	unsigned pending = 0;

	for (unsigned r = 0; r < ARRAY_SIZE(reads); ++r) {
		n_reads += reads[r];
	}
	for (unsigned k = 0; k < n_faults; ++k) {
		pending += !faults[k].fired && !faults[k].read_poll && (faults[k].first_full || faults[k].poll >= cur_poll);
	}
	dp83867_get_stats(&phy, NULL, st);
	printf("T|%s|%s|%s|%s|%s|link=%d|downs=%d|ups=%d|carrier=%d|mac=%d|speed=%d|duplex=%d|state=%d|polling=%d"
	       "|err=%d|r_physts=%d|r_bmcr=%d|r_bmsr=%d|r_ctrl1000=%d|r_stat1000=%d|r_lpa=%d|seen=%llu|repaired=%llu"
	       "|logs=%d|debounced=%llu|vetoed=%llu|wait=%d|r_physid2=%d|checks=%llu|late=%llu|early=%llu|no_answer=%llu"
	       "|other=%llu|read_ns_min=%llu|mac_duplex=%d|resets=%llu|pulses=%d|inits=%d|restarts=%d|wedged=%d|configured=%d|setups=%d"
	       "|t_ms=%lu|r_isr=%d|r_micr=%d|w_micr=%d|w_cfg3=%d|all_reads=%llu|gpio_reads=%llu|micr_set=%llu|force_writes=%llu|wire=%d"
	       "|i1_checked=%llu|int_state=%llu|skipped=%llu|event=%llu|safety=%llu|unconfirmed=%llu|missed=%llu"
	       "|full_runs=%llu|arm_failures=%llu|isr_invalid=%llu|mismatch=%llu|next_ms=%lu|unfired=%llu|unread=%llu"
	       "|micr=%d|cfg3=%d|pin_low=%d|wedge_polls=%d|setup_pending=%d|pdown=%d|run=%u|n_reads=%d|pending=%u"
	       "|odd_writes=%llu|bmcr_writes=%llu|reset_ok=%llu|reset_bad=%llu|init_bmcr=%llu|i1_bad=%llu|aneg=%d"
	       "|reset_lost=%llu|errors=%llu|pin_was_low=%d|skip_bad=%llu|up_again=%llu|up_held=%llu|up_unres=%llu|wire_speed=%d|wire_duplex=%d|flagged=%llu|unflagged=%llu|unsampled=%llu|fault_unread=%llu|role=%d|count_bad=%llu|log=%s\n",
	       VARIANT, mode, scenario, tag,
	       label,
	       phy.link, downs, ups, carrier,
	       mac_speed, phy.speed, phy.duplex, phy.state, queued, error_rc, reads[PHYSTS], reads[MII_BMCR],
	       reads[MII_BMSR], reads[MII_CTRL1000], reads[MII_STAT1000], reads[MII_LPA], st[0], st[1], warnings,
	       st[2], st[3], waited, reads[MII_PHYSID2], st[4], st[5], st[6], st[7], st[8], st[9], mac_duplex,
	       st[11], pulses, inits, restarts, wedged, configured, setup_calls,
	       now_ms(), reads[ISR], reads[MICR], writes[MICR], writes[CFG3], all_reads, gpio_reads, micr_set, force_writes, wire_up,
	       i1_checked, st[12], st[13], st[14], st[15], st[16], st[17], st[18], st[19], st[20], st[21],
	       next_interval * 1000 / HZ, unfired, unread,
	       reg_micr, reg_cfg3 & CFG3_WRITABLE, pin_low(), wedge_polls(), setup_pending(), pdown, full_run(), n_reads,
	       pending, odd_writes, bmcr_writes, reset_ok, reset_bad, init_bmcr, i1_bad, phy.autoneg,
	       reset_lost, errors, pin_was_low, skip_bad, st[22], st[23], st[24], wire_speed, wire_duplex, st[25], st[26], st[27], st[28], phy.master_slave_state, count_bad, last_log);
}

#define SAME(name) scenario = name, tag = "same"
#define REPAIRED(name) scenario = name, tag = "repaired"
#define NEW_MODE(name) scenario = name, tag = "new mode"
// 4.0.4 gives the MAC a link the wire does not have, or another mode, at a link-up poll (0056)
#define LINK_UP(name) scenario = name, tag = "link-up"
#define DEBOUNCED(name) scenario = name, tag = "debounced"
// a STAT1000 value with the fault bit, which stops the PHY without 0061
#define FAULT(name) scenario = name, tag = "fault"
#define VETOED(name) scenario = name, tag = "vetoed"
#define RESET(name) scenario = name, tag = "reset"
#define PIN(name) scenario = name, tag = "pin"
// ethtool_set, and the poll phylib's trigger runs at once
static void ethtool_set_poll(int autoneg, int speed, int duplex)
{
	ethtool_set(autoneg, speed, duplex);
	step_ms = 0;
	step("ethtool -s");
	step_ms = -1;
}
static void up(void) { start(PHY_POLL, false, SPEED_1000); }
static void down_poll(void) { up(); wire(false, SPEED_1000); step("link fails"); }

// polls, unprinted, until the next one is at ms from the scenario's start or later; that one printed (none when
// the clock is there already)
static void until_ms(unsigned long ms, const char *label)
{
	while (now_ms() + next_interval * 1000 / HZ < ms) {
		poll_once();
	}
	if (now_ms() < ms) {
		step(label);
	}
}

static void scenarios(void)
{
	// ---- the one case 0048 changes: a polled, autonegotiated link that is up, BMCR read with a reserved bit and
	// the restart bit set, read again valid, then BMSR up
	REPAIRED("BMCR 0xffff once");
	up(); inject_r(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	REPAIRED("BMCR 0xffff at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMCR, 1, 0xffff); step("poll"); } step("next poll");
	REPAIRED("BMCR 0x2281 (0x1140 sampled a bit late)");
	up(); inject_r(MII_BMCR, 1, 0x2281); step("poll");
	REPAIRED("BMCR 0xffff and PHYSTS 0xffff in one poll");
	up(); inject_r(MII_BMCR, 1, 0xffff); inject(PHYSTS, 1, 0xffff); step("poll"); step("next poll");
	REPAIRED("BMCR 0xffff, STAT1000 0xffff at the next poll");
	up(); inject_r(MII_BMCR, 1, 0xffff); step("poll"); inject(MII_STAT1000, 1, 0xffff); inject(MII_STAT1000, 2, 0xffff);
	step("next poll");
	REPAIRED("BMCR 0xffff on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMCR, 1, 0xffff); step("poll");
	REPAIRED("drop over, same speed, BMSR read between polls, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); bmsr_reader(); inject_r(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll");

	// ---- the link back at another speed between two polls: phylib gives the MAC the new speed only at a link up,
	// so a BMCR read again valid with BMSR up is not used when PHYSTS shows the new speed
	NEW_MODE("back at 100, BMSR read between polls, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); bmsr_reader(); inject(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll"); step("second poll");
	NEW_MODE("back at 100, BMSR latch consumed read up, BMCR 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff);
	inject_consumed_as(MII_BMSR, 1, 0x796d); step("poll"); step("next poll"); step("second poll");
	NEW_MODE("back at 100, BMCR 0xffff, latch low");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	step("second poll");
	NEW_MODE("BMSR missed at a drop and at 100, then BMCR 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 1, 0xffff); step("link fails, BMSR 0xffff");
	wire(true, SPEED_100); inject_consumed(MII_BMSR, 1); step("back at 100, BMSR 0xffff, latch consumed");
	inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll"); step("second poll");
	NEW_MODE("back at 100 half duplex, BMSR read between polls, BMCR 0xffff");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); wire(true, SPEED_100); wire_duplex = DUPLEX_HALF;
	bmsr_reader(); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll"); step("second poll");
	// a PHYSTS value without the resolved bit (11) names no mode: its speed bits do not stop the repair
	REPAIRED("BMCR 0xffff, PHYSTS unresolved with 100 Mb/s speed bits");
	up(); inject_r(MII_BMCR, 1, 0xffff); inject(PHYSTS, 1, 0x6702); step("poll"); step("next poll");
	// phylib misses this one with or without 0048: no read shows the link down
	SAME("back at 100, BMSR read between polls");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); bmsr_reader(); step("poll"); step("next poll");

	// ---- the BMCR read again, but the first value used: the same as before
	SAME("BMCR 0xffff, read again 0xffff");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0xffff); step("poll"); step("next poll");
	SAME("BMCR 0xffff twice, at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0xffff); step("poll"); }
	step("next poll");
	SAME("BMCR 0xffff, read again -EIO");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, -EIO); step("poll"); step("next poll");
	SAME("BMCR 0xffff, read again 0x1340 (a real restart)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0x1340); step("poll"); step("next poll");
	SAME("BMCR 0xffff, read again 0x1141 (reserved bit)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMCR, 2, 0x1141); step("poll");
	SAME("BMCR 0xffff, read again valid, BMSR 0xffff, link up");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link fails, BMCR 0xffff, valid again, BMSR 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll");
	step("next poll");
	SAME("link down, BMCR 0xffff then BMSR 0xffff at 3 polls");
	up(); wire(false, SPEED_1000);
	for (int n = 0; n < 3; ++n) { inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xffff); step("poll"); }
	SAME("BMCR 0xffff, valid again, BMSR -EIO");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, -EIO); step("poll"); step("next poll");
	SAME("BMCR 0xffff, valid again, BMSR with bit 15 (0xf96d)");
	up(); inject(MII_BMCR, 1, 0xffff); inject(MII_BMSR, 1, 0xf96d); step("poll");
	SAME("link fails, BMCR 0xffff, valid again, BMSR low");
	up(); wire(false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("drop over by the poll, BMCR 0xffff, latch low");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll");
	step("next poll");
	SAME("drop over, BMCR 0xffff, latch low, STAT1000 #2 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff);
	inject(MII_STAT1000, 2, 0xffff); step("poll"); step("next poll");
	SAME("drop over, BMCR 0xffff, latch low, LPA -EIO");
	up(); wire(false, SPEED_1000); wire(true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); inject(MII_LPA, 1, -EIO);
	step("poll");
	SAME("back at 100, BMCR and BMSR missed, latch consumed");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_BMCR, 1, 0xffff); inject_consumed(MII_BMSR, 1);
	step("poll"); step("next poll"); step("second poll");
	SAME("link down, BMCR 0xffff (link was down: not read again)");
	down_poll(); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link trains at the BMCR read, BMCR 0xffff");
	down_poll(); wire_at(MII_BMCR, 1, true, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	step("second poll");
	LINK_UP("link trains at the BMCR read, BMCR valid");
	down_poll(); wire_at(MII_BMCR, 1, true, SPEED_1000); step("poll"); step("next poll");

	// ---- BMCR values 0048 does not read again
	SAME("BMCR 0x1141 (reserved bit, no restart)");
	up(); inject(MII_BMCR, 1, 0x1141); step("poll");
	SAME("BMCR 0x1141 twice");
	up(); inject(MII_BMCR, 1, 0x1141); inject(MII_BMCR, 2, 0x1141); step("poll");
	SAME("BMCR 0x1340 (a real restart)");
	up(); inject(MII_BMCR, 1, 0x1340); step("poll"); step("next poll");
	SAME("BMCR 0x9140 (reset in progress)");
	up(); inject(MII_BMCR, 1, 0x9140); step("poll");

	// ---- what 0048 does not touch; 0049 reads a link-down BMSR reading again
	SAME("steady link");
	up(); step("poll"); step("poll"); step("poll");
	SAME("link fails, back");
	down_poll(); wire(true, SPEED_1000); step("back");
	SAME("BMSR 0xffff on a steady link");
	up(); inject(MII_BMSR, 1, 0xffff); step("poll");
	DEBOUNCED("BMSR 0x7969 (link low, AN complete)");
	up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("link fails, the polled BMSR read missed");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	SAME("link fails, the polled BMSR read missed, latch consumed");
	up(); wire(false, SPEED_1000); inject_consumed(MII_BMSR, 1); step("poll"); step("next poll");
	LINK_UP("link down, first of the two BMSR reads missed");
	down_poll(); inject(MII_BMSR, 1, 0xffff); step("poll"); step("next poll");
	LINK_UP("link down, second of the two BMSR reads missed");
	down_poll(); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	// the same, PHYSTS on the dead wire still at the link's mode before, but its link bit clear (M31)
	LINK_UP("link down, second of the two BMSR reads missed, PHYSTS 0xa802");
	down_poll(); dead_physts = 0xa802; inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	DEBOUNCED("drop over by the poll, same speed");
	up(); wire_r(false, SPEED_1000); wire_r(true, SPEED_1000); step("poll"); step("next poll");
	NEW_MODE("drop over by the poll, back at 100 Mb/s");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); step("poll"); step("next poll");
	SAME("PHYSTS 0xffff on a steady link");
	up(); inject(PHYSTS, 1, 0xffff); step("poll");
	LINK_UP("back at 100, PHYSTS 0xffff");
	down_poll(); wire(true, SPEED_100); inject(PHYSTS, 1, 0xffff); step("poll"); step("next poll");
	static const struct { int reg; const char *name; } errs[] = {
		{PHYSTS, "PHYSTS -EIO"}, {MII_BMCR, "BMCR -EIO"}, {MII_BMSR, "BMSR -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(errs); ++k) {
		SAME(errs[k].name);
		up(); inject(errs[k].reg, 1, -EIO); step("poll");
	}
	SAME("link fails, PHYSTS -EIO");
	up(); wire(false, SPEED_1000); inject(PHYSTS, 1, -EIO); step("poll");
	SAME("link down, second BMSR -EIO");
	down_poll(); inject(MII_BMSR, 2, -EIO); step("poll");
	static const struct { int reg, nth, value; const char *name; } relink[] = {
		{MII_CTRL1000, 1, -EIO, "link back, CTRL1000 -EIO"}, {MII_STAT1000, 1, -EIO, "link back, STAT1000 -EIO"},
		{MII_LPA, 1, -EIO, "link back, LPA -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(relink); ++k) {
		SAME(relink[k].name);
		down_poll(); wire(true, SPEED_100);
		inject(relink[k].reg, relink[k].nth, relink[k].value); step("poll");
	}
	// ---- STAT1000 with the fault bit, where phylib takes it for a failed choice of master and slave (0061): read 1
	// is genphy_read_master_slave's, 2 dp83867_read_lpa's (without 0061 genphy_read_lpa's), 3 the one that 0061
	// adds. A value that comes once is the PHY's own fault bit: the read clears it.
	static const struct { int speed, polls, read[3]; const char *name; } fault[] = {
		{SPEED_100, 1, {0, 0xffff}, "link back, STAT1000 #2 0xffff"},
		{SPEED_1000, 1, {0, 0xffff}, "link back at 1000, STAT1000 #2 0xffff"},
		{SPEED_1000, 1, {0, 0xffff, 0xffff}, "link back, STAT1000 #2 and #3 0xffff"},
		{SPEED_1000, 3, {0, 0xffff, 0xffff}, "link back, STAT1000 #2 and #3 0xffff at 3 polls"},
		{SPEED_1000, 1, {0xffff, 0xffff, 0xffff}, "link back, all three STAT1000 0xffff"},
		{SPEED_1000, 1, {0, 0xfffe}, "link back, STAT1000 #2 misread as 0xfffe"},
		{SPEED_1000, 1, {0, 0xffff, 0xfffe}, "link back, STAT1000 #2 0xffff, #3 0xfffe"},
		{SPEED_1000, 1, {0, -EIO}, "link back, STAT1000 #2 -EIO"},
		{SPEED_1000, 1, {0, 0xffff, -EIO}, "link back, STAT1000 #2 0xffff, #3 -EIO"},
		{SPEED_1000, 1, {0, 0xbc00}, "link back, a real master/slave fault, cleared by its read"},
		{SPEED_1000, 1, {0xffff, 0xbc00}, "link back, STAT1000 #1 0xffff, #2 a real fault"},
		{SPEED_1000, 1, {0, 0x8801}, "link back, a real fault with one idle error"},
		{SPEED_1000, 1, {0, 0x8400}, "link back, a real fault, the partner offers 1000 half only"},
		{SPEED_1000, 1, {0, 0xffff, 0xbc00}, "link back, STAT1000 #2 0xffff, #3 a real fault"},
		// a fault bit without the partner's offer (0063): 0x7800, this PHY master, one bit late, and register 13 or
		// LPA one bit late, where the extra clock edge fell in the register address
		{SPEED_1000, 1, {0, 0xf001}, "link back, STAT1000 #2 0xf001 (0x7800 a bit late)"},
		{SPEED_1000, 1, {0, 0xffff, 0xf001}, "link back, STAT1000 #2 0xffff, #3 0xf001"},
		// two bad reads in one poll: the role read too shows the fault bit, which makes 0xf001 no fault
		{SPEED_1000, 1, {0xffff, 0xf001}, "link back, STAT1000 #1 0xffff, #2 0xf001"},
		{SPEED_1000, 1, {0, 0xf0ff}, "link back, STAT1000 #2 0xf0ff (0x787f, 127 idle errors, a bit late)"},
		{SPEED_1000, 1, {0, 0xf101}, "link back, STAT1000 #2 0xf101 (0x7880, 128 idle errors, a bit late)"},
		{SPEED_1000, 1, {0, 0x803f}, "link back, STAT1000 #2 0x803f (register 13 a bit late)"},
		{SPEED_1000, 1, {0, 0x8003}, "link back, STAT1000 #2 0x8003 (LPA a bit late)"},
		{SPEED_1000, 3, {0, 0x8000, 0x8000}, "link back, a fault without the partner's offer at 3 polls"},
		// the limits, which look like a real fault: 0x7c00 a bit late, this PHY master and a partner that offers 1000
		// half too; and LPA a bit late, a partner that offers PAUSE and no 100: 0xc401, or 0xcc01 with both PAUSE bits
		{SPEED_1000, 1, {0, 0xf801}, "link back, STAT1000 #2 0xf801 (0x7c00 a bit late)"},
		{SPEED_1000, 1, {0, 0x8803}, "link back, STAT1000 #2 0x8803 (LPA with PAUSE a bit late)"},
		{SPEED_1000, 1, {0, 0x9803}, "link back, STAT1000 #2 0x9803 (LPA with both PAUSE bits a bit late)"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(fault); ++k) {
		FAULT(fault[k].name);
		down_poll(); wire(true, fault[k].speed);
		for (int n = 0; n < fault[k].polls; ++n) {
			for (int nth = 0; nth < 3; ++nth) {
				if (fault[k].read[nth]) {
					inject(MII_STAT1000, nth + 1, fault[k].read[nth]);
				}
			}
			step("poll");
		}
		step("next poll"); step("steady");
	}
	// phylib had the link up and reads it down: without 0061 the PHY stops and the MAC keeps its carrier
	FAULT("drop over by the poll, back at 100, STAT1000 #2 0xffff");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); inject(MII_STAT1000, 2, 0xffff);
	step("poll"); step("next poll"); step("steady");
	FAULT("cable out, BMSR #2 and STAT1000 #2 0xffff");
	down_poll(); inject(MII_BMSR, 2, 0xffff); inject(MII_STAT1000, 2, 0xffff);
	step("poll"); step("next poll"); step("steady");
	SAME("link back, a real fault that the first STAT1000 read clears");
	down_poll(); wire(true, SPEED_1000); inject(MII_STAT1000, 1, 0xbc00); step("poll"); step("next poll");
	FAULT("link back, STAT1000 #2 0xffff, with an interrupt");
	start(42, false, SPEED_1000); wire(false, SPEED_1000); step("link fails"); wire(true, SPEED_1000);
	inject(MII_STAT1000, 2, 0xffff); step("poll"); step("next poll"); step("steady");

	// ---- a polled BMSR reading that would take the link down: read again (0049)
	DEBOUNCED("BMSR 0x794d (AN not complete) once");
	up(); inject_r(MII_BMSR, 1, 0x794d); step("poll"); step("next poll");
	DEBOUNCED("BMSR 0x7969 at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMSR, 1, 0x7969); step("poll"); } step("next poll");
	DEBOUNCED("BMSR 0x7969 on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again 0x7969");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, 0x7969); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again 0xffff");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	SAME("BMSR 0x7969, read again -EIO");
	up(); inject(MII_BMSR, 1, 0x7969); inject(MII_BMSR, 2, -EIO); step("poll"); step("next poll");
	SAME("cable pulled for 3 polls, then back");
	up(); wire(false, SPEED_1000); step("pulled"); step("still out"); step("still out");
	wire(true, SPEED_1000); step("back"); step("next poll");
	SAME("link fails, BMSR read again -EIO");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, -EIO); step("poll"); step("next poll");
	SAME("link fails, BMSR read again 0xffff");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0xffff); step("poll"); step("next poll");
	// a real loss, the second BMSR read one bit early from bit 5 or 6 (0x7949 -> 0x7964, 0x7924): link up, AN complete
	SAME("link fails, BMSR read again one bit early 0x7964");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7964); step("poll"); step("next poll");
	SAME("link fails, BMSR read again one bit early 0x7924");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7924); step("poll"); step("next poll");

	// ---- the MAC receiving frames (streams, gPTP): a link-down BMSR reading is not used while the count rises (0050)
	traffic = true;
	VETOED("streams, BMSR 0x7969 once");
	up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x7969, read again 0x7969");
	up(); inject_r(MII_BMSR, 1, 0x7969); inject_r(MII_BMSR, 2, 0x7969); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x794d (AN not complete) at 3 polls running");
	up(); for (int n = 0; n < 3; ++n) { inject_r(MII_BMSR, 1, 0x794d); step("poll"); } step("next poll");
	VETOED("streams, drop over by the poll, same speed");
	up(); wire_r(false, SPEED_1000); wire_r(true, SPEED_1000); step("poll"); step("next poll");
	VETOED("streams, BMSR 0x7969 on a link at 100 Mb/s");
	start(PHY_POLL, false, SPEED_100); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	VETOED("streams, the MAC's count wraps");
	up(); mac_frames = 0xffffff00; inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
	SAME("streams, cable pulled for 3 polls, then back");
	up(); wire(false, SPEED_1000); step("pulled"); step("still out"); step("still out");
	wire(true, SPEED_1000); step("back"); step("next poll");
	SAME("streams, link fails at the poll's BMSR read");
	up(); wire_at(MII_BMSR, 1, false, SPEED_1000); step("poll"); step("next poll");
	NEW_MODE("streams, drop over by the poll, back at 100 Mb/s");
	up(); wire(false, SPEED_1000); wire(true, SPEED_100); step("poll"); step("next poll");
	NEW_MODE("streams, BMSR 0x7969, back at 100 in the wait, BMSR read meanwhile");
	up(); inject(MII_BMSR, 1, 0x7969); in_window_wire(false, SPEED_1000); in_window_wire(true, SPEED_100);
	in_window_reader(); step("poll"); step("next poll"); step("second poll");
	SAME("streams, link fails, PHYSTS read again 0xaf02 (as before the loss)");
	up(); wire(false, SPEED_1000); inject(PHYSTS, 2, 0xaf02); step("poll"); step("next poll");
	SAME("streams, BMSR 0x7969, PHYSTS read again -EIO");
	up(); inject(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, -EIO); step("poll"); step("next poll");
	DEBOUNCED("streams, BMSR 0x7969, PHYSTS read again 0xffff");
	up(); inject_r(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, 0xffff); step("poll"); step("next poll");
	SAME("streams, BMSR 0x7969, PHYSTS read again 0xa802 (resolved, link down)");
	up(); inject(MII_BMSR, 1, 0x7969); inject(PHYSTS, 2, 0xa802); step("poll"); step("next poll");
	SAME("streams, link fails, BMSR read again one bit early 0x7964");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7964); step("poll"); step("next poll");
	SAME("streams, link fails, BMSR read again one bit early 0x7924");
	up(); wire(false, SPEED_1000); inject(MII_BMSR, 2, 0x7924); step("poll"); step("next poll");
	static const struct { int kind; const char *name; } macs[] = {
		{MAC_NO_COUNT, "streams, a MAC with no frame count, BMSR 0x7969"},
		{MAC_BEGIN_FAILS, "streams, the MAC's ethtool begin fails, BMSR 0x7969"},
		{MAC_DETACHED, "streams, no net device attached, BMSR 0x7969"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(macs); ++k) {
		DEBOUNCED(macs[k].name);
		mac_kind = macs[k].kind; up(); inject_r(MII_BMSR, 1, 0x7969); step("poll"); step("next poll");
		mac_kind = MAC_COUNTS;
	}
	SAME("streams, interrupt-driven, drop over by the poll");
	start(42, false, SPEED_1000); wire(false, SPEED_1000); wire(true, SPEED_1000); step("poll");
	traffic = false;
	mac_frames = 0;

	// ---- a PHY that stops answering MDIO (0053): reset through its reset line after 3 polls with no answer
	RESET("wedge, over at the reset");
	up(); wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, over 2 polls after the reset");
	up(); wedged = true; wedge_clears = 2; for (int n = 0; n < 10; ++n) { step("poll"); }
	RESET("wedge, the set-up after the reset fails once");
	up(); wedged = true; init_fails = 1; for (int n = 0; n < 9; ++n) { step("poll"); }
	RESET("wedge that a reset does not end");
	up(); wedged = true; wedge_clears = -1; for (int n = 0; n < 1000; ++n) { step("poll"); }
	RESET("wedge, over at the reset, again 10 polls later");
	up(); wedged = true; for (int n = 0; n < 12; ++n) { step("poll"); }
	wedged = true; for (int n = 0; n < 30; ++n) { step("poll"); }
	RESET("wedge, over at the reset, again 100 polls later");
	up(); wedged = true; for (int n = 0; n < 100; ++n) { step("poll"); }
	wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, no reset line (SK)");
	up(); has_reset = false; wedged = true; for (int n = 0; n < 40; ++n) { step("poll"); }
	RESET("wedge over by itself after 2 polls");
	up(); wedged = true; step("poll"); step("poll"); wedged = false; for (int n = 0; n < 4; ++n) { step("poll"); }
	RESET("wedge, the PHY back 5 polls after the pulse, linked on its reset values, PHYIDR2 misread once");
	up(); wedged = true; wedge_clears = 5; for (int n = 0; n < 7; ++n) { step("poll"); }
	inject(MII_PHYSID2, 1, 0x4463); for (int n = 0; n < 6; ++n) { step("poll"); }
	RESET("wedge, a PHY revision with PHYIDR2 0xa232");
	up(); phy_id2 = 0xa232; wedged = true; for (int n = 0; n < 8; ++n) { step("poll"); }
	RESET("wedge, the PHY answers one read after the pulse, then is silent 2 polls");
	up(); wedged = true; relapse_polls = 2; for (int n = 0; n < 10; ++n) { step("poll"); }
	RESET("wedge, the set-up after the reset never takes");
	up(); wedged = true; init_fails = 1000; for (int n = 0; n < 200; ++n) { step("poll"); }
	RESET("wedge, three polls inside one second (ethtool -r)");
	up(); wedged = true; step("poll"); step_ms = 0; step("ethtool -r"); step("ethtool -r"); step_ms = 1000;
	for (int n = 0; n < 6; ++n) { step("poll"); }
	RESET("PHYSTS and PHYIDR2 0xffff at 3 polls running, BMCR and BMSR answering, link up");
	up(); for (int n = 0; n < 3; ++n) { inject(PHYSTS, 1, 0xffff); inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	step("poll");
	RESET("dead PHY, one day");
	up(); wedged = true; wedge_clears = -1; for (int n = 1; n < 86400; ++n) { poll_once(); } step("one day");
	RESET("dead PHY, no reset line (SK), one hour");
	up(); has_reset = false; wedged = true; for (int n = 1; n < 3600; ++n) { poll_once(); } step("one hour");
	RESET("PHY silent again 5 polls after each set-up, one hour");
	up(); rewedge_after = 5; wedged = true; for (int n = 1; n < 3600; ++n) { poll_once(); } step("one hour");
	RESET("PHYIDR2 0xffff at 5 polls running, PHYSTS answering");
	up(); for (int n = 0; n < 5; ++n) { inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	RESET("PHYSTS and PHYIDR2 0xffff at 2 polls running");
	up(); for (int n = 0; n < 2; ++n) { inject(PHYSTS, 1, 0xffff); inject(MII_PHYSID2, 1, 0xffff); step("poll"); }
	step("poll"); step("poll");

	// ---- the MDIO check (0052): PHYIDR2 once a poll, wrong reads counted by kind; nothing else changes
	static const struct { int value; const char *name; } checks[] = {
		{0x4463, "MDIO check: PHYIDR2 one bit late from bit 15"}, {0xa263, "MDIO check: PHYIDR2 one bit late from bit 7"},
		{0x5118, "MDIO check: PHYIDR2 one bit early"}, {0xffff, "MDIO check: PHYIDR2 no answer"},
		{0x1234, "MDIO check: PHYIDR2 other"}, {-EIO, "MDIO check: PHYIDR2 -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(checks); ++k) {
		SAME(checks[k].name);
		up(); inject(MII_PHYSID2, 1, checks[k].value); step("poll"); step("next poll");
	}

	// ---- a forced link: 0048 to 0050 change nothing
	static const struct { int reg, nth, value; const char *name; } frc[] = {
		{-1, 0, 0, "forced 100, steady"}, {MII_BMCR, 1, 0xffff, "forced 100, BMCR 0xffff"},
		{MII_BMCR, 2, 0xffff, "forced 100, the fixed-speed BMCR read 0xffff"},
		{PHYSTS, 1, 0xffff, "forced 100, PHYSTS 0xffff"}, {MII_BMCR, 1, -EIO, "forced 100, BMCR -EIO"},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(frc); ++k) {
		SAME(frc[k].name);
		start(PHY_POLL, true, SPEED_100);
		if (frc[k].reg >= 0) {
			inject(frc[k].reg, frc[k].nth, frc[k].value);
		}
		step("poll"); step("next poll");
	}
	SAME("forced 100, link fails and comes back");
	start(PHY_POLL, true, SPEED_100); wire(false, SPEED_100); step("link fails"); wire(true, SPEED_100); step("back");

	// ---- an interrupt-driven PHY: phylib's own read_status
	SAME("interrupt-driven, BMCR 0xffff");
	start(42, false, SPEED_1000); inject(MII_BMCR, 1, 0xffff); step("poll"); step("next poll");
	SAME("interrupt-driven, drop over by the poll");
	start(42, false, SPEED_1000); wire(false, SPEED_1000); wire(true, SPEED_1000); step("poll");
}

// ---- with the INT/PWDN pin (0055); in mode "no pin" the same without it --------------------------------------
// The first full poll after the attach confirms the link: safety polls follow at 0.25 s, 10.25 s, 20.25 s and so on
// while every one confirms.
static void pin_scenarios(void)
{
	static const int regs[] = {ISR, PHYSTS, MII_BMCR, MII_BMSR, MII_PHYSID2};
	static const char *const reg_names[] = {"ISR", "PHYSTS", "BMCR", "BMSR", "PHYIDR2"};
	char name[128];

	// M4: a real loss at each 10 ms of a tick, the link up for 5 s before it; with and without frames received
	for (int with_traffic = 0; with_traffic < 2; ++with_traffic) {
		for (int ms = 0; ms < 250; ms += 10) {
			snprintf(name, sizeof name, "M4 real loss %d ms into a tick%s", ms, with_traffic ? ", streams" : "");
			PIN(name);
			traffic = with_traffic;
			up(); until_ms(5000, "up"); wire_at_ms(5000 + ms, false, SPEED_1000, DUPLEX_FULL);
			for (int n = 0; n < 4; ++n) { step("poll"); }
			traffic = false;
		}
	}

	// M6: the "new mode" scenarios run in mode "pin" (scenarios()), with the link back at another speed or duplex
	PIN("M6 back at 100 half duplex between two polls");
	up(); until_ms(3000, "up"); wire(false, SPEED_1000); wire_mode(true, SPEED_100, DUPLEX_HALF);
	for (int n = 0; n < 4; ++n) { step("poll"); }

	// M7: the link changes at each read of a full poll (a safety poll, then an event poll), and in 0050's wait
	for (unsigned k = 0; k < ARRAY_SIZE(regs); ++k) {
		snprintf(name, sizeof name, "M7 link down at the %s read of a safety poll", reg_names[k]);
		PIN(name);
		up(); until_ms(10000, "before"); wire_at(regs[k], 1, false, SPEED_1000);
		for (int n = 0; n < 10; ++n) { step("poll"); }
		snprintf(name, sizeof name, "M7 link back at 100 at the %s read of an event poll", reg_names[k]);
		PIN(name);
		up(); until_ms(3000, "up"); wire(false, SPEED_1000); wire_at(regs[k], 1, true, SPEED_100);
		for (int n = 0; n < 10; ++n) { step("poll"); }
	}
	PIN("M7 link back during the wait of an event poll");
	up(); until_ms(3000, "up"); wire(false, SPEED_1000); in_window_wire(true, SPEED_1000);
	for (int n = 0; n < 10; ++n) { step("poll"); }
	PIN("M7 link back at 100 during the wait of an event poll");
	up(); until_ms(3000, "up"); wire(false, SPEED_1000); in_window_wire(true, SPEED_100);
	for (int n = 0; n < 10; ++n) { step("poll"); }
	PIN("M7 link down, BMSR misread as up at the event poll (the PHY did the read)");
	up(); until_ms(3000, "up"); wire(false, SPEED_1000); inject_consumed_as(MII_BMSR, 1, 0x796d);
	for (int n = 0; n < 10; ++n) { step("poll"); }
	PIN("M7 link down during the wait of a safety poll's link-down reading");
	up(); until_ms(10000, "before"); inject(MII_BMSR, 1, 0x7969); in_window_wire(false, SPEED_1000);
	for (int n = 0; n < 10; ++n) { step("poll"); }

	// M14: a PHY that stops answering MDIO at 2 s with the link up and the pin deasserted (0053 with the pin): each
	// poll to 20 s, then a cable pull at 40 s
	static const struct { const char *name; int clears, fails; } wedges[] = {
		{"M14 wedge with the link up, over at the reset", 0, 0},
		{"M14 wedge with the link up, over 2 polls after the reset", 2, 0},
		{"M14 wedge with the link up, the set-up after the reset fails once", 0, 1},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(wedges); ++k) {
		PIN(wedges[k].name);
		up(); until_ms(2000, "up"); wedged = true; wedge_clears = wedges[k].clears; init_fails = wedges[k].fails;
		while (now_ms() < 20000) { step("poll"); }
		until_ms(40000, "40 s"); wire(false, SPEED_1000); step("cable pulled"); step("poll"); step("poll");
	}
	PIN("M14 wedge with the link up that a reset does not end");
	up(); until_ms(2000, "up"); wedged = true; wedge_clears = -1;
	while (now_ms() < 600000) { step("poll"); }

	// M15: the same with an event pending: the pin held low while ISR cannot be read
	PIN("M15 wedge with an event pending");
	up(); until_ms(2000, "up"); wire(false, SPEED_1000); wire(true, SPEED_1000); wedged = true;
	while (now_ms() < 20000) { step("poll"); }
	until_ms(40000, "40 s"); wire(false, SPEED_1000); step("cable pulled"); step("poll"); step("poll");

	// M22: the pin stuck deasserted at 1 s as the link drops; back at 4 s at 100, a mode change no poll saw; the
	// latch of the drop taken by another reader of BMSR, or by a misread BMSR at the safety poll (0xffff, the PHY
	// did the read)
	for (int misread = 0; misread < 2; ++misread) {
		PIN(misread ? "M22 pin stuck deasserted, link back at 100, BMSR misread at the safety poll"
			    : "M22 pin stuck deasserted, link back at 100, BMSR read by another reader");
		up(); until_ms(1000, "1 s"); pin_mode = PIN_STUCK_DEASSERTED; i1_holds = false; wire(false, SPEED_1000);
		until_ms(4000, "4 s"); wire(true, SPEED_100);
		if (misread) {
			inject_consumed_full(MII_BMSR, 1);
		} else {
			bmsr_reader();
		}
		while (now_ms() < 24000) { step("poll"); }
	}

	// M3: an idle link for an hour
	PIN("M3 idle link, one hour");
	up(); until_ms(3600000, "one hour");

	// M5: from no link, the link up at offsets into a tick
	for (int p = 0; p <= 240; p += 10) {
		snprintf(name, sizeof name, "M5 link up %d ms into a tick", p);
		PIN(name);
		up(); wire(false, SPEED_1000); step("down"); step("down");
		until_ms(5000, "before");
		wire_at_ms(5000 + p, true, SPEED_1000, DUPLEX_FULL);
		for (int n = 0; n < 6; ++n) { step("poll"); }
	}

	// M8: an ISR read the PHY does not answer (0xffff, the events left latched), once, 6 and 7 times running
	static const int unanswered[] = {1, 6, 7};
	for (unsigned k = 0; k < ARRAY_SIZE(unanswered); ++k) {
		snprintf(name, sizeof name, "M8 ISR unanswered %d time%s", unanswered[k], unanswered[k] > 1 ? "s" : "");
		PIN(name);
		up(); wire(false, SPEED_1000); wire(true, SPEED_1000);
		for (int n = 0; n < unanswered[k]; ++n) { inject(ISR, 1, 0xffff); step("ISR 0xffff"); }
		while (now_ms() < 8000) { step("poll"); }
	}

	// M9: an ISR read the PHY took, its value misread; and the same without the misread
	static const int misread[] = {0x0000, 0x0400, 0x2c80, 0xffff};
	for (unsigned k = 0; k < ARRAY_SIZE(misread); ++k) {
		snprintf(name, sizeof name, "M9 ISR consumed, read as 0x%04x", misread[k]);
		PIN(name);
		up(); wire(false, SPEED_1000); inject_consumed_as(ISR, 1, misread[k]); step("ISR misread");
		for (int n = 0; n < 3; ++n) { step("poll"); }
	}
	PIN("M9 ISR clean");
	up(); wire(false, SPEED_1000); step("ISR misread");
	for (int n = 0; n < 3; ++n) { step("poll"); }

	// M10: the pin stuck asserted from the first poll, for 2 minutes; and at the attach
	PIN("M10 pin stuck asserted");
	up(); pin_mode = PIN_STUCK_ASSERTED; i1_holds = false;
	while (now_ms() < 20000) { step("tick"); }
	until_ms(120000, "120 s");
	PIN("M10 pin stuck asserted at the attach");
	start_pin_mode = PIN_STUCK_ASSERTED; up(); i1_holds = false;
	while (now_ms() < 10000) { step("poll"); }

	// M11: the pin stuck deasserted, then a real loss; the link back; a second loss
	PIN("M11 pin stuck deasserted, then a real loss");
	up(); pin_mode = PIN_STUCK_DEASSERTED; i1_holds = false;
	until_ms(3000, "3 s"); wire(false, SPEED_1000);
	while (now_ms() < 16000) { step("poll"); }
	wire(true, SPEED_1000);
	while (now_ms() < 20000) { step("back"); }
	wire(false, SPEED_1000);
	while (now_ms() < 34000) { step("second loss"); }

	// M12: the pin inverted; M13: CFG3 and MICR writes that do not reach the PHY: the arm fails
	PIN("M12 pin inverted");
	start_pin_mode = PIN_INVERTED; up(); step("poll");
	wire(false, SPEED_1000); step("down"); step("down");
	wire(true, SPEED_100); step("back"); step("back"); step("poll");
	PIN("M13 CFG3 and MICR writes dropped");
	start_drop_writes = true; up(); step("poll");
	wire(false, SPEED_1000); step("down"); step("down");
	wire(true, SPEED_100); step("back"); step("back"); step("poll");
	// M13: the writes dropped until 30 s; the port down and up at 40 s sets the PHY up again (config_init)
	PIN("M13 writes dropped until 30 s, the port down and up at 40 s");
	start_drop_writes = true; up(); until_ms(30000, "30 s");
	drop_writes = false;
	until_ms(40000, "40 s"); port_cycle();
	while (now_ms() < 50000) { step("after"); }

	// M38: a set-up at 1 s whose arm fails, and what its clean-up (MICR 0, CFG3 0x0280, each read back) can confirm;
	// the link lost at 10 s and back at 12 s; set up again at 30 s with every write reaching the PHY
	for (int k = 0; k < 6; ++k) {
		static const char *const what[] = {
			"every MICR and CFG3 write lost",
			"FORCE_INTERRUPT set, the next six CFG3 0x0280 writes lost (A5 and the clean-up)",
			"FORCE_INTERRUPT set, the next three CFG3 0x0280 writes lost (A5 only)",
			"A6's MICR read back as 0xffff three times, the next four MICR 0 writes lost",
			"A6's MICR read back as 0xffff three times, the next two MICR 0 writes lost",
			"A6's first MICR read back as 0xffff",
		};
		char name[160];

		snprintf(name, sizeof name, "M38 set up at 1 s: %s", what[k]);
		PIN(name);
		up(); until_ms(1000, "1 s");
		switch (k) {
		case 0:
			drop_writes = true;
			break;
		case 1:
		case 2:
			drop_next(CFG3, 0x0280, 1, k == 1 ? 6 : 3);
			break;
		case 3:
		case 4:
		case 5:
			for (int n = 1; n <= (k == 5 ? 1 : 3); ++n) {
				inject_setup(MICR, n, 0xffff);
			}
			if (k != 5) {
				drop_next(MICR, 0x0000, 1, k == 3 ? 4 : 2);
			}
			break;
		}
		setup_cycle();
		drop_writes = false;
		step("set up");
		wire_at_ms(10000, false, SPEED_1000, DUPLEX_FULL);
		wire_at_ms(12000, true, SPEED_1000, DUPLEX_FULL);
		while (now_ms() < 29000) { step("poll"); }
		setup_cycle();
		step("set up again");
		while (now_ms() < 40000) { step("after"); }
	}

	// M16: MICR cleared behind the driver at 5 s, a real loss at 15 s
	PIN("M16 MICR cleared behind the driver, then a real loss");
	up(); until_ms(5000, "5 s"); reg_micr = 0; i1_holds = false;
	until_ms(15000, "15 s"); wire(false, SPEED_1000);
	while (now_ms() < 30000) { step("poll"); }

	// M17: ethtool -r
	PIN("M17 ethtool -r");
	up(); relink(); step_ms = 0;
	step("ethtool -r"); step("ethtool -r"); step_ms = -1;
	for (int n = 0; n < 5; ++n) { step("poll"); }
	PIN("M17 ethtool -r, polls at the timer's phase");
	up(); until_ms(3100, "3.1 s"); relink();
	for (int n = 0; n < 12; ++n) { step("poll"); }

	// M18: a partner flapping, the link toggled every 250 ms for 30 s (half way between two ticks)
	PIN("M18 partner flapping for 30 s");
	up();
	for (int k = 0; k < 120; ++k) { wire_at_ms(125 + 250 * k, k % 2, SPEED_1000, DUPLEX_FULL); }
	while (now_ms() < 35000) { step("flap"); }

	// M19: a link-down BMSR reading at a safety poll, the wire up; with and without frames received
	for (int streams = 0; streams < 2; ++streams) {
		PIN(streams ? "M19 BMSR link low at a safety poll, streams" : "M19 BMSR link low at a safety poll");
		traffic = streams;
		up(); until_ms(5000, "5 s"); inject_full(MII_BMSR, 1, 0x7969);
		while (now_ms() < 15000) { step("poll"); }
		traffic = false;
	}

	// M20: poll interval
	PIN("M20 poll interval");
	up(); step("armed"); step("armed");
	wire(false, SPEED_1000); step("down"); step("down");
	until_ms(5000, "5 s");

	// M25: ethtool settings applied with the link up (phylib's PHY_UP, ethtool -s with the same settings) at 6 s,
	// after the same unseen drop: the pin stuck deasserted, MICR lost, or ISR taken by another reader. The
	// advertisement set-up's BMSR read takes the drop's latch. And the first with the second PHYSTS read of the
	// PHY_UP poll 0xffff: that poll cannot decide, the next must, on the record of the MAC's mode
	static const char *const settings[] = {
		"M25 ethtool settings with the link up, pin stuck deasserted, the drop unseen",
		"M25 ethtool settings with the link up, MICR lost, the drop unseen",
		"M25 ethtool settings with the link up, ISR read by another reader, the drop unseen",
		"M25 ethtool settings with the link up, pin stuck deasserted, the drop unseen, PHYSTS 0xffff at PHY_UP",
	};
	for (unsigned k = 0; k < ARRAY_SIZE(settings); ++k) {
		PIN(settings[k]);
		up(); until_ms(1000, "1 s"); i1_holds = false;
		if (k == 0 || k == 3) {
			pin_mode = PIN_STUCK_DEASSERTED;
		} else if (k == 1) {
			reg_micr = 0;
		}
		until_ms(2000, "2 s"); wire(false, SPEED_1000);
		if (k == 2) {
			reg_isr = 0;
		}
		until_ms(5000, "5 s"); wire(true, SPEED_100);
		if (k == 2) {
			reg_isr = 0;
		}
		until_ms(6000, "6 s"); phy.state = PHY_UP;
		if (k == 3) {
			inject_full(PHYSTS, 2, 0xffff);
		}
		while (now_ms() < 9000) { step("settings applied"); }
		until_ms(180000, "180 s");
	}

	// M26: a loss just after a safety poll, its ISR events taken by another reader; at the next safety poll BMSR
	// is misread 0xffff (the PHY did the read, its latch taken) and PHYSTS reads no link
	PIN("M26 a loss, ISR read by another reader, BMSR misread at the safety poll");
	up(); until_ms(11000, "11 s"); wire(false, SPEED_1000); reg_isr = 0; i1_holds = false;
	inject_consumed_full(MII_BMSR, 1);
	while (now_ms() < 33000) { step("poll"); }

	// M27: one misread PHYSTS at a safety poll, the link unchanged: 1000 half for 1000 full, 1000 full for 100 full
	PIN("M27 PHYSTS misread 0x8f02 at a safety poll, the link at 1000 full");
	up(); until_ms(5000, "5 s"); inject_full(PHYSTS, 1, 0x8f02);
	while (now_ms() < 24000) { step("poll"); }
	PIN("M27 PHYSTS misread 0xffff at a safety poll, the link at 100 full");
	start(PHY_POLL, false, SPEED_100); until_ms(5000, "5 s"); inject_full(PHYSTS, 1, 0xffff);
	while (now_ms() < 24000) { step("poll"); }

	// M29: a working pin; BMCR misread 0xffff twice at three safety polls: 0048 takes the link down (its own change,
	// no event), the next poll brings it up
	PIN("M29 BMCR misread twice at three safety polls, the pin working");
	up();
	for (int k = 0; k < 3; ++k) {
		until_ms(5000 + 20000 * k, "before");
		inject_full(MII_BMCR, 1, 0xffff); inject_full(MII_BMCR, 2, 0xffff);
		while (now_ms() < 20000 * (k + 1)) { step("poll"); }
	}
	until_ms(80000, "80 s");

	// M30: 1000 full, a loss at 2 s and the link back at 100 full at 5 s, ISR and BMSR's latch taken by another
	// reader: the MAC was not given 100. The pin working, stuck deasserted, or not armed (CFG3 and MICR writes
	// dropped at the attach; polls a second apart, so the loss and the return both at 2 s). At the first 1, 2 or 3
	// full polls after the return, the poll's PHYSTS read 0xffff, or 0xec02 (the reserved speed code, the link
	// bits set), or 0xa702 (the MAC's 1000 full and the link bit, not resolved), or the second PHYSTS read 0xffff, or
	// both reads 0xffff (no second read follows a first that is not valid).
	static const char *const pins[] = {"the pin working", "the pin stuck deasserted", "the pin not armed"};
	static const struct { const char *name; int first, second; } subs[] = {
		{"PHYSTS 0xffff", 0xffff, 0},
		{"PHYSTS 0xec02", 0xec02, 0},
		{"PHYSTS 0xa702", 0xa702, 0},
		{"the second PHYSTS 0xffff", 0, 0xffff},
		{"both PHYSTS 0xffff", 0xffff, 0xffff},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(pins); ++k) {
		for (unsigned s = 0; s < ARRAY_SIZE(subs); ++s) {
			for (int polls = 1; polls <= 3; ++polls) {
				snprintf(name, sizeof name, "M30 back at 100 unseen, %s, %s at %d full poll%s", pins[k],
					 subs[s].name, polls, polls > 1 ? "s" : "");
				PIN(name);
				start_drop_writes = k == 2;
				up(); i1_holds = false;
				if (k == 1) {
					pin_mode = PIN_STUCK_DEASSERTED;
				}
				until_ms(2000, "2 s"); wire(false, SPEED_1000); reg_isr = 0;
				if (k < 2) {
					until_ms(5000, "5 s");
				}
				wire_mode(true, SPEED_100, DUPLEX_FULL); reg_isr = 0; bmsr_reader();
				for (int n = 1; n <= polls; ++n) {
					if (subs[s].first) {
						inject_kth(n, PHYSTS, 1, subs[s].first);
					}
					if (subs[s].second) {
						inject_kth(n, PHYSTS, 2, subs[s].second);
					}
				}
				while (now_ms() < 30000) { step("poll"); }
				until_ms(180000, "180 s");
			}
		}
	}

	// M31: a loss at 15.3 s (between the polls at 15.25 s and 15.5 s), ISR taken by another reader at once, BMSR
	// misread 0xffff at the next full poll (the PHY did the read, its latch taken): a 10 half link whose PHYSTS
	// reads 0x0002 on the dead wire, and a 1000 full link whose PHYSTS reads 0xa802 (resolved at 1000 full, no
	// link)
	static const struct { const char *name; int speed, duplex, dead; } losses[] = {
		{"M31 10 half link lost, PHYSTS 0x0002, ISR taken, BMSR misread", SPEED_10, DUPLEX_HALF, 0x0002},
		{"M31 1000 full link lost, PHYSTS 0xa802, ISR taken, BMSR misread", SPEED_1000, DUPLEX_FULL, 0xa802},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(losses); ++k) {
		PIN(losses[k].name);
		start_duplex = losses[k].duplex;
		start(PHY_POLL, false, losses[k].speed); dead_physts = losses[k].dead;
		until_ms(15250, "15.25 s"); wire(false, losses[k].speed); reg_isr = 0; i1_holds = false;
		inject_consumed_full(MII_BMSR, 1);
		while (now_ms() < 40000) { step("poll"); }
	}

	// M32: the INT line held low (a short, another driver), not the GPIO's reading alone: an input held low powers
	// the PHY down (0042's held-line model). a: low from 1 s, the PHY silent from 9 s (0053's reset), released at
	// 20 s; b: low from 1 s, phylib sets the PHY up at 10 s, released at 30 s; c: low at the attach, released at
	// 30 s. Then the port down and up. Without the pin the pad is an input all the time, as in 4.0.4.
	PIN("M32 line held low from 1 s, the PHY silent from 9 s, released at 20 s");
	up(); until_ms(1000, "1 s"); pin_mode = PIN_HELD_LOW; i1_holds = false;
	until_ms(9000, "9 s"); wedged = true;
	while (now_ms() < 20000) { step("held low"); }
	pin_mode = PIN_OK;
	while (now_ms() < 35000) { step("released"); }
	port_cycle();
	while (now_ms() < 45000) { step("port down and up"); }
	PIN("M32 line held low from 1 s, set up at 10 s, released at 30 s");
	up(); until_ms(1000, "1 s"); pin_mode = PIN_HELD_LOW; i1_holds = false;
	until_ms(10000, "10 s"); phy_init_hw(&phy);
	while (now_ms() < 30000) { step("held low"); }
	pin_mode = PIN_OK;
	while (now_ms() < 35000) { step("released"); }
	port_cycle();
	while (now_ms() < 45000) { step("port down and up"); }
	PIN("M32 line held low at the attach, released at 30 s");
	start_pin_mode = PIN_HELD_LOW; up(); i1_holds = false;
	while (now_ms() < 30000) { step("held low"); }
	pin_mode = PIN_OK;
	while (now_ms() < 35000) { step("released"); }
	port_cycle();
	while (now_ms() < 45000) { step("port down and up"); }

	// M33: phylib sets the PHY up at 3 s with the link up, the first BMCR read of the set-up replaced: misread
	// 0x08a0, 0x796d or 0xffff, or a real power-down (0x1940); after it, the port down and up at 15 s
	static const int bmcr[] = {0x08a0, 0x796d, 0xffff, 0x1940};
	for (unsigned k = 0; k < ARRAY_SIZE(bmcr); ++k) {
		snprintf(name, sizeof name, "M33 set up at 3 s, BMCR read as 0x%04x%s", bmcr[k],
			 bmcr[k] == 0x1940 ? ", the PHY powered down" : "");
		PIN(name);
		up(); until_ms(3000, "3 s"); i1_holds = false;
		if (bmcr[k] == 0x1940) {
			pdown = true;
		}
		init_with_bmcr(bmcr[k]);
		while (now_ms() < 15000) { step("poll"); }
		port_cycle();
		while (now_ms() < 20000) { step("port down and up"); }
	}

	// M34: an idle 1000 full link; one read replaced at the first full poll after 5 s (a safety poll)
	static const struct { const char *name; int reg, value; bool consumed, streams; } one[] = {
		{"ISR 0xffff, not taken", ISR, 0xffff, false, false},
		{"ISR taken, read as 0x0280 (reserved bits)", ISR, 0x0280, true, false},
		{"PHYSTS 0xffff", PHYSTS, 0xffff, false, false},
		{"PHYSTS shifted left, 0x5e04", PHYSTS, 0x5e04, false, false},
		{"PHYSTS shifted right, 0x5781", PHYSTS, 0x5781, false, false},
		{"BMCR 0xffff", MII_BMCR, 0xffff, false, false},
		{"BMSR link low 0x7969", MII_BMSR, 0x7969, false, false},
		{"BMSR link low 0x7969, streams", MII_BMSR, 0x7969, false, true},
		{"PHYIDR2 shifted left, 0x4462", MII_PHYSID2, 0x4462, false, false},
		{"PHYIDR2 shifted right, 0x5118", MII_PHYSID2, 0x5118, false, false},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(one); ++k) {
		if (one[k].reg == ISR && !pin_present) {
			continue;   // read by 0055 only
		}
		snprintf(name, sizeof name, "M34 idle link, %s at a safety poll", one[k].name);
		PIN(name);
		traffic = one[k].streams;
		up(); until_ms(5000, "5 s");
		add((struct fault){.reg = one[k].reg, .nth = 1, .value = one[k].value, .consumed = one[k].consumed,
				   .first_full = true});
		while (now_ms() < 25000) { step("poll"); }
		traffic = false;
	}

	// M35: the line stuck asserted for 60 s, then released; the link down and back between every two ticks for
	// 30 s (a partner flapping, the link up at each poll); the link down for 60 s
	PIN("M35 line stuck asserted for 60 s");
	up(); pin_mode = PIN_STUCK_ASSERTED; i1_holds = false;
	while (now_ms() < 60000) { step("stuck"); }
	pin_mode = PIN_OK;
	while (now_ms() < 75000) { step("released"); }
	PIN("M35 link down and back between every two ticks for 30 s");
	up(); i1_holds = false;
	for (int k = 0; k < 120; ++k) {
		wire_at_ms(100 + 250 * k, false, SPEED_1000, DUPLEX_FULL);
		wire_at_ms(200 + 250 * k, true, SPEED_1000, DUPLEX_FULL);
	}
	while (now_ms() < 45000) { step("flap"); }
	PIN("M35 link down for 60 s");
	up(); wire(false, SPEED_1000);
	while (now_ms() < 60000) { step("down"); }
	wire(true, SPEED_1000);
	while (now_ms() < 75000) { step("back"); }

	// M36: an idle 1000 full link; at a safety poll its PHYSTS read 0x6c02 (100 full, valid), then both reads
	PIN("M36 PHYSTS read 0x6c02 once at a safety poll");
	up(); until_ms(5000, "5 s"); inject_full(PHYSTS, 1, 0x6c02);
	while (now_ms() < 25000) { step("poll"); }
	PIN("M36 PHYSTS read 0x6c02 twice at a safety poll");
	up(); until_ms(5000, "5 s"); inject_full(PHYSTS, 1, 0x6c02); inject_full(PHYSTS, 2, 0x6c02);
	while (now_ms() < 25000) { step("poll"); }

	// M37: from no link, the link up between a poll's PHYSTS read and its BMCR read (PHYSTS read with no link: the
	// MAC given 10 half); a 100 full link up at a poll whose PHYSTS reads 0xffff (the MAC given 1000 full)
	static const int race_speeds[] = {SPEED_100, SPEED_1000};
	for (unsigned k = 0; k < ARRAY_SIZE(race_speeds); ++k) {
		snprintf(name, sizeof name, "M37 link up at %d after the PHYSTS read of a poll, from no link",
			 race_speeds[k]);
		PIN(name);
		up(); wire(false, SPEED_1000); until_ms(3000, "down");
		wire_at_full(MII_BMCR, 1, true, race_speeds[k]);
		while (now_ms() < 20000) { step("poll"); }
		until_ms(180000, "180 s");
	}
	PIN("M37 link up at 100, PHYSTS 0xffff at the link-up poll, from no link");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	wire(true, SPEED_100); inject_full(PHYSTS, 1, 0xffff);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// the same race, PHYSTS read again at the link-up poll 0x0402 (link, not resolved, 10 half), the third read right
	PIN("M37 link up at 100 after the PHYSTS read of a poll, read again unresolved, from no link");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	wire_at_full(MII_BMCR, 1, true, SPEED_100); inject_full(PHYSTS, 2, 0x0402);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// a PHYSTS that never shows the mode resolved, 0x6702 (100 full, bit 11 clear): held, then up as before 0056
	PIN("M37 link up at 100, PHYSTS never resolved (0x6702), from no link");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	physts_unresolved = true; wire(true, SPEED_100);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// the same, at the third link-up poll (the hold limit): its last read one bit off, 0x4e05 (100 half, resolved)
	// or 0xce05 (the reserved speed code); all three reads 0xffff; one read 0x4e05, first or second, the other two
	// agreeing; no two agreeing (0x4702 100 half, 0x2702 10 full, then 0x6702). 0: the read as the wire gives it
	static const struct { const char *how; int read[3]; } limit[] = {
		{"the third poll's last read 0x4e05", {0, 0, 0x4e05}},
		{"the third poll's last read 0xce05", {0, 0, 0xce05}},
		{"the third poll's reads 0xffff", {0xffff, 0xffff, 0xffff}},
		{"the third poll's reads 0x4e05, 0x6702, 0x6702", {0x4e05, 0, 0}},
		{"the third poll's reads 0x6702, 0x4e05, 0x6702", {0, 0x4e05, 0}},
		{"the third poll's reads 0x4702, 0x2702, 0x6702", {0x4702, 0x2702, 0}},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(limit); ++k) {
		snprintf(name, sizeof name, "M37 link up at 100, PHYSTS never resolved (0x6702), %s, from no link",
			 limit[k].how);
		PIN(name);
		start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
		physts_unresolved = true; wire(true, SPEED_100);
		for (int nth = 1; nth <= 3; ++nth) {
			if (limit[k].read[nth - 1]) {
				inject_kth(3, PHYSTS, nth, limit[k].read[nth - 1]);
			}
		}
		while (now_ms() < 20000) { step("poll"); }
		until_ms(180000, "180 s");
	}
	// the same, the link lost at the third link-up poll: before its second PHYSTS read; or after the second held
	// poll, the next poll's second BMSR read 0xffff. Back at 20 s
	PIN("M37 link up at 100, PHYSTS never resolved (0x6702), lost before the third poll's second read, back at 20 s");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	physts_unresolved = true; wire(true, SPEED_100); step("held"); step("held");
	wire_at(PHYSTS, 2, false, SPEED_100);
	while (now_ms() < 20000) { step("poll"); }
	wire(true, SPEED_100);
	while (now_ms() < 30000) { step("back"); }
	until_ms(180000, "180 s");
	PIN("M37 link up at 100, PHYSTS never resolved (0x6702), lost after two held polls, a BMSR read missed, back "
	    "at 20 s");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	physts_unresolved = true; wire(true, SPEED_100); step("held"); step("held");
	wire(false, SPEED_100); inject_full(MII_BMSR, 2, 0xffff);
	while (now_ms() < 20000) { step("poll"); }
	wire(true, SPEED_100);
	while (now_ms() < 30000) { step("back"); }
	until_ms(180000, "180 s");
	// a link down, the second BMSR read 0xffff at three polls running; back at 20 s
	PIN("M37 link down, the second BMSR read 0xffff at three polls running, back at 20 s");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	for (int k = 1; k <= 3; ++k) {
		inject_kth(k, MII_BMSR, 2, 0xffff);
	}
	while (now_ms() < 20000) { step("poll"); }
	wire(true, SPEED_100);
	while (now_ms() < 30000) { step("back"); }
	until_ms(180000, "180 s");
	// a link up at 100 (resolved) whose PHYSTS reads 0xffff at every read of three polls
	PIN("M37 link up at 100, PHYSTS 0xffff at every read of three polls, from no link");
	start(PHY_POLL, false, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	wire(true, SPEED_100);
	for (int k = 1; k <= 3; ++k) {
		for (int nth = 1; nth <= 3; ++nth) {
			inject_kth(k, PHYSTS, nth, 0xffff);
		}
	}
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// a 1000 full link lost, PHYSTS on the dead wire 0xa802 (the mode before, no link), back after the PHYSTS read
	// of a poll: at 100 full; downshifted to 100 full, phylib's mode 1000 full; at 1000 full, the second PHYSTS read
	// one bit late, 0x5e05 (a valid 100 half)
	static const struct { const char *how; int speed, read2; bool downshift; } stale[] = {
		{"back at 100", SPEED_100, 0, false},
		{"back downshifted to 100 (phylib's mode 1000 full)", SPEED_100, 0, true},
		{"back at 1000, PHYSTS read again as 0x5e05", SPEED_1000, 0x5e05, false},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(stale); ++k) {
		snprintf(name, sizeof name, "M37 1000 full link lost, PHYSTS 0xa802, %s after the PHYSTS read of a poll",
			 stale[k].how);
		PIN(name);
		up(); dead_physts = 0xa802; wire(false, SPEED_1000); until_ms(3000, "down");
		if (stale[k].downshift) {
			aneg_own = true; aneg_speed = SPEED_1000; aneg_duplex = DUPLEX_FULL;
		}
		wire_at_full(MII_BMCR, 1, true, stale[k].speed);
		if (stale[k].read2) {
			inject_full(PHYSTS, 2, stale[k].read2);
		}
		while (now_ms() < 20000) { step("poll"); }
		until_ms(180000, "180 s");
	}
	// the link up between two polls: PHYSTS read one bit late at the link-up poll, 0x5e05 for 1000 full 0xaf02;
	// downshifted to 100 full, phylib's mode 1000 full; at 100 half by parallel detection, phylib's mode unknown
	PIN("M37 link up at 1000 between polls, PHYSTS read as 0x5e05 at the link-up poll, from no link");
	up(); wire(false, SPEED_1000); until_ms(3000, "down");
	wire(true, SPEED_1000); inject_full(PHYSTS, 1, 0x5e05);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	PIN("M37 link up between polls downshifted to 100 full (phylib's mode 1000 full), from no link");
	up(); wire(false, SPEED_1000); until_ms(3000, "down");
	aneg_own = true; aneg_speed = SPEED_1000; aneg_duplex = DUPLEX_FULL; wire(true, SPEED_100);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// phylib's mode 1000 full, the PHY at 100 half, up after the PHYSTS read of a poll: two values in a row at 100
	// half decide; and at 1000 full between polls, PHYSTS read late as 0x9e05 (1000 half, resolved)
	PIN("M37 link up at 100 half after the PHYSTS read of a poll (phylib's mode 1000 full), from no link");
	up(); wire(false, SPEED_1000); until_ms(3000, "down");
	aneg_own = true; aneg_speed = SPEED_1000; aneg_duplex = DUPLEX_FULL; wire_duplex = DUPLEX_HALF;
	wire_at_full(MII_BMCR, 1, true, SPEED_100);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	PIN("M37 link up at 1000 between polls, PHYSTS read as 0x9e05 at the link-up poll, from no link");
	up(); wire(false, SPEED_1000); until_ms(3000, "down");
	wire(true, SPEED_1000); inject_full(PHYSTS, 1, 0x9e05);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	PIN("M37 link up between polls at 100 half by parallel detection (phylib's mode unknown), from no link");
	up(); wire(false, SPEED_1000); until_ms(3000, "down");
	aneg_own = true; aneg_speed = SPEED_UNKNOWN; aneg_duplex = DUPLEX_UNKNOWN; wire_mode(true, SPEED_100, DUPLEX_HALF);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	// autonegotiation off here, 100 full: the race; the link down, the second of the two BMSR reads 0xffff, back
	// at 20 s
	PIN("M37 forced 100 full, link up after the PHYSTS read of a poll, from no link");
	start(PHY_POLL, true, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	wire_at_full(MII_BMCR, 1, true, SPEED_100);
	while (now_ms() < 20000) { step("poll"); }
	until_ms(180000, "180 s");
	PIN("M37 forced 100 full, link down, the second BMSR read 0xffff, back at 20 s");
	start(PHY_POLL, true, SPEED_100); wire(false, SPEED_100); until_ms(3000, "down");
	inject_full(MII_BMSR, 2, 0xffff);
	while (now_ms() < 20000) { step("poll"); }
	wire(true, SPEED_100);
	while (now_ms() < 25000) { step("back"); }
	until_ms(180000, "180 s");

	// M41: a forced 10 or 100 full link (autonegotiation off) with the pin armed: idle, a loss at 30.1 s, back at
	// 40 s (a forced link up between the PHYSTS and BMCR reads of a poll is M37's)
	PIN("M41 forced 10 full, a loss at 30.1 s, back at 40 s");
	start(PHY_POLL, true, SPEED_10);
	wire_at_ms(30100, false, SPEED_10, DUPLEX_FULL);
	wire_at_ms(40000, true, SPEED_10, DUPLEX_FULL);
	while (now_ms() < 60000) { step("poll"); }
	PIN("M41 forced 100 full, a loss at 30.1 s, back at 40 s");
	start(PHY_POLL, true, SPEED_100);
	wire_at_ms(30100, false, SPEED_100, DUPLEX_FULL);
	wire_at_ms(40000, true, SPEED_100, DUPLEX_FULL);
	while (now_ms() < 60000) { step("poll"); }
	PIN("M41 forced 10 half, a loss at 30.1 s, back at 40 s");
	start_duplex = DUPLEX_HALF;
	start(PHY_POLL, true, SPEED_10);
	wire_at_ms(30100, false, SPEED_10, DUPLEX_HALF);
	wire_at_ms(40000, true, SPEED_10, DUPLEX_HALF);
	while (now_ms() < 60000) { step("poll"); }
	PIN("M41 forced 100 half, a loss at 30.1 s, back at 40 s");
	start_duplex = DUPLEX_HALF;
	start(PHY_POLL, true, SPEED_100);
	wire_at_ms(30100, false, SPEED_100, DUPLEX_HALF);
	wire_at_ms(40000, true, SPEED_100, DUPLEX_HALF);
	while (now_ms() < 60000) { step("poll"); }
	// an idle hour's MDIO reads: genphy's shortcut for a link that stays up is for autonegotiation only, so a
	// forced link's full polls read CTRL1000, STAT1000 and BMCR again too
	PIN("M41 forced 100 full, idle an hour");
	start(PHY_POLL, true, SPEED_100); until_ms(3600000, "an hour");
	// the pin's event lost (the line stuck deasserted from 20 s): a loss at 30.3 s, just after a safety poll, back
	// at 50 s
	PIN("M41 forced 100 full, the pin stuck deasserted, a loss at 30.3 s, back at 50 s");
	start(PHY_POLL, true, SPEED_100); until_ms(20000, "armed"); pin_mode = PIN_STUCK_DEASSERTED; i1_holds = false;
	wire_at_ms(30300, false, SPEED_100, DUPLEX_FULL);
	wire_at_ms(50000, true, SPEED_100, DUPLEX_FULL);
	while (now_ms() < 60000) { step("poll"); }
	// PHYSTS at a safety poll: not resolved (bit 11 clear, 0x6702); one sample at 100 half, the second at 100 full
	PIN("M41 forced 100 full, PHYSTS 0x6702 (not resolved) at a safety poll");
	start(PHY_POLL, true, SPEED_100); until_ms(20000, "armed"); inject_full(PHYSTS, 1, 0x6702);
	while (now_ms() < 40000) { step("poll"); }
	PIN("M41 forced 100 full, one PHYSTS sample at 100 half at a safety poll");
	start(PHY_POLL, true, SPEED_100); until_ms(20000, "armed"); inject_full(PHYSTS, 1, 0x4f02);
	while (now_ms() < 40000) { step("poll"); }
	// one sample at 10 full (0x2f02), the second right; one at 100 half, the second at 100 half not resolved (0x4702)
	PIN("M41 forced 100 full, one PHYSTS sample at 10 full (0x2f02) at a safety poll");
	start(PHY_POLL, true, SPEED_100); until_ms(20000, "armed"); inject_full(PHYSTS, 1, 0x2f02);
	while (now_ms() < 40000) { step("poll"); }
	PIN("M41 forced 100 full, PHYSTS 0x4f02 at a safety poll, read again 0x4702 (bit 11 clear)");
	start(PHY_POLL, true, SPEED_100); until_ms(20000, "armed");
	inject_full(PHYSTS, 1, 0x4f02); inject_full(PHYSTS, 2, 0x4702);
	while (now_ms() < 40000) { step("poll"); }
	// the PHY at 100 half from 30.1 s, its link kept (BMSR up): the duplex alone changed
	PIN("M41 forced 100 full, the PHY at 100 half from 30.1 s, the link kept");
	start(PHY_POLL, true, SPEED_100);
	wire_at_ms(30100, true, SPEED_100, DUPLEX_HALF);
	while (now_ms() < 60000) { step("poll"); }
	// ethtool -s ... duplex half at 30 s: BMCR written, the PHY keeping its link at the new duplex
	PIN("M41 forced 100 full, ethtool -s 100 half at 30 s, the link kept");
	start(PHY_POLL, true, SPEED_100); until_ms(30000, "armed");
	ethtool_set_poll(AUTONEG_DISABLE, SPEED_100, DUPLEX_HALF);
	while (now_ms() < 60000) { step("poll"); }

	// M42: ethtool -s switching autonegotiation off or on, at 30 s, the link up at 100 full and the pin armed: after
	// a loss the pin signals, with a poll first (the loss found there) or not (found at the set-up's poll, the line
	// read before the set-up; or that read failing), the link back at 35 s; and with no loss (the set-up's own
	// restart takes the link down, back 3 polls later)
	static const struct { const char *name; bool from_forced, loss, poll_first, line_fails; } switches[] = {
		{"M42 forced 100 full to autonegotiation, a loss, a poll first", true, true, true, false},
		{"M42 forced 100 full to autonegotiation, a loss, the set-up first", true, true, false, false},
		{"M42 autonegotiation to forced 100 full, a loss, a poll first", false, true, true, false},
		{"M42 autonegotiation to forced 100 full, a loss, the set-up first", false, true, false, false},
		{"M42 forced 100 full to autonegotiation, no loss", true, false, false, false},
		{"M42 autonegotiation to forced 100 full, no loss", false, false, false, false},
		{"M42 forced 100 full to autonegotiation, a loss, the set-up first, its line read failing", true, true, false,
		 true},
	};
	for (unsigned k = 0; k < ARRAY_SIZE(switches); ++k) {
		PIN(switches[k].name);
		start(PHY_POLL, switches[k].from_forced, SPEED_100); until_ms(30000, "armed");
		if (switches[k].loss) {
			wire(false, SPEED_100);
			if (switches[k].poll_first) {
				step("loss");
			}
		}
		if (switches[k].line_fails) {
			line_fails_from = cur_poll + 1;         // the set-up's poll: its line read, before the set-up
			line_fails_to = cur_poll + 2;
		}
		ethtool_set_poll(switches[k].from_forced ? AUTONEG_ENABLE : AUTONEG_DISABLE, SPEED_100, DUPLEX_FULL);
		while (now_ms() < 35000) { step("poll"); }
		if (switches[k].loss) {
			wire(true, SPEED_100);
		}
		while (now_ms() < 60000) { step("back"); }
	}

	// M39: dp83867.int_poll written at run time, the link up and the pin armed: 0 at 5 s, 1 at 20 s; the same with
	// the line held low from the write on (another device on it); a loss and return while it is 0; a port cycle
	// (config_init) while it is 0
	PIN("M39 int_poll 0 at 5 s, 1 at 20 s");
	up(); until_ms(5000, "armed"); write_int_poll(false);
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);
	while (now_ms() < 40000) { step("on"); }
	PIN("M39 int_poll 0 at 5 s with the line held low, 1 at 20 s");
	up(); until_ms(5000, "armed"); pin_mode = PIN_HELD_LOW; write_int_poll(false);
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);
	while (now_ms() < 40000) { step("on"); }
	PIN("M39 int_poll 0 at 5 s, the link lost at 8 s and back at 12 s, 1 at 20 s");
	up(); until_ms(5000, "armed"); write_int_poll(false);
	wire_at_ms(8000, false, SPEED_1000, DUPLEX_FULL);
	wire_at_ms(12000, true, SPEED_1000, DUPLEX_FULL);
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);
	while (now_ms() < 40000) { step("on"); }
	PIN("M39 int_poll 0 at 5 s, the port down and up at 8 s, 1 at 20 s");
	up(); until_ms(5000, "armed"); write_int_poll(false); until_ms(8000, "off"); port_cycle();
	while (now_ms() < 20000) { step("cycled"); }
	write_int_poll(true);
	while (now_ms() < 40000) { step("on"); }
	// written again: the line held low at the arm at 20 s (state 2), freed at 25 s, 1 written again at 30 s; the
	// three MICR 0 writes of the release at 5 s lost (state 3), 0 written again at 10 s
	PIN("M39 int_poll 0 at 5 s with the line held low, 1 at 20 s, freed at 25 s, 1 again at 30 s");
	up(); until_ms(5000, "armed"); pin_mode = PIN_HELD_LOW; write_int_poll(false);
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);
	while (now_ms() < 25000) { step("held"); }
	pin_mode = PIN_OK;
	while (now_ms() < 30000) { step("freed"); }
	write_int_poll(true);
	while (now_ms() < 40000) { step("again"); }
	PIN("M39 int_poll 0 at 5 s, its three MICR 0 writes lost, 0 again at 10 s");
	up(); until_ms(5000, "armed"); drop_next(MICR, 0x0000, 0, 3); write_int_poll(false);
	while (now_ms() < 10000) { step("off"); }
	write_int_poll(false);
	while (now_ms() < 20000) { step("again"); }
	write_int_poll(true);   // as at boot for the next scenario's probe
	// the pin off, 0 written again, then a write of 1 landing at each load of the switch by the next poll (round 2:
	// a count and a value read apart): one arm, whichever word that poll reads
	static const char *const landing[] = {
		"M39 off, 0 written again, 1 landing at the next poll's first load of the switch",
		"M39 off, 0 written again, 1 landing at the next poll's second load of the switch",
		"M39 off, 0 written again, 1 landing at the next poll's third load of the switch",
	};
	for (unsigned k = 0; k < ARRAY_SIZE(landing); ++k) {
		PIN(landing[k]);
		up(); until_ms(5000, "armed"); write_int_poll(false); until_ms(10000, "off");
		write_int_poll(false); write_at_load(true, (int)k);
		while (now_ms() < 30000) { step("on"); }
	}

	// M40: a loss at the first poll after a write: armed, lost at 5.1 s, 0 written before the 5.25 s poll (the
	// line asserted), back at 10 s; off from 5 s, lost at 10.3 s, 1 written before the next poll (the line not
	// read: the pin not armed), back at 15 s; armed at 1000 full, lost (an event poll), 0 written for one poll,
	// then 1: at that poll the link back after the PHYSTS read, PHYSTS 0xa802 on the dead wire, read again 0x5e05
	PIN("M40 armed, lost at 5.1 s, int_poll 0 written before the next poll, back at 10 s");
	up(); until_ms(5000, "armed"); i1_holds = false;
	wire_at_ms(5100, false, SPEED_1000, DUPLEX_FULL); wire_at_ms(10000, true, SPEED_1000, DUPLEX_FULL);
	write_int_poll(false);
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);   // as at boot for the next scenario's probe
	PIN("M40 off from 5 s, lost at 10.3 s, int_poll 1 written before the next poll, back at 15 s");
	up(); until_ms(5000, "armed"); write_int_poll(false); until_ms(10000, "off"); i1_holds = false;
	wire_at_ms(10300, false, SPEED_1000, DUPLEX_FULL); wire_at_ms(15000, true, SPEED_1000, DUPLEX_FULL);
	write_int_poll(true);
	while (now_ms() < 25000) { step("on"); }
	PIN("M40 lost while armed, int_poll 0 for a poll, then 1: back at that poll, PHYSTS 0xa802, read again 0x5e05");
	up(); dead_physts = 0xa802; until_ms(5000, "armed"); i1_holds = false;
	wire(false, SPEED_1000); step("lost");
	write_int_poll(false); step("off");
	write_int_poll(true); wire_at_full(MII_BMCR, 1, true, SPEED_1000); inject_full(PHYSTS, 2, 0x5e05);
	while (now_ms() < 30000) { step("on"); }
	// armed, 0 written: the link lost at the release's MICR read back, after that poll read the line deasserted; 1
	// written before the next poll
	PIN("M40 armed, int_poll 0 written, lost at the release's MICR read back, 1 written before the next poll, back at "
	    "10 s");
	up(); until_ms(5000, "armed"); i1_holds = false;
	write_int_poll(false); wire_at(MICR, 1, false, SPEED_1000); wire_at_ms(10000, true, SPEED_1000, DUPLEX_FULL);
	step("off");
	write_int_poll(true);
	while (now_ms() < 20000) { step("on"); }
	// a failed line read (-ENODEV: the GPIO chip gone) is no level: lost at 5.1 s, the read failing at the next poll,
	// the first after a write of 0, or a gated one; the line read failing from 5 s to 20 s with the link up
	PIN("M40 armed, lost at 5.1 s, int_poll 0 written, the line read failing at the next poll, back at 10 s");
	up(); until_ms(5000, "armed"); i1_holds = false;
	wire_at_ms(5100, false, SPEED_1000, DUPLEX_FULL); wire_at_ms(10000, true, SPEED_1000, DUPLEX_FULL);
	write_int_poll(false); line_fails_from = cur_poll + 1; line_fails_to = cur_poll + 2;
	while (now_ms() < 20000) { step("off"); }
	write_int_poll(true);   // as at boot for the next scenario's probe
	PIN("M40 armed, lost at 5.1 s, the line read failing at the next poll, back at 10 s");
	up(); until_ms(5000, "armed"); i1_holds = false;
	wire_at_ms(5100, false, SPEED_1000, DUPLEX_FULL); wire_at_ms(10000, true, SPEED_1000, DUPLEX_FULL);
	line_fails_from = cur_poll + 1; line_fails_to = cur_poll + 2;
	while (now_ms() < 20000) { step("poll"); }
	PIN("M40 the line read failing from 5 s to 20 s, the link up");
	up(); until_ms(5000, "armed");
	line_fails_from = cur_poll + 1; line_fails_to = INT_MAX;
	while (now_ms() < 20000) { step("failing"); }
	line_fails_to = cur_poll + 1;
	while (now_ms() < 40000) { step("read"); }
	// the line read failing through a port cycle at 5 s: the arm's line steps fail, and say why
	PIN("M40 the line read failing at a port cycle at 5 s");
	up(); until_ms(5000, "armed");
	line_fails_from = cur_poll; line_fails_to = cur_poll + 1;
	port_cycle();
	line_fails_from = line_fails_to = 0;
	while (now_ms() < 15000) { step("cycled"); }
}

#ifdef HAVE_INT_POLL
// the driver's probe of the pin in each combination: int_poll at boot, the property, polled or not, a shared line
// (ti,int-pwdn-output), the GPIO request's result; one line "P|..." each
static void probe_cases(void)
{
	static const long gpio_errs[] = {0, -EPROBE_DEFER, -EBUSY, -ENOENT};

	for (int k = 0; k < 2 * 2 * 2 * 2 * 4; ++k) {
		int boot = k & 1, prop = k >> 1 & 1, irq = k >> 2 & 1 ? 42 : PHY_POLL, shared = k >> 3 & 1;
		long err = gpio_errs[k >> 4];

		memset(&priv, 0, sizeof priv);
		memset(&phy, 0, sizeof phy);
		phy.priv = &priv;
		phy.irq = irq;
		priv.int_output = shared;
		boot_int_poll(boot);
		probe_prop = prop;
		probe_gpio_err = err;
		gpio_requests = 0;
		warnings = 0;
		int rc = dp83867_int_poll_probe(&phy);

		printf("P|int_poll=%d|prop=%d|irq=%d|shared=%d|gpio_err=%ld|rc=%d|taken=%d|requests=%llu|logs=%d\n",
		       boot, prop, irq, shared, err, rc, priv.int_gpio != NULL, gpio_requests, warnings);
	}
	boot_int_poll(true);
}
#endif

int main(void)
{
	scenarios();
	clean = true;
	mode = "clean";
	scenarios();
	clean = false;
#ifdef HAVE_INT_POLL
	// the driver's log of each further mode follows a line "MODE|<mode>"
	pin_present = true;
	boot_int_poll(false);
	mode = "pin off";
	fprintf(stderr, "MODE|%s\n", mode);
	scenarios();
	boot_int_poll(true);
	// "no pin" first: its writes and those of the modes before are 4.0.4's (phy_write's allowlist)
	pin_present = false;
	mode = "no pin";
	fprintf(stderr, "MODE|%s\n", mode);
	pin_scenarios();
	pin_present = true;
	mode = "pin";
	fprintf(stderr, "MODE|%s\n", mode);
	scenarios();
	pin_scenarios();
	mode = "probe";
	fprintf(stderr, "MODE|%s\n", mode);
	probe_cases();
#endif
	return 0;
}
