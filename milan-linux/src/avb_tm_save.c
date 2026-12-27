// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// avb-tm-save - keeps what the media threads recorded in the last seconds when a
// fault comes (tm_save.h). A program of its own, at the lowest priority on
// CPU 0: whatever goes wrong with it, the audio does not notice.
//
//   a look every 200 ms --> a fault --> 1 s more --> the rings to a file in RAM --> the same file to the card, slower
//
// Faults that go on would fill the card, and push out the files of their start.
// So the time to the next file doubles with each, up to an hour, and is a
// minute again after an hour without a fault.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

#include "crc32.h"
#include "gptp_shm.h"
#include "tm_save.h"

#define SECOND 1000000000LL
#define LOOK_NS (SECOND / 5)
#define GATHER_NS SECOND                // what follows a fault belongs to it
#define GAP_FIRST_NS (60 * SECOND)
#define GAP_MOST_NS (3600 * SECOND)
#define QUIET_NS (3600 * SECOND)
#define OLDEST_NS (6 * SECOND)          // a fault at its file's start: the rings hold 8 s, and what came before it goes first
#define PUBLISHED_NS (2 * SECOND)       // older settings are of a milan-mediad that has ended, or hangs
#define SYNC_EACH (256u * 1024u)        // bytes: the card writes a little at a time, not all of it at the end
#define LARGEST_FILE (12u * 1024u * 1024u)
#define MEMORY_LEFT_KB (64L * 1024L)    // with less, no file: memory that the audio's programs may need is not for it

struct options {
	const char *media, *gptp, *sysfs, *meminfo;
	const char *ram, *card, *lock;
	bool to_card;
	bool once;
	long ram_pace, card_pace;       // bytes a second
	long steady_s;                  // a test: copies without a pause, for so long
};

struct tally {
	uint64_t files, bytes;
	int64_t ns;                     // that they took
};

struct saver {
	const struct options *is;
	struct save_watch watch;
	struct save_counts causes;      // of the file to come
	int64_t due_ns;                 // when it is made, 0: no fault waits
	int64_t gap_ns, next_ns;        // from the last file to the next, at least
	int64_t fault_ns;               // the last one
	int64_t looked_ns;              // the last look, 0: none yet
	int64_t after_ns;               // the fault to come into a file came after this look
	uint64_t not_saved;
	struct tally in_ram, on_card;
};

static volatile sig_atomic_t stop;      // it ends once the file in hand has its place

static void on_stop(int signal)
{
	(void)signal;
	stop = 1;
}

static int64_t time_of(clockid_t clock)
{
	struct timespec t;
	clock_gettime(clock, &t);
	return t.tv_sec * SECOND + t.tv_nsec;
}

// Whoever read it has ended: nobody wants the rest
static bool reader_gone(int fd)
{
	struct pollfd p = {.fd = fd};
	return fd >= 0 && poll(&p, 1, 0) > 0;
}

static void sleep_ns(int64_t ns)
{
	const struct timespec t = {.tv_sec = ns / SECOND, .tv_nsec = ns % SECOND};
	nanosleep(&t, NULL);
}

// ---- a paced file -------------------------------------------------------------------------------

struct paced {
	int fd;
	int64_t period_ns, next_ns;     // of a piece
	int64_t begun_ns;
	uint64_t bytes, synced;
	bool card;
	int reader;                     // of the recording, -1: a file
};

static struct paced paced(int fd, long pace, bool card)
{
	const int64_t now = time_of(CLOCK_MONOTONIC);
	return (struct paced){.fd = fd, .period_ns = SECOND * SAVE_PIECE / pace, .next_ns = now, .begun_ns = now, .card = card, .reader = -1};
}

static int new_file(const char *path)
{
	return open(path, O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0640);
}

static bool put(void *ctx, const void *bytes, uint32_t n)
{
	struct paced *f = ctx;
	if (reader_gone(f->reader)) {
		return false;
	}
	for (uint32_t done = 0; done < n;) {
		const ssize_t k = write(f->fd, (const char *)bytes + done, n - done);
		if (k < 0 && errno != EINTR) {
			return false;
		}
		done += k > 0 ? (uint32_t)k : 0u;
	}
	f->bytes += n;
	if (f->card && f->bytes - f->synced >= SYNC_EACH) {
		f->synced = f->bytes;
		return fdatasync(f->fd) == 0;
	}
	return true;
}

