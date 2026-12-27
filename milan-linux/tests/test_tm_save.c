// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_tm_save.c - avb-tm-save whole, on rings and blocks made here. Time is
// the test's: a sleep moves it on, and both writers with it, so a copy meets
// the threads as on the board. And the power goes at each step of a save.

#define _GNU_SOURCE
#include <assert.h>
#include <dirent.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

static int64_t now_ns = 100000000000;
static int fake_clock(clockid_t clock, struct timespec *t);
static int fake_sleep(const struct timespec *t, struct timespec *left);
static void fake_log(int level, const char *format, ...);
static int fake_kill(pid_t pid, int signal);
static int cut_fsync(int fd), counted_fdatasync(int fd), cut_rename(const char *from, const char *to), cut_unlink(const char *path);

#define clock_gettime fake_clock
#define nanosleep fake_sleep
#define syslog fake_log
#define kill fake_kill
#define fsync cut_fsync
#define fdatasync counted_fdatasync
#define rename cut_rename
#define unlink cut_unlink
#define main saver_main
#include "../src/shmblk.h"
#include "../src/avb_tm_save.c"
#include "../src/tm_save_copy.c"
#include "../src/tm_save_file.c"
#undef clock_gettime
#undef nanosleep
#undef syslog
#undef kill
#undef fsync
#undef fdatasync
#undef rename
#undef unlink
#undef main

#define CHECK(ok, ...) do { bool is = (ok); printf(is ? "[PASS] " : "[FAIL] "); printf(__VA_ARGS__); putchar('\n'); failed += !is; } while (0)
static int failed;

// ---- the board ----------------------------------------------------------------------------------

#define PERIOD 125000

static char media[64], root[64], ram[96], card[96], sys[96], meminfo[96], lock_file[96];
static struct mtm_slots *slots;
static struct mtm_passes *passes;
static struct mtm_pass_writer writer;
static struct milan_media *mb;
static struct media_tm *tb;
static struct options is;
static struct saver s;
static bool threads_run = true;
static bool mediad_lives = true;
static int64_t given_ns;                // the writers have come to here
static unsigned pdus_each = 5;          // a pass: the second line too
static unsigned stall;                  // records that the threads are ahead by after the next sleep, once
static char logged[4096];
static uint64_t most_in_ram;            // bytes of all files in RAM at once, seen at each sleep

static uint64_t bytes_in(const char *dir)
{
	uint64_t bytes = 0;
	DIR *d = opendir(dir);
	for (const struct dirent *e; d != NULL && (e = readdir(d)) != NULL;) {
		struct stat of;
		bytes += fstatat(dirfd(d), e->d_name, &of, 0) == 0 && S_ISREG(of.st_mode) ? (uint64_t)of.st_size : 0u;
	}
	if (d != NULL) {
		closedir(d);
	}
	return bytes;
}

static void give_one(void)
{
	mtm_slot_end(slots, (struct mtm_slot){.t = given_ns, .woke = 1000, .work = 20000, .pdus = 2, .sent = 2});
	mtm_pass_read(&writer, given_ns, given_ns, given_ns - 700, 0);
	for (unsigned k = 0; k < pdus_each; ++k) {
		mtm_pdu_in(&writer, (struct mtm_pdu){.margin = (int32_t)writer.serial, .seq = (uint8_t)k});
	}
	mtm_pass_end(&writer, 2, MTM_PASS_TICK);
	given_ns += PERIOD;
}

static int fake_clock(clockid_t clock, struct timespec *t)
{
	const int64_t at = clock == CLOCK_REALTIME ? 5 * SECOND : now_ns;
	*t = (struct timespec){.tv_sec = at / SECOND, .tv_nsec = at % SECOND};
	return 0;
}

static int fake_kill(pid_t pid, int signal)
{
	(void)pid;
	(void)signal;
	errno = ESRCH;
	return mediad_lives ? 0 : -1;
}

static void (*meanwhile)(void);         // once, after the next sleep

static int fake_sleep(const struct timespec *t, struct timespec *left)
{
	(void)left;
	now_ns += t->tv_sec * SECOND + t->tv_nsec + stall * (int64_t)PERIOD;
	stall = 0;
	const uint64_t in_ram = bytes_in(ram);
	most_in_ram = in_ram > most_in_ram ? in_ram : most_in_ram;
	while (threads_run && given_ns < now_ns) {
		give_one();
	}
	if (threads_run && tb->published_ns != 0) {
		tb->published_ns = now_ns;
	}
	if (meanwhile != NULL) {
		void (*const what)(void) = meanwhile;
		meanwhile = NULL;
		what();
	}
	return 0;
}

static void fake_log(int level, const char *format, ...)
{
	(void)level;
	const size_t n = strlen(logged);
	va_list a;
	va_start(a, format);
	vsnprintf(logged + n, sizeof logged - n, format, a);
	va_end(a);
}

