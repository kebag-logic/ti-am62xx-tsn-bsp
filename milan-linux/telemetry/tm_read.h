// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_read.h - how the exporter reads the board's files and shared memory.
//
// A /proc or /sys file is read with one open, one read and one close, and
// nothing is kept open between scrapes: no descriptor of ours pins a Milan
// daemon's /proc entry, and a restarted daemon is simply seen afresh.
//
// Paths are the board's (/proc/stat). On the board the root is "/"; a host
// test sets a fixture tree as the root (milan-telemetryd -r) and a prefix for
// the shared-memory names (-s), and the same code reads the fixtures.

#ifndef MILAN_TM_READ_H
#define MILAN_TM_READ_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

// The tree every path is read under: "" (the board's own) or a fixture's.
void tm_read_set_root(const char *root);
// The prefix of the shared-memory names: "/" on the board.
void tm_read_set_shm_prefix(const char *prefix);

// The path as it is opened: the root, then the formatted board path. False
// when it does not fit.
bool tm_pathf(char *out, size_t cap, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
// The shm_open name of a block ("milan-media" -> "/milan-media").
bool tm_shm_name(char *out, size_t cap, const char *base);

// Files that tm_readf() refused for being longer than their buffer
// (milan_exporter_read_overflows_total).
extern uint64_t tm_read_overflows;

// The whole file, NUL-terminated, at most cap - 1 bytes: its length, or -1.
// A file longer than the buffer is an error, never a cut read.
ssize_t tm_readf(char *buf, size_t cap, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
// A file that holds one decimal number (sysfs style).
bool tm_read_u64f(uint64_t *out, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
bool tm_read_i64f(int64_t *out, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
// A one-line file, its trailing newline removed (comm, type).
bool tm_read_linef(char *buf, size_t cap, const char *fmt, ...) __attribute__((format(printf, 3, 4)));

// Clock ticks (/proc/stat, /proc/<pid>/stat) as exact nanoseconds.
int64_t tm_ticks_ns(uint64_t ticks);

// Call fn for each entry of a directory whose name is a decimal number (a PID
// or a TID), in the kernel's order. getdents64 into a static buffer, since
// opendir() allocates. Not reentrant: fn must not list a directory itself.
// False when the directory cannot be opened.
bool tm_each_number(const char *dir, void (*fn)(uint32_t number, void *arg), void *arg);

#endif // MILAN_TM_READ_H