// To the next piece's time. One that comes late is not made up for: that would be a faster copy
static void pause_after(void *ctx)
{
	struct paced *f = ctx;
	const int64_t now = time_of(CLOCK_MONOTONIC);
	f->next_ns += f->period_ns;
	if (f->next_ns > now) {
		sleep_ns(f->next_ns - now);
	} else {
		f->next_ns = now;
	}
}

// ---- the recording ------------------------------------------------------------------------------

_Static_assert(offsetof(struct mtm_slots, head) == 0u && offsetof(struct mtm_passes, head) == 0u, "map_ring() reads it");

// NULL for an empty one too (same_run)
static const void *map_ring(const char *media, const char *suffix, size_t size, uint32_t magic, size_t is_at)
{
	char name[96];
	struct stat s;
	if (snprintf(name, sizeof name, "/%s%s", media, suffix) >= (int)sizeof name) {
		return NULL;
	}
	const int fd = shm_open(name, O_RDONLY | O_CLOEXEC, 0);
	if (fd < 0) {
		return NULL;
	}
	const void *p = fstat(fd, &s) == 0 && (size_t)s.st_size >= size ? mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0) : MAP_FAILED;
	close(fd);
	if (p == MAP_FAILED) {
		return NULL;
	}
	const struct mtm_ring_is *is = (const void *)((const char *)p + is_at);
	const bool empty = atomic_load_explicit((const _Atomic uint64_t *)p, memory_order_acquire) == 0u;
	if (is->magic != magic || is->records != MTM_RING || empty) {
		munmap((void *)p, size);
		return NULL;
	}
	return p;
}

static void unmap_rings(const struct save_rings *r)
{
	if (r->slots != NULL) {
		munmap((void *)r->slots, sizeof *r->slots);
	}
	if (r->passes != NULL) {
		munmap((void *)r->passes, sizeof *r->passes);
	}
}

// Mapped for one copy only: a milan-mediad that starts again has new rings
static struct save_rings map_rings(const char *media)
{
	return (struct save_rings){
		.slots = map_ring(media, MTM_TALKER_RING, sizeof(struct mtm_slots), MTM_SLOTS_MAGIC, offsetof(struct mtm_slots, is)),
		.passes = map_ring(media, MTM_LISTENER_RING, sizeof(struct mtm_passes), MTM_PASSES_MAGIC, offsetof(struct mtm_passes, is))};
}

// What milan-mediad leaves behind at its end would be taken for the present
static bool writer_lives(const struct media_tm *tm)
{
	return time_of(CLOCK_MONOTONIC) - tm->published_ns <= PUBLISHED_NS && (kill((pid_t)tm->writer_pid, 0) == 0 || errno == EPERM);
}

// Whether the rings are of the milan-mediad that the last look saw, and it runs. Its start makes the rings, then the block,
// then the threads: so a ring that has a record is of a run that the block tells
static bool same_run(const struct saver *s)
{
	struct media_tm tm;
	if (!save_block_read(s->is->media, &tm) || !writer_lives(&tm)) {
		return false;
	}
	const struct save_run run = save_run_of(s->is->media, &tm);
	return save_same_run(&run, &s->watch.run);
}

static void first_word(char *to, size_t size, const char *path, const char *format)
{
	char line[128];
	FILE *f = fopen(path, "re");
	while (f != NULL && fgets(line, sizeof line, f) != NULL) {
		char word[64];
		if (sscanf(line, format, word) == 1) {
			snprintf(to, size, "%s", word);
			break;
		}
	}
	if (f != NULL) {
		fclose(f);
	}
}

static enum save_gptp gptp_is(const char *name)
{
	struct gptp_shm g;
	struct gptp_status s;
	if (gptp_shm_open(&g, name) != 0) {
		return SAVE_GPTP_UNKNOWN;
	}
	const bool known = gptp_shm_read(&g, &s);
	gptp_shm_close(&g);
	if (!known) {
		return SAVE_GPTP_UNKNOWN;
	}
	if (s.port_state == GPTP_PORT_MASTER) {
		return SAVE_GPTP_GRANDMASTER;
	}
	return s.locked != 0u ? SAVE_GPTP_LOCKED : SAVE_GPTP_UNLOCKED;
}

// The wall clock says something only once it was set
static int64_t wall_clock(void)
{
	const int64_t set_after = 1609459200LL * SECOND;        // 2021
	const int64_t now = time_of(CLOCK_REALTIME);
	return now > set_after ? now : 0;
}

