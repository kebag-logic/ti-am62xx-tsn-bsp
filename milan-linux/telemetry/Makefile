# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# milan-telemetryd, the board's telemetry exporter (README.md).
#
#   make [O=dir]                      the daemon; CC=<target cc> for the board
#   make [O=dir] check                host tests: units, then the daemon on fixtures
#   make install DESTDIR=...          /usr/sbin/milan-telemetryd, its supervisor, its
#                                     init script and its nft table (init/)
#
# It needs no milan-fpga tree: it is built from this directory, two readers of
# ../src (shmblk.c, gptp_shm.c) and the media mode's names (media_mode.c).
# datapath.h sizes its maps by the board's shape header; any board's will do, as
# only the part of the block before the maps is read (tm_snap.c), so one binary
# serves both boards.

O ?= build
CC ?= cc
HOSTCC ?= cc
CFLAGS ?= -O2
PREFIX ?= /usr
DESTDIR ?=
TM_VERSION ?= $(shell cat ../../VERSION 2>/dev/null || echo unknown)

WARN := -Wall -Wextra -Werror
OWN_CFLAGS = -std=gnu11 $(WARN) -I. -I../src -include ../config/srp_entity_gen.h -DTM_VERSION='"$(TM_VERSION)"'
TEST_CFLAGS = -std=gnu11 -O1 -g $(WARN) -fsanitize=address,undefined -fno-sanitize-recover=undefined \
	-fno-omit-frame-pointer -I. -I../src -include ../config/srp_entity_gen.h -DTM_VERSION='"test"'

SRCS := milan_telemetryd.c tm_body.c tm_boot.c tm_budget.c tm_daemons.c tm_ethtool.c tm_gptp.c tm_limit.c tm_listen.c \
	tm_log.c tm_media.c tm_net.c tm_pace.c tm_page.c tm_read.c tm_request.c tm_self.c tm_server.c tm_snap.c \
	tm_streams.c tm_sys.c tm_timing.c tm_token.c ../src/shmblk.c ../src/gptp_shm.c ../src/media_mode.c
HDRS := $(wildcard *.h) ../src/shmblk.h ../src/gptp_shm.h ../src/media.h $(wildcard ../src/media_tm*.h) ../src/media_mode.h ../src/uncertain.h ../src/datapath.h ../src/proc_runs.h
UNIT_SRCS := tests/test_units.c tm_body.c tm_budget.c tm_limit.c tm_media.c tm_pace.c tm_request.c tm_token.c \
	../src/media_mode.c

all: $(O)/milan-telemetryd

$(O):
	mkdir -p $@

$(O)/milan-telemetryd: $(SRCS) $(HDRS) | $(O)
	$(CC) $(OWN_CFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SRCS) -lrt

# the host test's daemon: the same sources under the address and UB sanitizers,
# plus the test-only options (-i -r -s -F -G -M -D): a fixture tree and its clocks
$(O)/milan-telemetryd-test: $(SRCS) $(HDRS) | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -DTM_HOST_TEST -o $@ $(SRCS) -lrt

# the same, with a kernel that takes less than it is given (tests/short_send.c)
$(O)/milan-telemetryd-short: $(SRCS) $(HDRS) tests/short_send.c | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -DTM_HOST_TEST -Wl,--wrap=send,--wrap=sendmsg,--wrap=ioctl,--wrap=getsockopt,--wrap=recv,--wrap=__recv_chk -o $@ $(SRCS) tests/short_send.c -lrt

$(O)/test-units: $(UNIT_SRCS) $(HDRS) | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -o $@ $(UNIT_SRCS)

$(O)/fixture-blocks: tests/fixture_blocks.c ../src/shmblk.c $(HDRS) | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -o $@ tests/fixture_blocks.c ../src/shmblk.c -lrt

# The datapath block's part before its maps, read by one binary on both
# boards, under each board's shape header: the two must agree.
$(O)/dp-prefix-pb2: tests/dp_prefix.c ../src/datapath.h ../config/srp_entity_gen.h | $(O)
	$(HOSTCC) -std=gnu11 $(WARN) -I../src -include ../config/srp_entity_gen.h -o $@ $<
$(O)/dp-prefix-sk: tests/dp_prefix.c ../src/datapath.h ../config/sk-am62b/srp_entity_gen.h | $(O)
	$(HOSTCC) -std=gnu11 $(WARN) -I../src -include ../config/sk-am62b/srp_entity_gen.h -o $@ $<

check: $(O)/test-units $(O)/milan-telemetryd-test $(O)/milan-telemetryd-short $(O)/fixture-blocks \
		$(O)/dp-prefix-pb2 $(O)/dp-prefix-sk
	$(O)/test-units
	[ "$$($(O)/dp-prefix-pb2)" = "$$($(O)/dp-prefix-sk)" ] || \
		{ echo "the datapath block differs between the boards before its maps"; exit 1; }
	python3 tests/test_promtext.py
	python3 tests/test_exporter.py $(O)
	@# the board's listening path takes two network namespaces: where none can be made, it says so
	@if unshare -rn true 2>/dev/null && command -v ip nsenter >/dev/null; then \
		unshare -rn python3 tests/test_listen_netns.py $(O); \
	else echo "test_listen_netns: SKIPPED: no user and network namespaces here"; fi

install: $(O)/milan-telemetryd
	install -D -m 0755 $(O)/milan-telemetryd $(DESTDIR)$(PREFIX)/sbin/milan-telemetryd
	install -D -m 0755 init/telemetry-supervise $(DESTDIR)$(PREFIX)/sbin/telemetry-supervise
	install -D -m 0755 init/S98telemetry $(DESTDIR)/etc/init.d/S98telemetry
	install -D -m 0644 init/telemetry.nft $(DESTDIR)/etc/avb/telemetry.nft

clean:
	rm -rf $(O)

.PHONY: all check install clean
