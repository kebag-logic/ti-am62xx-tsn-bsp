// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_sys.c - the board's system families (catalogue 2.1): CPU time per mode,
// memory, the cgroups' memory, temperatures, the CPU clock and its throttle,
// the interrupts that matter to the audio, SD writes and free space.
//
// All of it comes from /proc and /sys files read once per build. A file that
// is missing leaves its family out; only /proc/stat decides whether the
// "system" source is up, since every board has it.

#define _GNU_SOURCE
#include "tm_collect.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statfs.h>
#include <unistd.h>

#include "tm_read.h"

#define MAX_CPUS 8u                     // the AM62x has 4; room for a larger part
#define MAX_ZONES 16u
#define SD_DEVICE "mmcblk1"             // the SD card: root file system and /data

// For /proc/stat's "intr" line and /proc/interrupts: about 100 bytes a row.
// A file larger than this is not read and counts in
// milan_exporter_read_overflows_total (W10 measures both on the boards).
static char big[32768];

// ---- CPU time and boot time: /proc/stat ---------------------------------------

static const char *const cpu_modes[] = {"user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"};
#define CPU_MODES (sizeof cpu_modes / sizeof cpu_modes[0])

static void cpu_line(struct tm_body *b, const char *line)
{
	// "cpuN " only: sscanf's %u would skip the blank of the "cpu " total line
	// and read its first field as a CPU number
	unsigned cpu;
	int used;
	if (line[3] < '0' || line[3] > '9' || sscanf(line, "cpu%u%n", &cpu, &used) != 1 ||
	    (line[used] != ' ' && line[used] != '\t') || cpu >= MAX_CPUS) {
		return;                 // the "cpu" total line, or a CPU past our table
	}
	const char *p = line + used;
	for (unsigned m = 0; m < CPU_MODES; ++m) {
		char *end;
		uint64_t ticks = strtoull(p, &end, 10);
		if (end == p) {
			return;
		}
		p = end;
		tm_fixed(b, tm_ticks_ns(ticks), 9, "cpu=\"%u\",mode=\"%s\"", cpu, cpu_modes[m]);
	}
}

static bool collect_stat(struct tm_body *b)
{
	if (tm_readf(big, sizeof big, "/proc/stat") < 0) {
		return false;
	}
	tm_family(b, "board_cpu_seconds_total", "counter");
	uint64_t btime = 0;
	for (char *line = big, *next; line != NULL && *line != '\0'; line = next) {
		next = strchr(line, '\n');
		if (next != NULL) {
			*next++ = '\0';
		}
		if (strncmp(line, "cpu", 3) == 0) {
			cpu_line(b, line);
		} else if (strncmp(line, "btime ", 6) == 0) {
			btime = strtoull(line + 6, NULL, 10);
		}
	}
	// uptime is time() - btime: the page needs no clock of its own
	if (btime != 0u) {
		tm_family(b, "board_boot_time_seconds", "gauge");
		tm_u64(b, btime, NULL);
	}
	return true;
}

// ---- memory -----------------------------------------------------------------------

struct meminfo_row {
	const char *field;              // the /proc/meminfo name
	const char *kind;               // our label
};

static const struct meminfo_row meminfo_rows[] = {
	{"MemTotal", "total"}, {"MemAvailable", "available"}, {"MemFree", "free"}, {"Cached", "cached"},
	{"Slab", "slab"},      {"Shmem", "shmem"},
};

// The whole number after a field's name: digits and then the end of the field.
// A text cut in or before it has none.
static bool whole_number(const char *text, uint64_t *out)
{
	char *end;
	text += strspn(text, " ");
	if (*text < '0' || *text > '9') {
		return false;
	}
	errno = 0;
	unsigned long long v = strtoull(text, &end, 10);
	if (errno != 0 || (*end != ' ' && *end != '\n')) {
		return false;
	}
	*out = v;
	return true;
}

// A line "field<end> number" of a text of such lines.
static bool keyed_value(const char *text, const char *field, char end, uint64_t *out)
{
	size_t n = strlen(field);
	const char *line = text;
	while (*line != '\0') {
		// the name at the start of a line: "Cached" must not match "SwapCached"
		if (strncmp(line, field, n) == 0 && line[n] == end) {
			return whole_number(line + n + 1, out);
		}
		const char *eol = strchr(line, '\n');
		if (eol == NULL) {
			break;
		}
		line = eol + 1;
	}
	return false;
}

static void collect_memory(struct tm_body *b)
{
	if (tm_readf(big, sizeof big, "/proc/meminfo") < 0) {
		return;
	}
	tm_family(b, "board_memory_bytes", "gauge");
	uint64_t kb;
	for (unsigned k = 0; k < sizeof meminfo_rows / sizeof meminfo_rows[0]; ++k) {
		if (keyed_value(big, meminfo_rows[k].field, ':', &kb)) {
			tm_u64(b, kb * 1024u, "kind=\"%s\"", meminfo_rows[k].kind);
		}
	}
	// huge pages are counted in pages of Hugepagesize
	uint64_t pages, page_kb;
	if (keyed_value(big, "HugePages_Free", ':', &pages) && keyed_value(big, "Hugepagesize", ':', &page_kb)) {
		tm_u64(b, pages * page_kb * 1024u, "kind=\"huge_free\"");
	}
}