static struct save_head head_of(const struct saver *s, uint64_t number)
{
	const struct media_tm *tm = &s->watch.tm;
	struct save_head h = {
		.magic = SAVE_MAGIC, .format = SAVE_FORMAT, .head_size = sizeof h,
		.slot_size = sizeof(struct mtm_slot), .pass_size = sizeof(struct mtm_pass), .pdu_size = sizeof(struct mtm_pdu),
		.first_pdus = MTM_FIRST_PDUS, .number = number,
		.gptp_is = gptp_is(s->is->gptp), .uptime_ns = time_of(CLOCK_BOOTTIME),
		.gptp_ns = tm->published_gptp_ns + time_of(CLOCK_MONOTONIC) - tm->published_ns, .wall_ns = wall_clock(),
		.lead_ns = tm->lead_ns, .fixed_delay_ns = tm->fixed_delay_ns, .late_ns = tm->late_ns, .guard_ns = tm->guard_ns,
		.early_ns = tm->early_ns, .not_saved = s->not_saved};
	memcpy(h.cause, s->causes.n, sizeof h.cause);
	first_word(h.boot_id, sizeof h.boot_id, "/proc/sys/kernel/random/boot_id", "%39s");
	first_word(h.version, sizeof h.version, "/etc/os-release", "VERSION_ID=\"%63[^\"]");
	return h;
}

// The head goes last, over the empty one: a file cut short has none
static bool record(const struct saver *s, struct paced *f, struct save_head *h)
{
	static const struct save_head none;
	const struct save_sink to = {.put = put, .pause = pause_after, .ctx = f};
	const struct save_rings rings = map_rings(s->is->media);
	const bool copied = same_run(s) && (rings.slots != NULL || rings.passes != NULL) && put(f, &none, sizeof none) &&
			    save_copy(&rings, h->ring, &to);
	unmap_rings(&rings);
	h->size = f->bytes;
	h->crc = crc32((const uint8_t *)h, sizeof *h);
	return copied && pwrite(f->fd, h, sizeof *h, 0) == (ssize_t)sizeof *h;
}

// ---- the files ----------------------------------------------------------------------------------

static struct save_place ram_place(const struct options *is)
{
	return (struct save_place){.dir = is->ram, .keep = 2u, .spare_bytes = 4u << 20};
}

static struct save_place card_place(const struct options *is)
{
	return (struct save_place){.dir = is->card, .keep = 5u, .spare_bytes = 50u << 20, .spare_percent = 10u};
}

// Held while this program reads the rings or has a file in hand: another one of it waits, or tries again. -1: not taken
static int try_lock(const struct options *is)
{
	const int fd = open(is->lock, O_WRONLY | O_CREAT | O_CLOEXEC, 0640);
	if (fd >= 0 && flock(fd, LOCK_EX | LOCK_NB) != 0) {
		close(fd);
		errno = EWOULDBLOCK;
		return -1;
	}
	return fd;
}

// -1: there is no lock to be had, or nobody wants it any more. Then nothing is touched
static int wait_lock(const struct options *is, int reader)
{
	while (!stop && !reader_gone(reader)) {
		const int fd = try_lock(is);
		if (fd >= 0 || errno != EWOULDBLOCK) {
			return fd;
		}
		sleep_ns(LOOK_NS);
	}
	return -1;
}

static bool finished(struct paced *f, const char *dir, const struct save_id *id, bool written, struct tally *all)
{
	char part[SAVE_PATH];
	const bool ok = written && save_finish(f->fd, dir, id);
	if (!ok && save_name(part, dir, id, true)) {
		unlink(part);
	}
	close(f->fd);
	*all = (struct tally){all->files + ok, all->bytes + f->bytes, all->ns + time_of(CLOCK_MONOTONIC) - f->begun_ns};
	return ok;
}

// A file that the card never took goes when RAM needs its place
static void tell_lost(const struct options *is)
{
	const struct save_files left = save_files_in(is->ram);
	char name[SAVE_PATH];
	if (is->to_card && left.n >= ram_place(is).keep && save_name(name, is->ram, &left.oldest, false)) {
		syslog(LOG_WARNING, "%s: lost, the card did not take it and a newer one needs its place", name);
	}
}