static void *ring(const char *suffix, size_t size, uint32_t magic, size_t is_at)
{
	char name[96];
	snprintf(name, sizeof name, "/%s%s", media, suffix);
	shm_unlink(name);
	const int fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
	assert(fd >= 0 && ftruncate(fd, (off_t)size) == 0);
	void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	assert(p != MAP_FAILED);
	close(fd);
	*(struct mtm_ring_is *)((char *)p + is_at) = (struct mtm_ring_is){.magic = magic, .records = MTM_RING};
	return p;
}

static void usb_missed_is(unsigned in, unsigned out)
{
	char path[192];
	const unsigned count[] = {in, out};
	const char *const name[] = {"in", "out"};
	for (unsigned k = 0; k < 2; ++k) {
		snprintf(path, sizeof path, "%s/class/sound/card0/usb_%s_missed", sys, name[k]);
		FILE *f = fopen(path, "w");
		assert(f != NULL);
		fprintf(f, "%u\n", count[k]);
		fclose(f);
	}
}

static void memory_is(long kb)
{
	FILE *f = fopen(meminfo, "w");
	assert(f != NULL);
	fprintf(f, "MemTotal:         500000 kB\nMemFree:           10000 kB\nMemAvailable:   %8ld kB\n", kb);
	fclose(f);
}

// What milan-mediad makes at its start: new files, also when the last ones are still there
static void mediad(void)
{
	slots = ring(MTM_TALKER_RING, sizeof *slots, MTM_SLOTS_MAGIC, offsetof(struct mtm_slots, is));
	passes = ring(MTM_LISTENER_RING, sizeof *passes, MTM_PASSES_MAGIC, offsetof(struct mtm_passes, is));
	writer = (struct mtm_pass_writer){0};
	mtm_passes_begin(&writer, passes);
	mb = milan_media_create(media);
	char name[96];
	snprintf(name, sizeof name, "%s" MEDIA_TM_SUFFIX, media);
	tb = shmblk_create(name, sizeof *tb, MEDIA_TM_MAGIC, MEDIA_TM_VERSION);
	assert(mb != NULL && tb != NULL);
	mb->n_listeners = mb->n_talkers = 4;
	mb->listener[0].active = 1;
	mb->listener[0].stream_id = 7;
	tb->lead_ns = 125000;
	tb->talks = 1;
	tb->published_ns = now_ns;
	given_ns = now_ns;
}

static void mediad_gone(void)
{
	char name[96];
	const char *const suffix[] = {"", MEDIA_TM_SUFFIX, MTM_TALKER_RING, MTM_LISTENER_RING};
	for (unsigned k = 0; k < 4; ++k) {
		snprintf(name, sizeof name, "/%s%s", media, suffix[k]);
		shm_unlink(name);
	}
}

static void board(void)
{
	char command[512];
	snprintf(media, sizeof media, "tm-save-%d", (int)getpid());
	snprintf(root, sizeof root, "/tmp/tm-save-XXXXXX");
	assert(mkdtemp(root) != NULL);
	snprintf(ram, sizeof ram, "%s/ram", root);
	snprintf(card, sizeof card, "%s/card", root);
	snprintf(sys, sizeof sys, "%s/sys", root);
	snprintf(meminfo, sizeof meminfo, "%s/meminfo", root);
	snprintf(lock_file, sizeof lock_file, "%s/lock", root);
	snprintf(command, sizeof command, "mkdir -p %s %s %s/class/sound/card0", ram, card, sys);
	assert(system(command) == 0);
	mediad();
	memory_is(200000);
	usb_missed_is(0, 0);
}

static void board_gone(void)
{
	char command[512];
	mediad_gone();
	snprintf(command, sizeof command, "rm -r %s", root);
	assert(system(command) == 0);
}

static void saver_starts(bool to_card)
{
	is = (struct options){.media = media, .gptp = "no-such-gptp", .sysfs = sys, .ram = ram, .card = card, .meminfo = meminfo, .lock = lock_file, .to_card = to_card,
			      .ram_pace = 1500000, .card_pace = 1000000};
	s = saver_of(&is);
	logged[0] = '\0';
}

static void run(int64_t ns)
{
	for (const int64_t end = now_ns + ns; now_ns < end;) {
		look(&s);
		sleep_ns(LOOK_NS);
	}
}

// ---- a file, read as the computer does ----------------------------------------------------------

struct seen {
	bool whole;
	struct save_head head;
	uint64_t records[SAVE_RINGS];
	int64_t oldest[SAVE_RINGS], newest[SAVE_RINGS];
	bool in_order;
};

static size_t record_seen(struct seen *f, unsigned ring, const uint8_t *at)
{
	struct mtm_slot slot;
	struct mtm_pass pass;
	memcpy(&slot, at, sizeof slot);
	if (ring == SAVE_PASSES) {
		memcpy(&pass, at, sizeof pass);
	}
	const int64_t t = ring == SAVE_SLOTS ? slot.t : pass.now;
	f->in_order = f->in_order && t > f->newest[ring];
	f->oldest[ring] = f->records[ring]++ == 0u ? t : f->oldest[ring];
	f->newest[ring] = t;
	return ring == SAVE_SLOTS ? sizeof slot : sizeof pass + (pass.pdus > MTM_FIRST_PDUS ? 64u : 0u);
}

