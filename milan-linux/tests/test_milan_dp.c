// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_milan_dp.c - milan-dp prints a whole page or none:
//   - both blocks written: the page with the media block's lines, exit status 0;
//   - no media block yet: the datapath block's page alone, exit status 0;
//   - a writer interrupted in a write, of either block, that never ends it: no page, the block's name on stderr,
//     exit status 1;
//   - the same writer, going on 30 ms later: the whole page;
//   - a media block of another version, or cut short: no page, its name, exit status 1. In the first microseconds of
//     a first start the block has no version yet: the same;
//   - the datapath block alone named: its page alone, whatever is under the media block's default name.
//
// The last one puts a block of its own under that name, so run this in a /dev/shm of its own (make check-milan-dp).
// usage: test_milan_dp <milan-dp>
#define _GNU_SOURCE
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../src/datapath.h"
#include "../src/media.h"

static int fails;
static bool alone;            // milan-dp is given the datapath block's name only
static const char *program;
static char dp_name[64], media_name[64];

// Everything FD's file holds, as text.
static void slurp(int fd, char *text, size_t room)
{
	ssize_t n = pread(fd, text, room - 1u, 0);
	text[n < 0 ? 0 : n] = '\0';
}

// Runs milan-dp on the two blocks: its exit status, its page and its message.
static int run(char *page, size_t page_room, char *message, size_t message_room)
{
	int out = memfd_create("page", 0), err = memfd_create("message", 0);
	pid_t pid = out < 0 || err < 0 ? -1 : fork();
	if (pid < 0) {
		perror("test_milan_dp");
		exit(1);
	}
	if (pid == 0) {
		dup2(out, STDOUT_FILENO);
		dup2(err, STDERR_FILENO);
		execl(program, program, dp_name, alone ? NULL : media_name, (char *)NULL);
		_exit(127);
	}
	int status = 0;
	waitpid(pid, &status, 0);
	slurp(out, page, page_room);
	slurp(err, message, message_room);
	close(out);
	close(err);
	return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

// WHOLE: the media block's lines too. BAD: the block the message names, for a page not printed; NULL for a page.
static void expect(const char *what, bool whole, const char *bad)
{
	static char page[65536], message[4096];
	int rc = run(page, sizeof page, message, sizeof message);
	bool ok;
	if (bad != NULL) {
		ok = rc == 1 && page[0] == '\0' && strstr(message, bad) != NULL;
	} else {
		ok = rc == 0 && message[0] == '\0' && strstr(page, "\nmap_seq=") != NULL &&
		     (strstr(page, "\nmedia_mode=") != NULL) == whole &&
		     (strstr(page, "\nplayout_underruns=") != NULL) == whole;
	}
	printf("  %s  %s\n", ok ? "ok  " : "FAIL", what);
	if (!ok) {
		printf("        exit %d, %zu bytes printed, stderr: %s\n", rc, strlen(page), message);
		fails++;
	}
}

static void *end_later(void *media)
{
	nanosleep(&(struct timespec){.tv_nsec = 30000000}, NULL);
	milan_media_end(media);
	return NULL;
}

static void clean(void)
{
	shm_unlink(dp_name);
	shm_unlink(media_name);
}

int main(int argc, char **argv)
{
	if (argc != 2) {
		fprintf(stderr, "usage: test_milan_dp <milan-dp>\n");
		return 2;
	}
	program = argv[1];
	snprintf(dp_name, sizeof dp_name, "/test-milan-dp-%d", (int)getpid());
	snprintf(media_name, sizeof media_name, "/test-milan-dp-media-%d", (int)getpid());
	atexit(clean);

	struct milan_dp *dp = milan_dp_create(dp_name);
	if (dp == NULL) {
		perror(dp_name);
		return 1;
	}
	expect("no media block yet: the datapath block's page", false, NULL);
	struct milan_media *media = milan_media_create(media_name);
	if (media == NULL) {
		perror(media_name);
		return 1;
	}
	expect("both blocks: the whole page", true, NULL);

	milan_media_begin(media);
	expect("the media block's writer interrupted: no page", false, media_name);
	pthread_t writer;
	if (pthread_create(&writer, NULL, end_later, media) != 0) {
		return 1;
	}
	expect("the writer goes on 30 ms later: the whole page", true, NULL);
	pthread_join(writer, NULL);

	milan_dp_begin(dp);
	expect("the datapath block's writer interrupted: no page", false, dp_name);
	milan_dp_end(dp);
	expect("both written again: the whole page", true, NULL);

	media->version++;
	expect("a media block of another version: no page", false, media_name);
	media->version--;
	int fd = shm_open(media_name, O_RDWR, 0);
	if (fd < 0 || ftruncate(fd, 64) != 0) {
		perror(media_name);
		return 1;
	}
	close(fd);
	expect("a media block cut short: no page", false, media_name);

	fd = shm_open(MILAN_MEDIA_NAME, O_RDWR | O_CREAT | O_EXCL, 0600);
	if (fd < 0 || ftruncate(fd, 64) != 0) {
		perror(MILAN_MEDIA_NAME);
		return 1;
	}
	close(fd);
	alone = true;
	expect("the datapath block alone named, another block under the default name: its page alone", false, NULL);
	shm_unlink(MILAN_MEDIA_NAME);

	printf("test_milan_dp: %s\n", fails == 0 ? "PASS" : "FAIL");
	return fails != 0;
}