static bool save_to_ram(struct saver *s, struct save_id *id)
{
	const struct save_place place = ram_place(s->is);
	char part[SAVE_PATH];
	struct save_head h = head_of(s, save_next_number(s->is->ram, s->is->card));
	*id = (struct save_id){.number = h.number};
	memcpy(id->boot, h.boot_id, sizeof id->boot - 1u);
	tell_lost(s->is);
	if (h.number == 0u || !save_make_room(&place, LARGEST_FILE) || !save_name(part, place.dir, id, true)) {
		return false;
	}
	struct paced f = paced(new_file(part), s->is->ram_pace, false);
	return f.fd >= 0 && finished(&f, place.dir, id, record(s, &f, &h), &s->in_ram);
}

static bool copy_paced(int from, struct paced *to)
{
	char piece[SAVE_PIECE];
	ssize_t n;
	while ((n = read(from, piece, sizeof piece)) > 0) {
		if (!put(to, piece, (uint32_t)n)) {
			return false;
		}
		pause_after(to);
	}
	return n == 0;
}

static bool copy_to_card(struct saver *s, const struct save_id *id)
{
	const struct save_place place = card_place(s->is);
	char name[SAVE_PATH], part[SAVE_PATH];
	if (!save_name(name, s->is->ram, id, false) || !save_name(part, place.dir, id, true) || !save_make_room(&place, LARGEST_FILE)) {
		return false;
	}
	const int from = open(name, O_RDONLY | O_CLOEXEC);
	if (from < 0) {
		return false;
	}
	struct paced f = paced(new_file(part), s->is->card_pace, true);
	const bool ok = f.fd >= 0 && finished(&f, place.dir, id, copy_paced(from, &f), &s->on_card);
	close(from);
	return ok;
}

// The one in RAM goes when the card has it all
static bool move_to_card(struct saver *s, const struct save_id *id)
{
	char name[SAVE_PATH];
	return copy_to_card(s, id) && save_name(name, s->is->ram, id, false) && unlink(name) == 0;
}

// All that RAM holds, the oldest first; once it has to stop, one more at most. Whether none is left
static bool move_left(struct saver *s)
{
	struct save_files left = save_files_in(s->is->ram);
	while (left.n != 0u && move_to_card(s, &left.oldest)) {
		left = save_files_in(s->is->ram);
		if (stop) {
			break;
		}
	}
	return left.n == 0u;
}

// ---- the faults ---------------------------------------------------------------------------------

static void tell(const struct saver *s, const struct save_id *id, const char *where)
{
	char name[SAVE_PATH];
	for (unsigned k = 0; k < SAVE_CAUSES; ++k) {
		if (s->causes.n[k] != 0u && save_name(name, where, id, false)) {
			syslog(LOG_WARNING, "%s: %s, %llu", name, save_cause_names[k], (unsigned long long)s->causes.n[k]);
		}
	}
}

static bool memory_left(const struct options *is)
{
	char kb[64] = "";
	first_word(kb, sizeof kb, is->meminfo, "MemAvailable: %63[0-9]");
	return strtol(kb, NULL, 10) >= MEMORY_LEFT_KB;
}

static uint64_t faults_of(const struct save_counts *c)
{
	uint64_t n = 0;
	for (unsigned k = 0; k < SAVE_CAUSES; ++k) {
		n += c->n[k];
	}
	return n;
}

static void none_kept(struct saver *s, const char *why)
{
	syslog(LOG_WARNING, "a fault, and no trace of it: %s", why);
	s->not_saved += faults_of(&s->causes);
}

static bool save(struct saver *s)
{
	struct save_id id;
	if (!memory_left(s->is)) {
		none_kept(s, "too little memory is left");
		return false;
	}
	if (!save_to_ram(s, &id)) {
		none_kept(s, "no room, or no recording");
		return false;
	}
	const bool moved = s->is->to_card && move_left(s);
	if (s->is->to_card && !moved) {
		syslog(LOG_WARNING, "%s takes no file, or has too little room: this one stays in RAM until the next save", s->is->card);
	}
	tell(s, &id, moved ? s->is->card : s->is->ram);
	s->not_saved = 0;
	return true;
}

static void done_with(struct saver *s)
{
	s->causes = (struct save_counts){{0}};
	s->due_ns = 0;
}

static void on_fault(struct saver *s, const struct save_counts *c, int64_t now, int64_t looked_ns)
{
	if (now - s->fault_ns >= QUIET_NS) {
		s->gap_ns = GAP_FIRST_NS;
	}
	s->fault_ns = now;
	if (s->due_ns == 0 && now < s->next_ns) {
		s->not_saved += faults_of(c);
		return;
	}
	if (s->due_ns == 0) {
		s->due_ns = now + GATHER_NS;
		s->after_ns = looked_ns;
	}
	save_counts_add(&s->causes, c);
}