static struct seen read_file(const char *path)
{
	static uint8_t blob[LARGEST_FILE];
	struct seen f = {.in_order = true};
	FILE *in = fopen(path, "r");
	const size_t n = in != NULL ? fread(blob, 1, sizeof blob, in) : 0;
	if (in != NULL) {
		fclose(in);
	}
	memcpy(&f.head, blob, sizeof f.head);
	struct save_head unsummed = f.head;
	unsummed.crc = 0;
	if (n < sizeof f.head || f.head.magic != SAVE_MAGIC || f.head.size != n || crc32((void *)&unsummed, sizeof unsummed) != f.head.crc) {
		return f;
	}
	for (size_t at = sizeof f.head; at < n;) {
		struct save_part part;
		memcpy(&part, &blob[at], sizeof part);
		memset(&blob[at + offsetof(struct save_part, crc)], 0, sizeof part.crc);
		if (at + sizeof part + part.bytes > n || crc32(&blob[at], sizeof part + part.bytes) != part.crc) {
			return f;
		}
		at += sizeof part;
		for (const size_t end = at + part.bytes; at < end;) {
			at += record_seen(&f, part.ring, &blob[at]);
		}
	}
	f.whole = true;
	return f;
}

static struct save_id id_with(uint64_t number)
{
	char boot[40] = "";
	first_word(boot, sizeof boot, "/proc/sys/kernel/random/boot_id", "%39s");
	struct save_id id = {.number = number};
	memcpy(id.boot, boot, sizeof id.boot - 1u);
	return id;
}

static struct seen read_number(const char *dir, uint64_t number)
{
	char path[SAVE_PATH];
	const struct save_id id = id_with(number);
	assert(save_name(path, dir, &id, false));
	return read_file(path);
}

// ---- 1. the copy --------------------------------------------------------------------------------

static bool all_there(const struct seen *f, unsigned ring)
{
	const struct save_ring *r = &f->head.ring[ring];
	return f->records[ring] == r->last - r->first - r->gone;
}

static void test_copy(void)
{
	struct save_id id;
	saver_starts(false);
	struct save_counts c;
	assert(save_watch_look(&s.watch, now_ns, &c));
	run(SECOND);
	assert(save_to_ram(&s, &id));
	struct seen f = read_number(ram, id.number);
	CHECK(f.whole && f.in_order && all_there(&f, SAVE_SLOTS) && f.records[SAVE_SLOTS] == 8000u + f.head.ring[0].last - 8000u &&
	      f.head.ring[0].first == 0u && f.head.ring[0].gone == 0u, "a young ring is copied whole: %llu slots, %llu passes",
	      (unsigned long long)f.records[0], (unsigned long long)f.records[1]);
	run(10 * SECOND);
	const int64_t asked = now_ns;
	assert(save_to_ram(&s, &id));
	f = read_number(ram, id.number);
	CHECK(f.whole && f.in_order && all_there(&f, 0) && all_there(&f, 1) && f.head.ring[0].gone == 0u && f.head.ring[1].gone == 0u,
	      "a full one while both threads write on: nothing is written over before it is copied");
	CHECK(asked - f.oldest[0] > 7 * SECOND + SECOND / 2 && asked - f.oldest[0] <= (MTM_RING - SAVE_START) * (int64_t)PERIOD && asked - f.newest[0] <= PERIOD &&
	      f.oldest[0] == f.oldest[1], "it holds the %.2f s before, of both threads", (double)(asked - f.oldest[0]) / 1e9);
	CHECK(s.in_ram.files == 2u && now_ns - asked > 6 * SECOND && now_ns - asked < 8 * SECOND, "at its pace: %.1f s for %.1f MB", (double)(now_ns - asked) / 1e9,
	      (double)f.head.size / 1e6);
	stall = 60000;
	assert(save_to_ram(&s, &id));
	f = read_number(ram, id.number);
	CHECK(f.whole && f.in_order && all_there(&f, 0) && all_there(&f, 1) && f.head.ring[0].gone > 50000u && f.head.ring[1].gone > 50000u,
	      "held up for 7.5 s: what was written over is left out and counted: %llu", (unsigned long long)f.head.ring[0].gone);
}

// A copy that is slower than the threads: they come nearer with each piece
static uint64_t nearest;

static bool look_how_near(void *ctx, const void *bytes, uint32_t n)
{
	(void)ctx;
	(void)n;
	struct save_part part;
	uint32_t serial;
	memcpy(&part, bytes, sizeof part);
	const bool slot = part.ring == SAVE_SLOTS;
	memcpy(&serial, (const char *)bytes + sizeof part + (slot ? offsetof(struct mtm_slot, serial) : offsetof(struct mtm_pass, serial)), sizeof serial);
	const uint64_t left = serial + (uint64_t)MTM_RING - atomic_load(slot ? &slots->head : &passes->head);
	nearest = left < nearest ? left : nearest;
	return true;
}

