// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_usb_missed.c - usb_missed_read (usb_missed.h) on a sysfs tree of its own:
//   - no class/sound, or cards without the files (another card, an older kernel): -1;
//   - the gadget card's two counts, whichever card number it has;
//   - a card with only one of the two files, or a file that holds no number, is passed over;
//   - of the cards that have both, the lowest-numbered (card2 before card10,
//     which glob lists first), whatever order the directory lists them in;
//   - a count past 32 bits.
#define _GNU_SOURCE
#include <ftw.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "../src/usb_missed.h"

static int fails;
static char root[] = "/tmp/test_usb_missed.XXXXXX";

static void put(const char *rel, const char *text)
{
	char path[512];
	snprintf(path, sizeof path, "%s/%s", root, rel);
	for (char *p = path + strlen(root) + 1; (p = strchr(p, '/')) != NULL; ++p) {
		*p = '\0';
		mkdir(path, 0755);
		*p = '/';
	}
	if (text == NULL) {
		mkdir(path, 0755);
		return;
	}
	FILE *f = fopen(path, "w");
	if (f == NULL || fputs(text, f) < 0 || fclose(f) != 0) {
		perror(path);
		exit(1);
	}
}

static void expect(const char *what, int rc, long long in, long long out)
{
	long long i = -7, o = -7;
	int r = usb_missed_read(root, &i, &o);
	if (r != rc || (rc == 0 && (i != in || o != out))) {
		printf("  FAIL  %s: rc %d in %lld out %lld\n", what, r, i, o);
		fails++;
	} else {
		printf("  ok    %s\n", what);
	}
}

static int unlink_one(const char *path, const struct stat *st, int type, struct FTW *ftw)
{
	(void)st;
	(void)type;
	(void)ftw;
	return remove(path);
}

int main(void)
{
	if (mkdtemp(root) == NULL) {
		perror("mkdtemp");
		return 1;
	}
	expect("no class/sound: -1", -1, 0, 0);
	put("class/sound/card0", NULL);
	put("class/sound/card0/id", "Dummy\n");
	expect("a card without the counter: -1", -1, 0, 0);
	put("class/sound/card1/usb_in_missed", "12\n");
	expect("a card with usb_in_missed alone: passed over", -1, 0, 0);
	put("class/sound/card1/usb_out_missed", "x\n");
	expect("usb_out_missed without a number: passed over", -1, 0, 0);
	put("class/sound/card2/usb_in_missed", "24\n");
	put("class/sound/card2/usb_out_missed", "3\n");
	expect("the gadget card (card2): its two counts", 0, 24, 3);
	put("class/sound/card10/usb_in_missed", "100\n");
	put("class/sound/card10/usb_out_missed", "4\n");
	expect("card2 and card10 with the counter: card2", 0, 24, 3);
	put("class/sound/card1/usb_out_missed", "0\n");
	expect("card1, card2 and card10 with the counter: card1", 0, 12, 0);
	put("class/sound/card1/usb_in_missed", "8589934592\n");
	expect("a count past 32 bits", 0, 8589934592LL, 0);
	if (nftw(root, unlink_one, 8, FTW_DEPTH | FTW_PHYS) != 0)
		fprintf(stderr, "test_usb_missed: %s left behind\n", root);
	printf("test_usb_missed: %s\n", fails ? "FAIL" : "PASS");
	return fails ? 1 : 0;
}