// The groups avb-cgroup.sh makes, and ours.
static const char *const cgroups[] = {"sessions", "system", "bulk", "telemetry"};
#define CGROUPS (sizeof cgroups / sizeof cgroups[0])

// How often a group was slowed at its memory.high, and how many OOM victims it
// had, whichever limit was met. A new group starts from 0: the telemetry group
// is made again for each run of the exporter, so what ended the last run shows
// in milan_exporter_restarts_total, not here. up[k] becomes false for a group
// whose file cannot be read.
static void collect_cgroup_events(struct tm_body *b, bool up[CGROUPS])
{
	static const char *const events[] = {"high", "oom_kill"};
	tm_family(b, "board_cgroup_memory_events_total", "counter");
	for (unsigned k = 0; k < CGROUPS; ++k) {
		char text[256];
		if (tm_readf(text, sizeof text, "/sys/fs/cgroup/%s/memory.events", cgroups[k]) < 0) {
			up[k] = false;
			continue;
		}
		for (unsigned e = 0; e < sizeof events / sizeof events[0]; ++e) {
			uint64_t n;
			if (keyed_value(text, events[e], ' ', &n)) {
				tm_u64(b, n, "group=\"%s\",event=\"%s\"", cgroups[k], events[e]);
			}
		}
	}
}

// Each group has its row in board_cgroup_memory_up, always: 0 when it is
// missing or closed to the exporter's user, which the other two families only
// show by a row that is not there.
static void collect_cgroups(struct tm_body *b)
{
	bool up[CGROUPS];
	tm_family(b, "board_cgroup_memory_bytes", "gauge");
	for (unsigned k = 0; k < CGROUPS; ++k) {
		uint64_t bytes;
		up[k] = tm_read_u64f(&bytes, "/sys/fs/cgroup/%s/memory.current", cgroups[k]);
		if (up[k]) {
			tm_u64(b, bytes, "group=\"%s\"", cgroups[k]);
		}
	}
	collect_cgroup_events(b, up);
	tm_family(b, "board_cgroup_memory_up", "gauge");
	for (unsigned k = 0; k < CGROUPS; ++k) {
		tm_u64(b, up[k], "group=\"%s\"", cgroups[k]);
	}
}

// ---- temperature, clock, throttle ------------------------------------------------

// Zones are labelled by number and by their driver's type: the type alone
// may repeat, the number may not.
static void collect_thermal(struct tm_body *b)
{
	char type[64], label[64];
	tm_family(b, "board_temperature_celsius", "gauge");
	for (unsigned z = 0; z < MAX_ZONES; ++z) {
		int64_t milli;
		if (!tm_read_i64f(&milli, "/sys/class/thermal/thermal_zone%u/temp", z)) {
			continue;
		}
		if (!tm_read_linef(type, sizeof type, "/sys/class/thermal/thermal_zone%u/type", z)) {
			type[0] = '\0';
		}
		tm_label_text(label, sizeof label, type);
		tm_fixed(b, milli, 3, "zone=\"%u\",type=\"%s\"", z, label);
	}
	tm_family(b, "board_cpu_throttle_state", "gauge");
	for (unsigned d = 0; d < MAX_ZONES; ++d) {
		uint64_t state;
		if (!tm_read_u64f(&state, "/sys/class/thermal/cooling_device%u/cur_state", d)) {
			continue;
		}
		if (!tm_read_linef(type, sizeof type, "/sys/class/thermal/cooling_device%u/type", d)) {
			type[0] = '\0';
		}
		tm_label_text(label, sizeof label, type);
		tm_u64(b, state, "device=\"%u\",type=\"%s\"", d, label);
	}
}

// The cores run at a fixed clock (S03cpufreq); a maximum under it, or a
// cooling state over 0, is the thermal trip throttling them.
static void collect_cpufreq(struct tm_body *b)
{
	static const char *const kinds[][2] = {{"cur", "scaling_cur_freq"}, {"max", "scaling_max_freq"}};
	tm_family(b, "board_cpu_frequency_hertz", "gauge");
	for (unsigned k = 0; k < 2; ++k) {
		uint64_t khz;
		if (tm_read_u64f(&khz, "/sys/devices/system/cpu/cpufreq/policy0/%s", kinds[k][1])) {
			tm_u64(b, khz * 1000u, "kind=\"%s\"", kinds[k][0]);
		}
	}
}

// ---- interrupts ----------------------------------------------------------------------

// The interrupt classes the board places (avb.env AVB_IRQ_MATCH,
// AVB_USB_IRQ_MATCH, AVB_MMC_IRQ_MATCH), matched on the action name the same
// way: the CPSW's common IRQ, the USB controller's, the SD card's.
enum { IRQ_CPSW, IRQ_USB, IRQ_MMC, IRQ_CLASSES };
static const char *const irq_class_names[IRQ_CLASSES] = {"cpsw", "usb", "mmc"};