static void slow(void *ctx)
{
	(void)ctx;
	sleep_ns(20 * PERIOD * 10);
}

static void test_distance(void)
{
	const struct save_rings rings = map_rings(media);
	struct save_ring said[SAVE_RINGS];
	nearest = MTM_RING;
	const bool ok = save_copy(&rings, said, &(struct save_sink){.put = look_how_near, .pause = slow});
	unmap_rings(&rings);
	CHECK(ok && said[0].gone > 0u && nearest >= SAVE_CLEAR, "a copy slower than the threads stays %llu records from them",
	      (unsigned long long)nearest);
}

// ---- 2. the causes ------------------------------------------------------------------------------

static bool only(unsigned cause, uint64_t n)
{
	struct save_counts c, want = {{0}};
	want.n[cause] = n;
	return save_watch_look(&s.watch, now_ns, &c) && memcmp(&c, &want, sizeof c) == 0;
}

static void test_causes(void)
{
	saver_starts(false);
	tb->talker.found = 5;
	CHECK(only(0, 0), "what stood in the counts at the start is no fault");
	tb->talker.found = 6;
	now_ns += SAVE_SETTLE_NS - 1;
	CHECK(only(0, 0), "nor is one in the first 10 s");
	now_ns += 1;
	tb->talker.found = 8;
	CHECK(only(SAVE_TALKER_FAULT, 2), "a talker's fault, twice");
	tb->listener.found += 1;
	CHECK(only(SAVE_LISTENER_FAULT, 1), "a listener's");
	for (unsigned k = 0; k < 4; ++k) {
		mb->talker[k].underruns += 3;
	}
	CHECK(only(SAVE_UNDERRUN, 3), "an underrun, which every output repeats, once");
	mb->listener[0].media_unlocked++;
	CHECK(only(SAVE_UNLOCKED, 1), "a lock lost");
	mb->listener[0].stream_interrupted++;
	CHECK(only(SAVE_UNLOCKED, 1), "a stream interrupted");
	mb->listener[0].media_unlocked++;
	mb->listener[0].active = 0;
	CHECK(only(0, 0), "an unbinding is no fault");
	mb->listener[0].active = 1;
	mb->listener[0].milan.binds++;
	mb->listener[0].media_unlocked++;
	CHECK(only(0, 0), "nor is another binding");
	usb_missed_is(2, 1);
	CHECK(only(SAVE_USB_MISSED, 3), "USB packets missed, both ways");
	usb_missed_is(0, 0);
	CHECK(only(0, 0), "the gadget bound afresh is none");
	tb->writer_pid++;
	tb->talker.found = 50;
	CHECK(only(0, 0), "milan-mediad started again: its first 10 s are not looked at");
}

// ---- 3. faults that go on -----------------------------------------------------------------------

static unsigned files_made(const char *dir)
{
	return (unsigned)save_files_in(dir).newest;
}

static void test_pace(void)
{
	saver_starts(true);
	run(SAVE_SETTLE_NS + SECOND);
	unsigned newest = files_made(card);
	int64_t made[8] = {0};
	unsigned n = 0;
	const int64_t begin = now_ns;
	while (now_ns - begin < 40 * 60 * SECOND) {
		tb->talker.found++;
		run(SECOND);
		if (n < 8 && files_made(card) > newest) {
			newest = files_made(card);
			made[n++] = (now_ns - begin) / (60 * SECOND);
		}
	}
	CHECK(n == 6 && made[0] == 0 && made[1] == 1 && made[2] == 3 && made[3] == 7 && made[4] == 15 && made[5] == 31,
	      "a fault each second for 40 min makes 6 files, at %d %d %d %d %d %d min", (int)made[0], (int)made[1], (int)made[2], (int)made[3],
	      (int)made[4], (int)made[5]);
	const struct seen last = read_number(card, files_made(card));
	CHECK(last.whole && last.head.not_saved > 900u, "the last one says how many had none: %llu", (unsigned long long)last.head.not_saved);
	CHECK(save_files_in(card).n == 5u && save_files_in(ram).n == 0u, "the card keeps five, and none is left in RAM");
	CHECK(strstr(logged, "a slot sent late, skipped or refused") != NULL && strstr(logged, card) != NULL, "the log names the file and its cause");
	threads_run = false;
	run(QUIET_NS + SECOND);
	threads_run = true;
	given_ns = now_ns;
	const unsigned quiet = files_made(card);
	tb->talker.found++;
	run(5 * SECOND);
	tb->talker.found++;
	run(70 * SECOND);
	tb->talker.found++;
	run(15 * SECOND);
	CHECK(files_made(card) == quiet + 2u, "after an hour without a fault a minute between two files is enough again");
}

// ---- 4. places ----------------------------------------------------------------------------------

static void none_in(const char *dir)
{
	char path[SAVE_PATH];
	for (struct save_files f; (f = save_files_in(dir)).n != 0u;) {
		assert(save_name(path, dir, &f.oldest, false) && unlink(path) == 0);
	}
}

