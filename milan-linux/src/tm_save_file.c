// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_save_file.c - the saved files' numbers, names and places (tm_save.h).
// The power may go at any moment: a file has its name only when all of it is
// on the card.

#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include "tm_save.h"

bool save_name(char path[SAVE_PATH], const char *dir, const struct save_id *id, bool part)
{
	return snprintf(path, SAVE_PATH, "%s/fault-%06llu-%s.mtf%s", dir, (unsigned long long)id->number, id->boot,
			part ? ".part" : "") < (int)SAVE_PATH;
}

// Of a finished file; number 0 for any other name
static struct save_id id_of(const char *name)
{
	struct save_id id;
	unsigned long long number;
	int end = 0;
	const bool ours = sscanf(name, "fault-%19llu-%8[0-9a-f].mtf%n", &number, id.boot, &end) == 2 && end != 0 && name[end] == '\0';
	id.number = ours ? number : 0u;
	return id;
}

struct save_files save_files_in(const char *dir)
{
	struct save_files f = {.oldest = {.number = UINT64_MAX}};
	DIR *d = opendir(dir);
	for (const struct dirent *e; d != NULL && (e = readdir(d)) != NULL;) {
		const struct save_id id = id_of(e->d_name);
		if (id.number != 0u) {
			f.n++;
			f.oldest = id.number < f.oldest.number ? id : f.oldest;
			f.newest = id.number > f.newest ? id.number : f.newest;
		}
	}
	if (d != NULL) {
		closedir(d);
	}
	return f;
}

static bool sync_dir(const char *dir)
{
	const int fd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	const bool ok = fd >= 0 && fsync(fd) == 0;
	if (fd >= 0) {
		close(fd);
	}
	return ok;
}

static uint64_t larger(uint64_t a, uint64_t b)
{
	return a > b ? a : b;
}

// The count is in RAM: it only has to outlive files that are taken away while the board runs
uint64_t save_next_number(const char *ram, const char *card)
{
	char path[SAVE_PATH];
	unsigned long long given = 0;
	if (snprintf(path, sizeof path, "%s/last-number", ram) >= (int)sizeof path) {
		return 0;
	}
	FILE *f = fopen(path, "re");
	if (f != NULL) {
		(void)!fscanf(f, "%19llu", &given);
		fclose(f);
	}
	const uint64_t next = larger(given, larger(save_files_in(ram).newest, save_files_in(card).newest)) + 1u;
	f = fopen(path, "we");
	if (f != NULL) {
		fprintf(f, "%llu\n", (unsigned long long)next);
		fclose(f);
	}
	return next;
}

void save_tidy(const char *dir)
{
	DIR *d = opendir(dir);
	for (const struct dirent *e; d != NULL && (e = readdir(d)) != NULL;) {
		const char *dot = strrchr(e->d_name, '.');
		if (dot != NULL && strcmp(dot, ".part") == 0) {
			unlinkat(dirfd(d), e->d_name, 0);
		}
	}
	if (d != NULL) {
		closedir(d);
	}
}

// Whether `bytes` more would leave enough free, with `freed` given back before
static bool fits(const struct save_place *p, uint64_t bytes, uint64_t freed)
{
	struct statvfs v;
	if (statvfs(p->dir, &v) != 0) {
		return false;
	}
	const uint64_t whole = (uint64_t)v.f_blocks * v.f_frsize, left = (uint64_t)v.f_bavail * v.f_frsize + freed;
	const uint64_t share = whole / 100u * p->spare_percent;
	return left >= bytes + (share > p->spare_bytes ? share : p->spare_bytes);
}

static uint64_t size_of(const char *path)
{
	struct stat s;
	return stat(path, &s) == 0 ? (uint64_t)s.st_blocks * 512u : 0u;
}

bool save_make_room(const struct save_place *p, uint64_t bytes)
{
	char path[SAVE_PATH];
	for (;;) {
		const struct save_files f = save_files_in(p->dir);
		if (f.n < p->keep) {
			return fits(p, bytes, 0);
		}
		// one goes at a time, and none when the new one has no room even so
		if (!save_name(path, p->dir, &f.oldest, false) || !fits(p, bytes, size_of(path)) || unlink(path) != 0) {
			return false;
		}
	}
}

bool save_finish(int fd, const char *dir, const struct save_id *id)
{
	char part[SAVE_PATH], name[SAVE_PATH];
	return save_name(part, dir, id, true) && save_name(name, dir, id, false) && fsync(fd) == 0 && rename(part, name) == 0 &&
	       sync_dir(dir);
}
