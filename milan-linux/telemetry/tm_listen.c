// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_listen.c - see tm_listen.h.

#define _GNU_SOURCE
#include "tm_listen.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#define TM_BACKLOG 8                    // the kernel's queue in front of our table of 8

// /proc/net/if_inet6 flags (linux/if_addr.h): an address still in duplicate
// address detection, or one that failed it, cannot be bound yet
#define IFA_F_DADFAILED_ 0x08
#define IFA_F_TENTATIVE_ 0x40
#define SCOPE_LINK 0x20

void tm_listen_init(struct tm_listen *l)
{
	memset(l, 0, sizeof *l);
	for (unsigned k = 0; k < TM_LISTEN_MAX; ++k) {
		l->fd[k] = -1;
	}
}

void tm_listen_close(struct tm_listen *l)
{
	for (unsigned k = 0; k < l->n; ++k) {
		if (l->fd[k] >= 0) {
			close(l->fd[k]);
		}
	}
	tm_listen_init(l);
}

// ---- which addresses the device holds -------------------------------------------------

// The kernel's own list of IPv6 addresses. Read from the real /proc, never a
// test's fixture tree: these are the sockets of this host.
static char if_inet6[8192];

static bool read_if_inet6(void)
{
	int fd = open("/proc/net/if_inet6", O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	size_t len = 0;
	ssize_t n;
	while (len < sizeof if_inet6 - 1 && (n = read(fd, if_inet6 + len, sizeof if_inet6 - 1 - len)) > 0) {
		len += (size_t)n;
	}
	close(fd);
	if_inet6[len] = '\0';
	return true;
}

static bool hex_address(const char *hex, struct in6_addr *out)
{
	for (int i = 0; i < 16; ++i) {
		unsigned byte;
		if (sscanf(hex + 2 * i, "%2x", &byte) != 1) {
			return false;
		}
		out->s6_addr[i] = (uint8_t)byte;
	}
	return true;
}

// The device's usable IPv6 addresses: with want != NULL, whether it holds that
// one; else its link-local one, into found.
static bool find_v6(const char *device, const struct in6_addr *want, struct in6_addr *found)
{
	if (!read_if_inet6()) {
		return false;
	}
	char *save = NULL;
	for (char *line = strtok_r(if_inet6, "\n", &save); line != NULL; line = strtok_r(NULL, "\n", &save)) {
		char hex[33], name[IF_NAMESIZE + 1];
		unsigned index, plen, scope, flags;
		struct in6_addr a;
		if (sscanf(line, "%32s %x %x %x %x %16s", hex, &index, &plen, &scope, &flags, name) != 6 ||
		    strcmp(name, device) != 0 || !hex_address(hex, &a) ||
		    (flags & (IFA_F_TENTATIVE_ | IFA_F_DADFAILED_)) != 0) {
			continue;
		}
		if (want != NULL ? memcmp(&a, want, sizeof a) == 0 : scope == SCOPE_LINK) {
			if (found != NULL) {
				*found = a;
			}
			return true;
		}
	}
	return false;
}

// Whether the device's IPv4 address is this one (SIOCGIFADDR: the device's
// primary address, which is where TDM8_USB0_IP puts it).
static bool holds_v4(const char *device, struct in_addr want)
{
	int s = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (s < 0) {
		return false;
	}
	struct ifreq ifr;
	memset(&ifr, 0, sizeof ifr);
	snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", device);
	bool ok = ioctl(s, SIOCGIFADDR, &ifr) == 0 &&
		  ((const struct sockaddr_in *)(const void *)&ifr.ifr_addr)->sin_addr.s_addr == want.s_addr;
	close(s);
	return ok;
}

// The addresses to listen on now; none while the device is absent.
static unsigned wanted(const struct tm_listen_config *cfg, struct tm_listen_addr out[TM_LISTEN_MAX])
{
	unsigned n = 0;
	if (cfg->link_local && find_v6(cfg->device, NULL, &out[n].v6)) {
		out[n++].family = AF_INET6;
	}
	for (unsigned k = 0; k < cfg->n_extra && n < TM_LISTEN_MAX; ++k) {
		struct tm_listen_addr a = {0};
		if (inet_pton(AF_INET6, cfg->extra[k], &a.v6) == 1) {
			a.family = AF_INET6;
			if (!find_v6(cfg->device, &a.v6, NULL)) {
				continue;
			}
		} else if (inet_pton(AF_INET, cfg->extra[k], &a.v4) == 1) {
			a.family = AF_INET;
			if (!holds_v4(cfg->device, a.v4)) {
				continue;
			}
		} else {
			continue;
		}
		out[n++] = a;
	}
	return n;
}

// ---- the sockets ------------------------------------------------------------------------

static int open_listener(const struct tm_listen_addr *a, const struct tm_listen_config *cfg, int ifindex)
{
	int fd = socket(a->family, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return -1;
	}
	int one = 1;
	struct sockaddr_storage ss;
	socklen_t len;
	memset(&ss, 0, sizeof ss);
	if (a->family == AF_INET6) {
		struct sockaddr_in6 *s6 = (struct sockaddr_in6 *)&ss;
		s6->sin6_family = AF_INET6;
		s6->sin6_port = htons(cfg->port);
		s6->sin6_addr = a->v6;
		// a link-local address means nothing without its device
		s6->sin6_scope_id = IN6_IS_ADDR_LINKLOCAL(&a->v6) ? (uint32_t)ifindex : 0u;
		len = sizeof *s6;
		(void)setsockopt(fd, IPPROTO_IPV6, IPV6_V6ONLY, &one, sizeof one);
	} else {
		struct sockaddr_in *s4 = (struct sockaddr_in *)&ss;
		s4->sin_family = AF_INET;
		s4->sin_port = htons(cfg->port);
		s4->sin_addr = a->v4;
		len = sizeof *s4;
	}
	// SO_BINDTODEVICE: a frame that reaches this address through another
	// interface (weak-host delivery) is never answered
	if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) != 0 ||
	    setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, cfg->device, (socklen_t)strlen(cfg->device)) != 0 ||
	    bind(fd, (struct sockaddr *)&ss, len) != 0 || listen(fd, TM_BACKLOG) != 0) {
		int e = errno;
		close(fd);
		errno = e;
		return -1;
	}
	return fd;
}