// Only a file makes the next one wait longer
static void when_due(struct saver *s, int64_t now)
{
	if (now - s->after_ns > OLDEST_NS) {
		none_kept(s, "it waited too long, and may be written over");
		done_with(s);
		return;
	}
	const int lock = try_lock(s->is);
	if (lock < 0) {
		return;                 // at the next look
	}
	const bool saved = save(s);
	close(lock);
	done_with(s);
	s->next_ns = now + (saved ? s->gap_ns : GAP_FIRST_NS);
	if (saved) {
		s->gap_ns = 2 * s->gap_ns < GAP_MOST_NS ? 2 * s->gap_ns : GAP_MOST_NS;
	}
}

static void look(struct saver *s)
{
	struct save_counts c;
	const int64_t now = time_of(CLOCK_MONOTONIC);
	const struct save_run run = s->watch.run;
	const int64_t looked_ns = s->looked_ns != 0 ? s->looked_ns : now;
	s->looked_ns = now;
	const bool seen = save_watch_look(&s->watch, now, &c);
	if (s->due_ns != 0 && !save_same_run(&s->watch.run, &run)) {
		none_kept(s, "milan-mediad started again");
		done_with(s);
	}
	if (seen && faults_of(&c) != 0u) {
		on_fault(s, &c, now, looked_ns);
	}
	if (s->due_ns != 0 && now >= s->due_ns) {
		when_due(s, now);
	}
}

// At the stop. A fault that still waits gets its file, or a line in the log; and the card may take files again
static void last_try(struct saver *s)
{
	if (s->due_ns != 0) {
		when_due(s, time_of(CLOCK_MONOTONIC));
	}
	if (s->due_ns != 0) {
		none_kept(s, "avb-tm-save was stopped");
	}
	const int lock = s->is->to_card ? try_lock(s->is) : -1;
	if (lock >= 0) {
		move_left(s);
		close(lock);
	}
}

// What an earlier one had no time to move, before a next file takes its place
static void take_over(struct saver *s)
{
	const int lock = wait_lock(s->is, -1);
	if (lock < 0) {
		return;
	}
	save_tidy(s->is->ram);
	if (s->is->to_card) {
		save_tidy(s->is->card);
		move_left(s);
	}
	close(lock);
}

// ---- the program --------------------------------------------------------------------------------

static void tell_pace(const char *where, const struct tally *all)
{
	printf("%s: %llu files, %llu bytes in %.1f s: %.2f MB/s\n", where, (unsigned long long)all->files, (unsigned long long)all->bytes,
	       (double)all->ns / 1e9, all->ns != 0 ? (double)all->bytes * 1e3 / (double)all->ns : 0.0);
}

static void empty(const char *dir)
{
	char path[SAVE_PATH];
	for (struct save_files f; (f = save_files_in(dir)).n != 0u;) {
		if (!save_name(path, dir, &f.oldest, false) || unlink(path) != 0) {
			break;
		}
	}
	if (snprintf(path, sizeof path, "%s/last-number", dir) < (int)sizeof path) {
		unlink(path);
	}
	rmdir(dir);
}

// For the board test of what a copy costs the audio: the rings to RAM one after the other, or with -D one file to the card
// again and again. In folders of its own. The pace is told as it was reached
static bool steady(struct saver *s)
{
	struct save_counts none;
	struct save_id id;
	const int lock = wait_lock(s->is, -1);
	if (lock < 0) {
		return false;
	}
	mkdir(s->is->ram, 0750);
	if (s->is->to_card) {
		mkdir(s->is->card, 0750);
	}
	bool ok = save_watch_look(&s->watch, time_of(CLOCK_MONOTONIC), &none) && memory_left(s->is) && save_to_ram(s, &id);
	const int64_t end = time_of(CLOCK_MONOTONIC) + s->is->steady_s * SECOND;
	while (ok && time_of(CLOCK_MONOTONIC) < end) {
		ok = memory_left(s->is) && (s->is->to_card ? copy_to_card(s, &id) : save_to_ram(s, &id));
	}
	tell_pace("RAM", &s->in_ram);
	tell_pace("card", &s->on_card);
	empty(s->is->ram);
	if (s->is->to_card) {
		empty(s->is->card);
	}
	close(lock);
	return ok;
}

