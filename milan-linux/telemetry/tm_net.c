// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_net.c - the interfaces as the kernel counts them (catalogue 2.7): bytes,
// packets, drops and errors of eth0 and usb0, their carrier changes, eth0's
// speed, and the cap the USB gadget puts on usb0. Then eth0's counters as its
// switch keeps them (tm_ethtool.h): per priority, and per reason of a loss.

#include "tm_collect.h"

#include <stdio.h>

#include "tm_ethtool.h"
#include "tm_read.h"

static const char *const devices[] = {"eth0", "usb0"};
#define DEVICES (sizeof devices / sizeof devices[0])

// Each family and the sysfs statistics behind it, per direction.
struct net_family {
	const char *name;
	const char *rx;
	const char *tx;
};

static const struct net_family families[] = {
	{"board_net_bytes_total", "rx_bytes", "tx_bytes"},
	{"board_net_packets_total", "rx_packets", "tx_packets"},
	{"board_net_drops_total", "rx_dropped", "tx_dropped"},
	{"board_net_errors_total", "rx_errors", "tx_errors"},
};

static bool statistics(struct tm_body *b, const struct net_family *f)
{
	bool any = false;
	tm_family(b, f->name, "counter");
	for (unsigned d = 0; d < DEVICES; ++d) {
		uint64_t v;
		if (tm_read_u64f(&v, "/sys/class/net/%s/statistics/%s", devices[d], f->rx)) {
			tm_u64(b, v, "dev=\"%s\",direction=\"rx\"", devices[d]);
			any = true;
		}
		if (tm_read_u64f(&v, "/sys/class/net/%s/statistics/%s", devices[d], f->tx)) {
			tm_u64(b, v, "dev=\"%s\",direction=\"tx\"", devices[d]);
			any = true;
		}
	}
	return any;
}

// Carrier changes: until the Milan AVB_INTERFACE counters are published, the
// kernel's own count of link ups and downs (not the Milan counters).
static void carrier(struct tm_body *b)
{
	tm_family(b, "board_net_carrier_changes_total", "counter");
	for (unsigned d = 0; d < DEVICES; ++d) {
		uint64_t v;
		if (tm_read_u64f(&v, "/sys/class/net/%s/carrier_up_count", devices[d])) {
			tm_u64(b, v, "dev=\"%s\",direction=\"up\"", devices[d]);
		}
		if (tm_read_u64f(&v, "/sys/class/net/%s/carrier_down_count", devices[d])) {
			tm_u64(b, v, "dev=\"%s\",direction=\"down\"", devices[d]);
		}
	}
}

// What the class A reservation is a share of. With no link the PHY driver
// still gives a speed, 10 Mb/s or the last one: only the carrier tells.
static void link_speed(struct tm_body *b)
{
	uint64_t up, mbps;
	if (!tm_read_u64f(&up, "/sys/class/net/eth0/carrier") || up != 1u) {
		return;
	}
	if (tm_read_u64f(&mbps, "/sys/class/net/eth0/speed") && mbps > 0u) {
		tm_family(b, "board_net_speed_bits_per_second", "gauge");
		tm_u64(b, mbps * 1000000u, "dev=\"eth0\"");
	}
}

// ---- eth0's switch -----------------------------------------------------------------------

// The board's Ethernet is a switch with two ports in use: the one on the wire,
// and the host port, where the CPU's frames come and go. A frame from the
// network is received by the first and sent by the second. The driver names
// the host port's counters with p0_ in front.
struct switch_port {
	const char *label;
	const char *prefix;
};
static const struct switch_port ports[] = {{"wire", ""}, {"host", "p0_"}};
#define PORTS (sizeof ports / sizeof ports[0])
#define PRIORITIES 8u

static bool port_counter(const struct switch_port *p, const char *name, uint64_t *out)
{
	char full[64];
	snprintf(full, sizeof full, "%s%s", p->prefix, name);
	return tm_ethtool_value(full, out);
}