static bool ends_with(const char *s, const char *tail)
{
	size_t n = strlen(s), m = strlen(tail);
	return n >= m && strcmp(s + n - m, tail) == 0;
}

static int irq_class(const char *action)
{
	if (ends_with(action, "8000000.ethernet")) {
		return IRQ_CPSW;
	}
	if (strstr(action, "dwc3") != NULL || strstr(action, "xhci-hcd") != NULL) {
		return IRQ_USB;
	}
	if (strncmp(action, "mmc", 3) == 0 && action[3] != '\0' &&
	    strspn(action + 3, "0123456789") == strlen(action + 3)) {
		return IRQ_MMC;
	}
	return -1;
}

// One numbered row: "NN:  c0 c1 ... chip hwirq trigger action". The action
// is the last word. Rows that are not numbered (IPI0, Err) are skipped.
static void irq_row(char *row, unsigned ncpu, uint64_t sums[IRQ_CLASSES][MAX_CPUS], bool seen[IRQ_CLASSES])
{
	char *p = row + strspn(row, " ");
	size_t digits = strspn(p, "0123456789");
	if (digits == 0 || p[digits] != ':') {
		return;
	}
	p += digits + 1;
	uint64_t counts[MAX_CPUS];
	for (unsigned c = 0; c < ncpu; ++c) {
		char *end;
		counts[c] = strtoull(p, &end, 10);
		if (end == p) {
			return;
		}
		p = end;
	}
	char *action = strrchr(p, ' ');
	int cls = irq_class(action != NULL ? action + 1 : p);
	if (cls < 0) {
		return;
	}
	seen[cls] = true;
	for (unsigned c = 0; c < ncpu; ++c) {
		sums[cls][c] += counts[c];
	}
}

static void collect_irqs(struct tm_body *b)
{
	if (tm_readf(big, sizeof big, "/proc/interrupts") < 0) {
		return;
	}
	uint64_t sums[IRQ_CLASSES][MAX_CPUS] = {{0}};
	bool seen[IRQ_CLASSES] = {false};
	unsigned ncpu = 0;
	char *next;
	for (char *line = big; line != NULL && *line != '\0'; line = next) {
		next = strchr(line, '\n');
		if (next != NULL) {
			*next++ = '\0';
		}
		if (line == big) {
			// the header: one "CPUn" per column
			for (char *p = strstr(line, "CPU"); p != NULL && ncpu < MAX_CPUS; p = strstr(p + 3, "CPU")) {
				++ncpu;
			}
			continue;
		}
		irq_row(line, ncpu, sums, seen);
	}
	// classes with no row on this board leave no empty cells
	tm_family(b, "board_irq_total", "counter");
	for (unsigned k = 0; k < IRQ_CLASSES; ++k) {
		for (unsigned c = 0; seen[k] && c < ncpu; ++c) {
			tm_u64(b, sums[k][c], "class=\"%s\",cpu=\"%u\"", irq_class_names[k], c);
		}
	}
}

// ---- SD card and file systems -----------------------------------------------------

// An SD card has no wear register: the figure is bytes written, field 7 of
// the block device's stat (sectors of 512 bytes, whatever the card's own).
static void collect_disk(struct tm_body *b)
{
	char text[256];
	if (tm_readf(text, sizeof text, "/sys/block/%s/stat", SD_DEVICE) < 0) {
		return;
	}
	uint64_t f[7];
	if (sscanf(text, "%" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64 " %" SCNu64,
		   &f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6]) != 7) {
		return;
	}
	tm_family(b, "board_disk_written_bytes_total", "counter");
	tm_u64(b, f[6] * 512u, "device=\"%s\"", SD_DEVICE);
}

static const char *const mounts[] = {"/", "/data"};

static void collect_filesystems(struct tm_body *b)
{
	struct statfs fs[2];
	bool ok[2];
	for (unsigned k = 0; k < 2; ++k) {
		char path[300];
		ok[k] = tm_pathf(path, sizeof path, "%s", mounts[k]) && statfs(path, &fs[k]) == 0;
	}
	tm_family(b, "board_filesystem_avail_bytes", "gauge");
	for (unsigned k = 0; k < 2; ++k) {
		if (ok[k]) {
			tm_u64(b, (uint64_t)fs[k].f_bavail * (uint64_t)fs[k].f_bsize, "mount=\"%s\"", mounts[k]);
		}
	}
	tm_family(b, "board_filesystem_size_bytes", "gauge");
	for (unsigned k = 0; k < 2; ++k) {
		if (ok[k]) {
			tm_u64(b, (uint64_t)fs[k].f_blocks * (uint64_t)fs[k].f_frsize, "mount=\"%s\"", mounts[k]);
		}
	}
}

void tm_collect_system(struct tm_body *b, struct tm_snap *s)
{
	s->up[TM_SRC_SYSTEM] = collect_stat(b);
	collect_memory(b);
	collect_cgroups(b);
	collect_thermal(b);
	collect_cpufreq(b);
	collect_irqs(b);
	collect_disk(b);
	collect_filesystems(b);
}
