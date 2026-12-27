# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# board-clockd: the computer at the USB cable sets the board's date (README.md).
#
#   make IMAGE_DATE_S=... [O=dir]     the service; CC=<target cc> for the board
#   make [O=dir] check                host tests: the rules, then the service on a clock of its own
#   make install DESTDIR=...          /usr/sbin/board-clockd and its init script
#
# Two sources are the telemetry exporter's, as they are: the check of a request and its token, and the sockets that
# listen on usb0 alone.

O ?= build
CC ?= cc
HOSTCC ?= cc
CFLAGS ?= -O2
PREFIX ?= /usr
DESTDIR ?=

OWN_CFLAGS = -std=gnu11 -Wall -Wextra -Werror -I. -I../telemetry
# -U_FORTIFY_SOURCE: some compilers set it by themselves, and call __syslog_chk past the tests' --wrap=syslog
TEST_CFLAGS = $(OWN_CFLAGS) -U_FORTIFY_SOURCE -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
RULES := clock_request.c clock_rule.c ../telemetry/tm_request.c
SRCS := board_clockd.c $(RULES) ../telemetry/tm_listen.c
HDRS := $(wildcard *.h) ../telemetry/tm_listen.h ../telemetry/tm_request.h ../telemetry/tm_time.h
TEST_IMAGE_DATE_S := 1766000000

all: $(O)/board-clockd

$(O):
	mkdir -p $@

$(O)/board-clockd: $(SRCS) clock_drop.c $(HDRS) | $(O)
	@case '$(IMAGE_DATE_S)' in ''|*[!0-9]*) echo "IMAGE_DATE_S: set the image's date, UTC in seconds" >&2; exit 1 ;; esac
	$(CC) $(OWN_CFLAGS) $(CFLAGS) $(LDFLAGS) -DIMAGE_DATE_S=$(IMAGE_DATE_S) -o $@ $(SRCS) clock_drop.c

# the service with a wall clock of its own and no change of user: it cannot touch this computer's date
$(O)/board-clockd-test: $(SRCS) tests/fake_board.c $(HDRS) | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -DIMAGE_DATE_S=$(TEST_IMAGE_DATE_S) -Wl,--wrap=clock_gettime,--wrap=clock_settime,--wrap=syslog \
		-o $@ $(SRCS) tests/fake_board.c

$(O)/test-rules: tests/test_rules.c $(RULES) $(HDRS) | $(O)
	$(HOSTCC) $(TEST_CFLAGS) -o $@ tests/test_rules.c $(RULES)

check: $(O)/test-rules $(O)/board-clockd-test
	$(O)/test-rules
	sh tests/test_init.sh
	@# the service listens on a device of its own: it takes two network namespaces
	@if unshare -rn true 2>/dev/null && command -v ip nsenter >/dev/null; then \
		unshare -rn python3 tests/test_service.py $(O) $(TEST_IMAGE_DATE_S); \
	elif [ "$$CI" = true ]; then echo "test_service: no user and network namespaces: not run in CI" >&2; exit 1; \
	else echo "test_service: SKIPPED: no user and network namespaces here"; fi

install: $(O)/board-clockd
	install -D -m 0755 $(O)/board-clockd $(DESTDIR)$(PREFIX)/sbin/board-clockd
	install -D -m 0755 init/S98board-clock $(DESTDIR)/etc/init.d/S98board-clock

clean:
	rm -rf $(O)

.PHONY: all check install clean