static void port_frames(struct tm_body *b)
{
	static const char *const directions[][2] = {{"rx", "rx_good_frames"}, {"tx", "tx_good_frames"}};
	tm_family(b, "board_eth_port_frames_total", "counter");
	for (unsigned p = 0; p < PORTS; ++p) {
		for (unsigned d = 0; d < 2; ++d) {
			uint64_t v;
			if (port_counter(&ports[p], directions[d][1], &v)) {
				tm_u64(b, v, "port=\"%s\",direction=\"%s\"", ports[p].label, directions[d][0]);
			}
		}
	}
}

// A port's transmit queues, one for each switch priority; suffix picks the
// frames sent ("") or dropped ("_drop").
static void port_priorities(struct tm_body *b, const char *family, const char *suffix)
{
	tm_family(b, family, "counter");
	for (unsigned p = 0; p < PORTS; ++p) {
		for (unsigned q = 0; q < PRIORITIES; ++q) {
			char name[32];
			uint64_t v;
			snprintf(name, sizeof name, "tx_pri%u%s", q, suffix);
			if (port_counter(&ports[p], name, &v)) {
				tm_u64(b, v, "port=\"%s\",priority=\"%u\"", ports[p].label, q);
			}
		}
	}
}

// Frames lost by damage or for want of room. What the switch leaves out on
// purpose (ale_drop, rx_port_mask_drop: another host's traffic) is no loss.
static const char *const loss_reasons[] = {
	"rx_crc_errors",     "rx_align_code_errors", "rx_oversized_frames", "rx_undersized_frames",
	"rx_jabber_frames",  "rx_fragments",         "rx_bottom_fifo_drop", "rx_top_fifo_drop",
	"ale_overrun_drop",  "tx_mem_protect_err",   "tx_carrier_sense_errors",
	"iet_rx_smd_err",    "iet_rx_assembly_err",   // a damaged start of a frame, a preempted frame not put together
};

static void port_losses(struct tm_body *b)
{
	tm_family(b, "board_eth_port_losses_total", "counter");
	for (unsigned p = 0; p < PORTS; ++p) {
		for (unsigned k = 0; k < sizeof loss_reasons / sizeof loss_reasons[0]; ++k) {
			uint64_t v;
			if (port_counter(&ports[p], loss_reasons[k], &v)) {
				tm_u64(b, v, "port=\"%s\",reason=\"%s\"", ports[p].label, loss_reasons[k]);
			}
		}
	}
}

static void ethernet_switch(struct tm_body *b)
{
	if (!tm_ethtool_read("eth0")) {
		return;
	}
	port_frames(b);
	port_priorities(b, "board_eth_port_priority_frames_total", "");
	port_priorities(b, "board_eth_port_priority_drops_total", "_drop");
	port_losses(b);
}

// The gadget's network function holds usb0's cap in bulk_mbps
// (tdm8-uac2.sh: gadget "g", function "<kind>.usb0"). The kinds the board
// may use, in the order they are tried.
static const char *const gadget_functions[] = {"ncm", "rndis", "ecm", "eem"};

static void usb_cap(struct tm_body *b)
{
	for (unsigned k = 0; k < sizeof gadget_functions / sizeof gadget_functions[0]; ++k) {
		uint64_t mbps;
		if (tm_read_u64f(&mbps, "/sys/kernel/config/usb_gadget/g/functions/%s.usb0/bulk_mbps",
				 gadget_functions[k])) {
			tm_family(b, "board_usb_net_cap_bits_per_second", "gauge");
			tm_u64(b, mbps * 1000000u, NULL);
			return;
		}
	}
}

void tm_collect_net(struct tm_body *b, struct tm_snap *s)
{
	bool any = false;
	for (unsigned k = 0; k < sizeof families / sizeof families[0]; ++k) {
		any |= statistics(b, &families[k]);
	}
	s->up[TM_SRC_NET] = any;
	carrier(b);
	link_speed(b);
	usb_cap(b);
	ethernet_switch(b);
}