static uint64_t fault_and_wait(int64_t ns)
{
	tb->talker.found++;
	run(ns);
	const uint64_t in_ram = save_files_in(ram).newest, on_card = save_files_in(card).newest;
	return in_ram > on_card ? in_ram : on_card;
}

static void test_places(void)
{
	const struct save_files had = save_files_in(card);
	const struct save_place full = {.dir = card, .keep = 1, .spare_bytes = UINT64_MAX / 4u};
	CHECK(!save_make_room(&full, 1) && save_files_in(card).n == had.n, "no room even without the oldest: nothing is deleted for it");
	saver_starts(true);
	is.card = "/proc/no-such-place";
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t first = fault_and_wait(70 * SECOND), second = fault_and_wait(15 * SECOND);
	CHECK(read_number(ram, second).whole && second == first + 1u && strstr(logged, "stays in RAM") != NULL,
	      "a card that takes no file: they stay in RAM, one after the other, and the log says why");
	is.card = card;
	take_over(&s);
	CHECK(save_files_in(ram).n == 0u && read_number(card, second).whole, "a start moves what was left in RAM");
	saver_starts(false);
	const int by_hand = try_lock(&is);
	run(SAVE_SETTLE_NS + SECOND);
	tb->talker.found++;
	run(3 * SECOND);
	CHECK(by_hand >= 0 && save_files_in(ram).n == 0u && s.due_ns != 0, "another one reads the rings: this one waits");
	close(by_hand);
	run(6 * SECOND);
	CHECK(save_files_in(ram).newest == second + 1u && s.not_saved == 0u, "and then makes its file");
}

static bool in_log(const char *what)
{
	return strstr(logged, what) != NULL;
}

// The card takes no files for a while. RAM holds two; each save moves all it can, and so does a stop
static void test_card_again(void)
{
	saver_starts(true);
	none_in(ram);
	is.card = "/proc/no-such-place";
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t first = fault_and_wait(70 * SECOND);
	is.card = card;
	const uint64_t second = fault_and_wait(130 * SECOND);
	CHECK(second == first + 1u && save_files_in(ram).n == 0u && read_number(card, first).whole && read_number(card, second).whole,
	      "the card takes files again: the next save moves the one left in RAM too");
	is.card = "/proc/no-such-place";
	const uint64_t lost = fault_and_wait(250 * SECOND), kept = fault_and_wait(500 * SECOND);
	char name[SAVE_PATH];
	const struct save_id id = id_with(lost);
	assert(save_name(name, ram, &id, false));
	CHECK(kept == lost + 1u && save_files_in(ram).n == 2u && !in_log(": lost"), "it takes none for longer: RAM holds two");
	const uint64_t last = fault_and_wait(8 * SECOND);
	CHECK(in_log(name) && in_log(": lost") && access(name, F_OK) != 0 && read_number(ram, last).whole,
	      "a third needs the place of the first, and the log names the one that goes");
	is.card = card;
	stop = 1;
	last_try(&s);
	stop = 0;
	CHECK(save_files_in(ram).n == 0u && read_number(card, kept).whole && read_number(card, last).whole, "a stop moves them");
}

// Someone else reads the rings longer than they hold a fault
static void test_waits_no_longer(void)
{
	saver_starts(false);
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t newest = save_files_in(ram).newest;
	const int other = try_lock(&is);
	fault_and_wait(10 * SECOND);
	close(other);
	run(10 * SECOND);
	CHECK(save_files_in(ram).newest == newest && s.due_ns == 0 && s.not_saved == 1u && in_log("waited too long"),
	      "the recording is in use for 10 s: no file that lacks its fault, and the log says so");
	tb->talker.found++;
	now_ns += 5 * SECOND;
	run(10 * SECOND);
	CHECK(save_files_in(ram).newest == newest && s.not_saved == 2u, "a look that comes late: the same");
	tb->talker.found++;
	now_ns += 10 * SECOND;
	shmblk_begin(tb);
	look(&s);
	shmblk_end(tb);
	run(10 * SECOND);
	CHECK(save_files_in(ram).newest == newest && s.not_saved == 3u, "and that sees nothing, as milan-mediad is writing the counts: the same");
	tb->talker.found++;
	now_ns += 3 * SECOND;
	look(&s);
	const int longer = try_lock(&is);
	run(3 * SECOND);
	close(longer);
	run(SECOND);
	CHECK(save_files_in(ram).newest == newest && s.not_saved == 4u, "a bit of both: the same");
	const int again = try_lock(&is);
	fault_and_wait(2 * SECOND);
	last_try(&s);
	CHECK(s.not_saved == 5u && in_log("was stopped"), "stopped while a fault waits: the log says so");
	close(again);
}

