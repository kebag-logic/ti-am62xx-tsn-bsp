// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_listen.h - where the exporter listens: usb0 only, never eth0 (design 3.5).
//
// Each listening socket is bound to one address of the device, with the
// device's scope and SO_BINDTODEVICE: no wildcard address and no fallback to
// another interface. The default address is the device's IPv6 link-local one,
// which usb0 has with no configuration and which is the only board address
// that answers over USB. A provisioned IPv4 address of usb0 (TDM8_USB0_IP)
// may be added. An address the device does not hold is never bound.
//
// usb0 can vanish and come back as a new device. tm_listen_refresh() is
// called every 5 s and follows it: no listener while it is gone, new ones
// once it is back with its address.

#ifndef MILAN_TM_LISTEN_H
#define MILAN_TM_LISTEN_H

#include <net/if.h>
#include <netinet/in.h>
#include <stdbool.h>
#include <stdint.h>

#define TM_LISTEN_MAX 3u                // the link-local address and up to two given ones

struct tm_listen_config {
	const char *device;             // "usb0"
	uint16_t port;                  // AVB_TELEMETRY_PORT, 9101
	bool link_local;                // listen on the device's IPv6 link-local address
	const char *extra[TM_LISTEN_MAX - 1];   // given addresses the device must hold
	unsigned n_extra;
};

struct tm_listen_addr {
	int family;                     // AF_INET or AF_INET6
	union {
		struct in_addr v4;
		struct in6_addr v6;
	};
};

struct tm_listen {
	int ifindex;                    // 0: the device is absent
	unsigned n;
	struct tm_listen_addr addr[TM_LISTEN_MAX];
	int fd[TM_LISTEN_MAX];
};

void tm_listen_init(struct tm_listen *l);
// Make the listeners match the device as it is now. True when they changed;
// note says what happened, for the log.
bool tm_listen_refresh(struct tm_listen *l, const struct tm_listen_config *cfg, char *note, size_t note_cap);
void tm_listen_close(struct tm_listen *l);

#endif // MILAN_TM_LISTEN_H
