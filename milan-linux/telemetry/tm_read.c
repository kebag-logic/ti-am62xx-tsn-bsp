// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_read.c - see tm_read.h.

#define _GNU_SOURCE
#include "tm_read.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

static char root[256];
static char shm_prefix[64] = "/";

void tm_read_set_root(const char *r)
{
	snprintf(root, sizeof root, "%s", r);
}

void tm_read_set_shm_prefix(const char *prefix)
{
	snprintf(shm_prefix, sizeof shm_prefix, "%s", prefix);
}

static bool path_v(char *out, size_t cap, const char *fmt, va_list ap)
{
	int n = snprintf(out, cap, "%s", root);
	if (n < 0 || (size_t)n >= cap) {
		return false;
	}
	int m = vsnprintf(out + n, cap - (size_t)n, fmt, ap);
	return m >= 0 && (size_t)m < cap - (size_t)n;
}

bool tm_pathf(char *out, size_t cap, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	bool ok = path_v(out, cap, fmt, ap);
	va_end(ap);
	return ok;
}

bool tm_shm_name(char *out, size_t cap, const char *base)
{
	int n = snprintf(out, cap, "%s%s", shm_prefix, base);
	return n >= 0 && (size_t)n < cap;
}

// Read to the end: a /proc file may come in several reads of one open file.
uint64_t tm_read_overflows;

static ssize_t read_all(const char *path, char *buf, size_t cap)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return -1;
	}
	size_t len = 0;
	ssize_t n;
	while ((n = read(fd, buf + len, cap - 1 - len)) > 0) {
		len += (size_t)n;
		if (len == cap - 1) {
			break;
		}
	}
	// a file that filled the buffer may hold more: fail rather than parse half
	char extra;
	bool more = n > 0 && read(fd, &extra, 1) > 0;
	close(fd);
	if (more) {
		++tm_read_overflows;
	}
	if (n < 0 || more) {
		return -1;
	}
	buf[len] = '\0';
	return (ssize_t)len;
}

static ssize_t read_v(char *buf, size_t cap, const char *fmt, va_list ap)
{
	char path[512];
	if (cap < 2 || !path_v(path, sizeof path, fmt, ap)) {
		return -1;
	}
	return read_all(path, buf, cap);
}

ssize_t tm_readf(char *buf, size_t cap, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	ssize_t n = read_v(buf, cap, fmt, ap);
	va_end(ap);
	return n;
}

bool tm_read_u64f(uint64_t *out, const char *fmt, ...)
{
	char text[32];
	va_list ap;
	va_start(ap, fmt);
	ssize_t n = read_v(text, sizeof text, fmt, ap);
	va_end(ap);
	if (n <= 0 || text[0] == '-') {
		return false;
	}
	char *end;
	errno = 0;
	unsigned long long v = strtoull(text, &end, 10);
	if (errno != 0 || end == text || (*end != '\n' && *end != '\0')) {
		return false;
	}
	*out = v;
	return true;
}

bool tm_read_i64f(int64_t *out, const char *fmt, ...)
{
	char text[32];
	va_list ap;
	va_start(ap, fmt);
	ssize_t n = read_v(text, sizeof text, fmt, ap);
	va_end(ap);
	if (n <= 0) {
		return false;
	}
	char *end;
	errno = 0;
	long long v = strtoll(text, &end, 10);
	if (errno != 0 || end == text || (*end != '\n' && *end != '\0')) {
		return false;
	}
	*out = v;
	return true;
}

int64_t tm_ticks_ns(uint64_t ticks)
{
	static long hz;
	if (hz <= 0) {
		hz = sysconf(_SC_CLK_TCK);      // 100 on every Linux arm64 and x86 build
	}
	return (int64_t)(ticks * (uint64_t)(1000000000L / (hz > 0 ? hz : 100)));
}

struct linux_dirent64 {
	uint64_t d_ino;
	int64_t d_off;
	unsigned short d_reclen;
	unsigned char d_type;
	char d_name[];
};

// A decimal name as a number; false for ".", "..", "self" and the like.
static bool number_name(const char *name, uint32_t *out)
{
	if (name[0] < '0' || name[0] > '9' || strspn(name, "0123456789") != strlen(name)) {
		return false;
	}
	unsigned long v = strtoul(name, NULL, 10);
	if (v == 0u || v > UINT32_MAX) {
		return false;
	}
	*out = (uint32_t)v;
	return true;
}

bool tm_each_number(const char *dir, void (*fn)(uint32_t number, void *arg), void *arg)
{
	static char buf[8192] __attribute__((aligned(8)));
	char path[512];
	if (!tm_pathf(path, sizeof path, "%s", dir)) {
		return false;
	}
	int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	long n;
	while ((n = syscall(SYS_getdents64, fd, buf, sizeof buf)) > 0) {
		for (long at = 0; at < n;) {
			const struct linux_dirent64 *d = (const struct linux_dirent64 *)(buf + at);
			uint32_t number;
			if (number_name(d->d_name, &number)) {
				fn(number, arg);
			}
			at += d->d_reclen;
		}
	}
	close(fd);
	return true;
}

bool tm_read_linef(char *buf, size_t cap, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	ssize_t n = read_v(buf, cap, fmt, ap);
	va_end(ap);
	if (n < 0) {
		return false;
	}
	buf[strcspn(buf, "\n")] = '\0';
	return true;
}