// The most a file can hold: every pass with packets in its second line. The oldest file goes before a new one is begun
static void test_memory(void)
{
	pdus_each = MTM_PDUS;
	for (unsigned most = 1; most <= 2u; ++most) {
		const bool to_card = most == 1u;
		saver_starts(to_card);
		save_make_room(&(struct save_place){.dir = ram, .keep = 1}, 0);
		run(SAVE_SETTLE_NS + SECOND);
		most_in_ram = 0;
		for (unsigned k = 0; k < 4u; ++k) {
			tb->talker.found++;
			run((1 << k) * 60 * SECOND);
		}
		const unsigned kept = save_files_in(ram).n;
		CHECK(kept == (to_card ? 0u : 2u) && most_in_ram > most * 10000000u && most_in_ram <= most * (uint64_t)LARGEST_FILE,
		      "%s: %u files stay in RAM, and at most %.1f MB were in it at once", to_card ? "to the card" : "RAM alone", kept,
		      (double)most_in_ram / 1e6);
	}
	pdus_each = 5;
	saver_starts(false);
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t newest = save_files_in(ram).newest;
	memory_is(MEMORY_LEFT_KB - 1);
	tb->talker.found++;
	run(3 * SECOND);
	CHECK(save_files_in(ram).newest == newest && s.not_saved == 1u && strstr(logged, "too little memory") != NULL,
	      "with too little memory left there is no file, and the log says so");
	memory_is(MEMORY_LEFT_KB);
	run(61 * SECOND);
	CHECK(s.gap_ns == GAP_FIRST_NS, "no file, no longer wait for the next");
	tb->talker.found++;
	run(10 * SECOND);
	const struct seen f = read_number(ram, save_files_in(ram).newest);
	CHECK(save_files_in(ram).newest > newest && f.whole && f.head.not_saved == 1u, "the next one has it in its count");
}

// milan-mediad started anew, and avb-tm-save not: its rings and counts are other files
static void new_mediad(void)
{
	static uint32_t pid = 4711;
	mediad_gone();
	threads_run = false;
	run(SECOND / 2);
	mediad();
	threads_run = true;
	tb->writer_pid = pid++;
}

static void test_new_mediad(void)
{
	saver_starts(false);
	run(SAVE_SETTLE_NS + SECOND);
	new_mediad();
	const int64_t from = now_ns;
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t newest = save_files_in(ram).newest;
	fault_and_wait(10 * SECOND);
	const struct seen f = read_number(ram, save_files_in(ram).newest);
	CHECK(save_files_in(ram).newest > newest && f.whole && f.oldest[0] >= from && f.newest[0] > from + SAVE_SETTLE_NS && f.oldest[1] >= from,
	      "a milan-mediad started anew: a fault of its own, from its own rings");
	run(120 * SECOND);
	const uint64_t before = fault_and_wait(SECOND / 5);
	new_mediad();
	run(5 * SECOND);
	CHECK(save_files_in(ram).newest == before && s.due_ns == 0 && s.not_saved == 1u && strstr(logged, "started again") != NULL,
	      "it starts anew before a fault's file is made: none, as the new rings do not have that fault");
}

// The process stays, as with milan-mediad's own restart
static void same_process(void)
{
	const uint32_t pid = tb->writer_pid;
	const bool ran = threads_run;
	mediad();
	tb->writer_pid = pid;
	threads_run = ran;
}

static void test_same_process(void)
{
	struct save_id id;
	saver_starts(false);
	run(SAVE_SETTLE_NS + SECOND);
	same_process();
	give_one();
	CHECK(!save_to_ram(&s, &id), "started again in the same process: no file of its rings with the settings of before");
	run(SAVE_SETTLE_NS + SECOND);
	const uint64_t newest = save_files_in(ram).newest;
	fault_and_wait(SECOND / 5);
	same_process();
	run(5 * SECOND);
	CHECK(save_files_in(ram).newest == newest && s.due_ns == 0 && in_log("started again"), "nor of a fault that waited for its file then");
}

// What it leaves behind at its end
static void test_dead_mediad(void)
{
	struct save_counts c;
	struct save_id id;
	saver_starts(false);
	run(SECOND);
	assert(save_watch_look(&s.watch, now_ns, &c));
	mediad_lives = false;
	CHECK(!save_to_ram(&s, &id), "milan-mediad has ended: no file");
	mediad_lives = true;
	threads_run = false;
	run(PUBLISHED_NS + SECOND);
	CHECK(!save_to_ram(&s, &id), "nor when it has published nothing for 2 s");
	threads_run = true;
	given_ns = now_ns;
	run(SECOND / 2);
	CHECK(save_to_ram(&s, &id), "and one when it does again");
}

// ---- 5. the power goes --------------------------------------------------------------------------

static int steps_left = -1;             // to the power cut; -1: none comes

static void step(void)
{
	if (steps_left == 0) {
		_exit(9);
	}
	steps_left -= steps_left > 0;
}

static unsigned syncs;                  // of a part of a file

static int counted_fdatasync(int fd)
{
	syncs++;
	return fdatasync(fd);
}

static int cut_fsync(int fd)
{
	step();
	return fsync(fd);
}

static int cut_rename(const char *from, const char *to)
{
	step();
	return rename(from, to);
}

static int cut_unlink(const char *path)
{
	step();
	return unlink(path);
}

