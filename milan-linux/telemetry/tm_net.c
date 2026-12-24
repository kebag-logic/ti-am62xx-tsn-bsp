// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_net.c - the interfaces as the kernel counts them (catalogue 2.7): bytes,
// packets, drops and errors of eth0 and usb0, their carrier changes, and the
// cap the USB gadget puts on usb0. The per-priority Ethernet counters and the
// qdisc statistics are read by the network collectors (ethtool, rtnetlink).

#include "tm_collect.h"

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
	usb_cap(b);
}
