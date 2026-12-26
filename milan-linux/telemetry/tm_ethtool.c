// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_ethtool.c - see tm_ethtool.h.

#define _GNU_SOURCE
#include "tm_ethtool.h"

#include <linux/ethtool.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

// Each request is a header the kernel completes, then its data.
static union {
	struct ethtool_sset_info head;
	uint32_t room[sizeof(struct ethtool_sset_info) / sizeof(uint32_t) + 1u];
} set_size;
static union {
	struct ethtool_gstrings head;
	uint8_t room[sizeof(struct ethtool_gstrings) + TM_ETHTOOL_MAX * ETH_GSTRING_LEN];
} names;
static union {
	struct ethtool_stats head;
	uint64_t room[sizeof(struct ethtool_stats) / sizeof(uint64_t) + TM_ETHTOOL_MAX];
} values;

static char names_dev[IFNAMSIZ];        // whose names are held
static uint32_t held;                   // the counters of the last reading, 0 when it failed

static bool request(int fd, const char *dev, void *data)
{
	struct ifreq ifr;
	memset(&ifr, 0, sizeof ifr);
	snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", dev);
	ifr.ifr_data = data;
	return ioctl(fd, SIOCETHTOOL, &ifr) == 0;
}

// How many counters the driver has. Asked before each reading: the kernel
// gives none to a request for another number of them.
static uint32_t count(int fd, const char *dev)
{
	memset(&set_size, 0, sizeof set_size);
	set_size.head.cmd = ETHTOOL_GSSET_INFO;
	set_size.head.sset_mask = 1ULL << ETH_SS_STATS;
	if (!request(fd, dev, &set_size) || set_size.head.sset_mask == 0u) {
		return 0;
	}
	return set_size.head.data[0] <= TM_ETHTOOL_MAX ? set_size.head.data[0] : 0u;
}

static bool read_names(int fd, const char *dev, uint32_t n)
{
	if (names.head.len == n && strcmp(names_dev, dev) == 0) {
		return true;
	}
	names.head.cmd = ETHTOOL_GSTRINGS;
	names.head.string_set = ETH_SS_STATS;
	names.head.len = n;
	if (!request(fd, dev, &names) || names.head.len != n) {
		names.head.len = 0;
		return false;
	}
	snprintf(names_dev, sizeof names_dev, "%s", dev);
	return true;
}

static bool read_values(int fd, const char *dev, uint32_t n)
{
	values.head.cmd = ETHTOOL_GSTATS;
	values.head.n_stats = n;
	return request(fd, dev, &values) && values.head.n_stats == n;
}

bool tm_ethtool_read(const char *dev)
{
	held = 0;
	int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return false;
	}
	uint32_t n = count(fd, dev);
	if (n != 0u && read_names(fd, dev, n) && read_values(fd, dev, n)) {
		held = n;
	}
	close(fd);
	return held != 0u;
}

bool tm_ethtool_value(const char *name, uint64_t *out)
{
	for (uint32_t k = 0; k < held; ++k) {
		if (strncmp((const char *)names.head.data + k * ETH_GSTRING_LEN, name, ETH_GSTRING_LEN) == 0) {
			*out = values.head.data[k];
			return true;
		}
	}
	return false;
}