static bool every_file_whole(const char *dir)
{
	bool whole = true;
	DIR *d = opendir(dir);
	for (const struct dirent *e; (e = readdir(d)) != NULL;) {
		char path[SAVE_PATH + 256];
		snprintf(path, sizeof path, "%s/%s", dir, e->d_name);
		whole = whole && strstr(e->d_name, ".part") == NULL && (id_of(e->d_name).number == 0u || read_file(path).whole);
	}
	closedir(d);
	return whole;
}

// The file in RAM: fsync, rename, the folder's fsync; the same on the card; then the one in RAM goes. One step less is one
// that a power cut would tell
#define STEPS 7u

static void test_power(void)
{
	struct save_id id;
	saver_starts(true);
	run(SECOND);
	unsigned cuts = 0;
	bool whole = true;
	for (int k = 0;; ++k) {
		const pid_t child = fork();
		if (child == 0) {
			steps_left = k;
			_exit(save_to_ram(&s, &id) && move_to_card(&s, &id) ? 0 : 1);
		}
		int status;
		assert(waitpid(child, &status, 0) == child);
		save_tidy(ram);
		save_tidy(card);
		whole = whole && every_file_whole(ram) && every_file_whole(card);
		none_in(ram);
		none_in(card);
		if (WEXITSTATUS(status) != 9) {
			CHECK(WEXITSTATUS(status) == 0, "then a save goes through");
			break;
		}
		cuts++;
	}
	CHECK(cuts == STEPS && whole, "the power goes at each of %u steps: every file with a name is whole", cuts);
	take_over(&s);
	assert(save_to_ram(&s, &id));
	syncs = 0;
	assert(move_to_card(&s, &id));
	const uint64_t bytes = read_number(card, id.number).head.size;
	CHECK(syncs == bytes / (SYNC_EACH + sizeof(struct save_part)) || syncs == bytes / SYNC_EACH,
	      "the card has each 256 kB before the next: %u times for %.1f MB", syncs, (double)bytes / 1e6);
}

// ---- 6. by hand, and what the head says of gPTP -------------------------------------------------

static bool by_hand(const char *to)
{
	const int fd = open(to, O_WRONLY | O_CREAT | O_TRUNC, 0600);
	const bool ok = once(&s, fd);
	close(fd);
	return ok;
}

static void test_by_hand(void)
{
	char to[192];
	snprintf(to, sizeof to, "%s/out", root);
	saver_starts(false);
	const unsigned files = save_files_in(ram).n;
	run(10 * SECOND);
	const bool ok = by_hand(to);
	const struct seen f = read_file(to);
	CHECK(ok && f.whole && f.in_order && f.head.number == 0u && f.records[0] > 60000u && f.records[1] > 60000u &&
	      save_files_in(ram).n == files, "by hand: a whole file to stdout, and no other one");
	memory_is(MEMORY_LEFT_KB - 1);
	CHECK(!by_hand(to), "not with too little memory left");
	memory_is(200000);
	tb->published_ns = 0;
	CHECK(!by_hand(to), "not from a milan-mediad that has published nothing yet");
	tb->published_ns = now_ns;
}

static int reader[2];

static void reader_goes(void)
{
	close(reader[0]);
}

static void test_no_lock(void)
{
	char part[128];
	snprintf(part, sizeof part, "%s/fault-000001-0123abcd.mtf.part", card);
	saver_starts(true);
	run(SECOND);
	const int other = try_lock(&is);
	FILE *f = fopen(part, "w");
	assert(other >= 0 && f != NULL && fclose(f) == 0);
	stop = 1;
	take_over(&s);
	stop = 0;
	CHECK(access(part, F_OK) == 0, "stopped while it waits for the lock: the part of the one that has it stays");
	const int64_t asked = now_ns;
	assert(pipe(reader) == 0);
	meanwhile = reader_goes;
	CHECK(!once(&s, reader[1]) && now_ns - asked <= SECOND, "by hand: its reader goes while it waits for the lock, and so does it");
	close(reader[1]);
	close(other);
	assert(pipe(reader) == 0);
	meanwhile = reader_goes;
	const int64_t copied_from = now_ns;
	CHECK(!once(&s, reader[1]) && now_ns - copied_from <= SECOND, "or while it copies");
	close(reader[1]);
	is.lock = "/proc/no-such-lock";
	CHECK(!by_hand("/dev/null") && !steady(&s), "no lock to be had: no copy without it");
	is.lock = lock_file;
	is.to_card = false;
	take_over(&s);
	CHECK(access(part, F_OK) == 0, "files that stay in RAM: nothing on the card is touched");
	unlink(part);
}

