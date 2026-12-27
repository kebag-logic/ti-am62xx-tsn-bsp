// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// identify_evdev.c - an LD_PRELOAD shim for run-netns-identify.sh: it answers
// the evdev ioctls for the FIFO the test writes key events into, as the
// pb2-identify device; read() and poll() are the kernel's own. It also writes
// the daemon's syslog() lines to stderr, so that the test can read them.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <linux/input.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/ioctl.h>
int ioctl(int fd, unsigned long op, ...)
{
    va_list ap; va_start(ap, op); void *arg = va_arg(ap, void *); va_end(ap);
    char path[64], target[4096];
    snprintf(path, sizeof path, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(path, target, sizeof target - 1);
    if (n >= 0) target[n] = 0;
    const char *fifo = getenv("IDENTIFY_TEST_FIFO");
    if (n >= 0 && fifo && strcmp(fifo, target) == 0) {
        if (_IOC_TYPE(op) == 'E' && _IOC_NR(op) == 0x06) {
            snprintf(arg, _IOC_SIZE(op), "pb2-identify"); return 13;
        }
        if (op == EVIOCSCLOCKID) return 0;
        if (_IOC_TYPE(op) == 'E' && _IOC_NR(op) == 0x18) {
            memset(arg, 0, _IOC_SIZE(op)); return 0;
        }
    }
    int (*real_ioctl)(int, unsigned long, ...) = dlsym(RTLD_NEXT, "ioctl");
    return real_ioctl(fd, op, arg);
}

// Not <syslog.h>: with _FORTIFY_SOURCE it defines syslog() itself, as a call
// of __syslog_chk().
static void to_stderr(const char *fmt, va_list ap)
{
    flockfile(stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    funlockfile(stderr);
}
void syslog(int priority, const char *fmt, ...)
{
    (void)priority;
    va_list ap; va_start(ap, fmt); to_stderr(fmt, ap); va_end(ap);
}
void __syslog_chk(int priority, int flag, const char *fmt, ...)
{
    (void)priority; (void)flag;
    va_list ap; va_start(ap, fmt); to_stderr(fmt, ap); va_end(ap);
}