static bool same_addresses(const struct tm_listen *l, const struct tm_listen_addr *want, unsigned n)
{
	if (l->n != n) {
		return false;
	}
	for (unsigned k = 0; k < n; ++k) {
		if (l->addr[k].family != want[k].family ||
		    (want[k].family == AF_INET6 ? memcmp(&l->addr[k].v6, &want[k].v6, sizeof want[k].v6)
						: memcmp(&l->addr[k].v4, &want[k].v4, sizeof want[k].v4)) != 0) {
			return false;
		}
	}
	return true;
}

// Open every listener not open yet; true if one was opened. A bind that
// failed (an address still settling) is tried again at the next refresh.
static bool open_missing(struct tm_listen *l, const struct tm_listen_config *cfg, char *note, size_t cap)
{
	bool opened = false;
	unsigned up = 0;
	int err = 0;
	for (unsigned k = 0; k < l->n; ++k) {
		if (l->fd[k] < 0) {
			l->fd[k] = open_listener(&l->addr[k], cfg, l->ifindex);
			opened |= l->fd[k] >= 0;
			err = l->fd[k] < 0 ? errno : err;
		}
		up += l->fd[k] >= 0;
	}
	if (opened || err != 0) {
		snprintf(note, cap, "listening on %s port %u: %u of %u addresses%s%s", cfg->device, cfg->port, up, l->n,
			 err != 0 ? ", bind: " : "", err != 0 ? strerror(err) : "");
	}
	return opened;
}

bool tm_listen_refresh(struct tm_listen *l, const struct tm_listen_config *cfg, char *note, size_t note_cap)
{
	struct tm_listen_addr want[TM_LISTEN_MAX];
	int ifindex = (int)if_nametoindex(cfg->device);
	unsigned n = ifindex > 0 ? wanted(cfg, want) : 0u;
	note[0] = '\0';
	if (ifindex == l->ifindex && same_addresses(l, want, n)) {
		return open_missing(l, cfg, note, note_cap);
	}
	// the device came, went, is a new one or has other addresses: start over
	bool had = l->n > 0;
	tm_listen_close(l);
	l->ifindex = ifindex;
	l->n = n;
	memcpy(l->addr, want, n * sizeof want[0]);
	if (n == 0) {
		snprintf(note, note_cap, "%s %s: not listening", cfg->device,
			 ifindex == 0 ? "absent" : "has no address to listen on");
		return had;
	}
	open_missing(l, cfg, note, note_cap);
	return true;
}