// For a recording by hand: what the threads did up to now. It has no name, so nothing stays on the board whenever this ends
static int made_by_hand(struct saver *s, int reader)
{
	struct save_counts none;
	const int lock = wait_lock(s->is, reader);
	if (lock < 0) {
		fprintf(stderr, "avb-tm-save: no lock at %s\n", s->is->lock);
		return -1;
	}
	if (!save_watch_look(&s->watch, time_of(CLOCK_MONOTONIC), &none)) {
		fputs("avb-tm-save: no recording: is AVB_MEDIA_TELEMETRY=1 and the diagnostics off?\n", stderr);
		close(lock);
		return -1;
	}
	struct paced f = paced(memory_left(s->is) ? memfd_create("media-trace", MFD_CLOEXEC) : -1, s->is->ram_pace, false);
	struct save_head h = head_of(s, 0);
	f.reader = reader;
	const bool ok = f.fd >= 0 && record(s, &f, &h) && lseek(f.fd, 0, SEEK_SET) == 0;
	close(lock);
	if (!ok) {
		fputs("avb-tm-save: too little memory is left, or milan-mediad has just started, or ended\n", stderr);
		close(f.fd);
	}
	return ok ? f.fd : -1;
}

static bool once(struct saver *s, int to)
{
	const int made = made_by_hand(s, to);
	struct paced out = {.fd = to, .reader = -1};
	const bool ok = made >= 0 && copy_paced(made, &out);
	if (made >= 0) {
		close(made);
	}
	return ok;
}

static int usage(void)
{
	fputs("usage: avb-tm-save [-D] [-R BYTES/S] [-C BYTES/S] [-1 | -T SECONDS]\n"
	      "  -D  the files go to the card, 5 of them; without it 2 stay in RAM\n"
	      "  -R, -C  the pace to RAM and to the card\n"
	      "  -1  once, now, to stdout\n"
	      "  -T  a test: copies without a pause, for SECONDS\n", stderr);
	return 2;
}

static bool positive(const char *text, long *to)
{
	char *end;
	*to = strtol(text, &end, 10);
	return end != text && *end == '\0' && *to > 0;
}

static bool options_of(int argc, char **argv, struct options *is)
{
	*is = (struct options){.media = "milan-media", .gptp = "flexptpd.eth0", .sysfs = "/sys", .meminfo = "/proc/meminfo",
			       .ram = "/run/avb-traces", .card = "/data/log/avb-traces", .lock = "/run/avb-tm-save.lock",
			       .ram_pace = 2000000, .card_pace = 1000000};
	bool ok = true;
	for (int o; ok && (o = getopt(argc, argv, "1DR:C:T:")) != -1;) {
		switch (o) {
		case '1': is->once = true; break;
		case 'D': is->to_card = true; break;
		case 'R': ok = positive(optarg, &is->ram_pace); break;
		case 'C': ok = positive(optarg, &is->card_pace); break;
		case 'T':
			ok = positive(optarg, &is->steady_s);
			is->ram = "/run/avb-traces/test";
			is->card = "/data/log/avb-traces/test";
			break;
		default: ok = false;
		}
	}
	return ok && optind == argc && !(is->once && is->steady_s != 0);
}

// The CPU is everybody else's first, and out of memory the kernel ends this one first
static void comes_last(void)
{
	(void)!nice(19);
	FILE *f = fopen("/proc/self/oom_score_adj", "we");
	if (f != NULL) {
		fputs("1000", f);
		fclose(f);
	}
}

static struct saver saver_of(const struct options *is)
{
	return (struct saver){.is = is, .watch = {.media_name = is->media, .sysfs = is->sysfs}, .gap_ns = GAP_FIRST_NS, .fault_ns = -QUIET_NS};
}

int main(int argc, char **argv)
{
	struct options is;
	if (!options_of(argc, argv, &is)) {
		return usage();
	}
	comes_last();
	struct saver s = saver_of(&is);
	if (is.once || is.steady_s != 0) {
		return (is.once ? once(&s, STDOUT_FILENO) : steady(&s)) ? 0 : 1;
	}
	openlog("avb-tm-save", 0, LOG_DAEMON);
	sigaction(SIGTERM, &(struct sigaction){.sa_handler = on_stop}, NULL);
	take_over(&s);
	while (!stop) {
		look(&s);
		sleep_ns(LOOK_NS);
	}
	last_try(&s);
	return 0;
}