// A start makes the talker's ring, the listener's, the block, then the threads. Whatever the saver sees of it, no two runs
// come into one file
static void test_two_runs(void)
{
	struct save_id id;
	struct save_counts c;
	saver_starts(false);
	assert(save_watch_look(&s.watch, now_ns, &c));
	tb->writer_pid++;
	CHECK(!save_to_ram(&s, &id), "rings of another run than the settings: no file");
	tb->writer_pid--;
	const uint64_t head = atomic_load(&passes->head);
	atomic_store(&passes->head, 0);
	threads_run = false;
	CHECK(save_to_ram(&s, &id), "a listener's ring just made, with the talker's of the run before");
	const struct seen f = read_number(ram, id.number);
	CHECK(f.whole && f.records[SAVE_SLOTS] != 0u && f.records[SAVE_PASSES] == 0u, "the talker's records alone");
	const uint64_t slots_head = atomic_load(&slots->head);
	atomic_store(&slots->head, 0);
	CHECK(!save_to_ram(&s, &id), "both rings just made, the block of the run before: no file");
	atomic_store(&slots->head, slots_head);
	atomic_store(&passes->head, head);
	threads_run = true;
}

static void little_memory(void)
{
	memory_is(MEMORY_LEFT_KB - 1);
}

// Two copies, of which the second goes to the card again and again; the last one may end after the time
static void test_steady(void)
{
	char a[128], b[128];
	saver_starts(true);
	run(SECOND);
	snprintf(a, sizeof a, "%s/test", ram);
	snprintf(b, sizeof b, "%s/test", card);
	const unsigned files = save_files_in(card).n;
	is.ram = a;
	is.card = b;
	is.steady_s = 1;
	CHECK(steady(&s) && s.on_card.files == 1u, "its time begins when the file to copy is there");
	s = saver_of(&is);
	is.steady_s = 60;
	CHECK(steady(&s) && s.in_ram.files == 1u && s.on_card.files >= 5u && save_files_in(card).n == files &&
	      access(a, F_OK) != 0 && access(b, F_OK) != 0, "a test of the card: its own files, and none of them stays");
	const double pace = (double)s.on_card.bytes * 1e9 / (double)s.on_card.ns;
	CHECK(pace > 0.95e6 && pace < 1.05e6, "at the pace asked for: %.2f MB/s", pace / 1e6);
	s = saver_of(&is);
	meanwhile = little_memory;
	CHECK(!steady(&s) && s.in_ram.files == 1u && s.on_card.files == 0u, "with too little memory left the test ends");
	s = saver_of(&is);
	CHECK(!steady(&s) && s.in_ram.files == 0u, "or does not begin");
	memory_is(200000);
}

static void test_comes_last(void)
{
	const pid_t child = fork();
	if (child == 0) {
		char score[8] = "";
		comes_last();
		first_word(score, sizeof score, "/proc/self/oom_score_adj", "%7s");
		_exit(strcmp(score, "1000") == 0 && getpriority(PRIO_PROCESS, 0) == 19 ? 0 : 1);
	}
	int status;
	assert(waitpid(child, &status, 0) == child);
	CHECK(status == 0, "at nice 19, and out of memory the kernel ends this program first");
}

static void test_gptp(void)
{
	static const struct { uint8_t state, locked; enum save_gptp is; const char *name; } cases[] = {
		{GPTP_PORT_SLAVE, 1, SAVE_GPTP_LOCKED, "locked to another board"}, {GPTP_PORT_SLAVE, 0, SAVE_GPTP_UNLOCKED, "not locked"},
		{GPTP_PORT_MASTER, 0, SAVE_GPTP_GRANDMASTER, "the grandmaster, which has nothing to lock to"}};
	char name[96], path[97];
	snprintf(name, sizeof name, "%s-gptp", media);
	snprintf(path, sizeof path, "/%s", name);
	const int fd = shm_open(path, O_RDWR | O_CREAT | O_TRUNC, 0600);
	for (unsigned k = 0; k < sizeof cases / sizeof cases[0]; ++k) {
		const struct gptp_shm_block b = {.magic = GPTP_SHM_MAGIC, .layout = GPTP_SHM_LAYOUT, .size = sizeof b.status,
						 .status = {.port_state = cases[k].state, .locked = cases[k].locked}};
		assert(fd >= 0 && pwrite(fd, &b, sizeof b, 0) == (ssize_t)sizeof b);
		CHECK(gptp_is(name) == cases[k].is, "gPTP: %s", cases[k].name);
	}
	const struct gptp_shm_block busy = {.magic = GPTP_SHM_MAGIC, .layout = GPTP_SHM_LAYOUT, .size = sizeof busy.status, .seq = 1,
					    .status = {.port_state = GPTP_PORT_MASTER}};
	assert(pwrite(fd, &busy, sizeof busy, 0) == (ssize_t)sizeof busy);
	CHECK(gptp_is(name) == SAVE_GPTP_UNKNOWN, "gPTP: not known while the status is being written");
	close(fd);
	shm_unlink(path);
	CHECK(gptp_is(name) == SAVE_GPTP_UNKNOWN, "gPTP: not known without flexptpd");
}

int main(void)
{
	board();
	test_copy();
	test_distance();
	test_causes();
	test_pace();
	test_places();
	test_card_again();
	test_waits_no_longer();
	test_memory();
	test_new_mediad();
	test_same_process();
	test_dead_mediad();
	test_power();
	test_by_hand();
	test_no_lock();
	test_two_runs();
	test_steady();
	test_comes_last();
	test_gptp();
	board_gone();
	return failed != 0;
}
