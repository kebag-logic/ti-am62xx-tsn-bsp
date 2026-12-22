// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
#define _GNU_SOURCE
#include "model_update.h"
#include "nvm_klj2.h"
#include <ctype.h>
#include <errno.h>
#include <dirent.h>
#include <fcntl.h>
#include <inttypes.h>
#include <libgen.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#define PATH_BYTES 4096u

static void report(const struct model_update_target *t, const char *fmt, ...)
{
	char text[512];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(text, sizeof text, fmt, ap);
	va_end(ap);
	t->log(text);
}

// A file is published without replacing an existing path: written beside,
// synced, linked into place, then the directory synced.
static int publish(const char *path, const uint8_t *p, size_t n, int dir)
{
	char part[PATH_BYTES];
	if (snprintf(part,sizeof part,"%s.new",path) >= (int)sizeof part) return -ENAMETOOLONG;
	int fd = open(part,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC|O_NOFOLLOW,0600);
	if (fd < 0) return -errno;
	int rc = 0;
	for (size_t done=0; done<n;) {
		ssize_t w = write(fd,p+done,n-done);
		if (w < 0 && errno == EINTR) continue;
		if (w <= 0) { rc = w < 0 ? -errno : -EIO; break; }
		done += (size_t)w;
	}
	if (rc == 0 && fsync(fd) != 0) rc = -errno;
	close(fd);
	if (rc == 0 && link(part,path) != 0) rc = -errno;
	if (unlink(part) != 0 && rc == 0) rc = -errno;
	if (fsync(dir) != 0 && rc == 0) rc = -errno;
	return rc;
}

// A provisioned board's fixed journal-soc-<id>.bin, of which milan-bridge.sh
// gives each model its own journal-soc-<id>-<model>.bin: its path, if journal
// is such a name
static bool fixed_name(const char *journal, uint64_t model, char *fixed, size_t size)
{
	const char *base = strrchr(journal,'/');
	base = base != NULL ? base+1 : journal;
	char suffix[32];
	snprintf(suffix,sizeof suffix,"-%" PRIX64 ".bin",model);
	size_t n = strlen(base), k = strlen(suffix);
	if (strncmp(base,"journal-soc-",12) != 0 || n <= 12+k || strcmp(base+n-k,suffix) != 0) return false;
	size_t keep = strlen(journal)-k;
	if (keep+4 >= size) return false;
	memcpy(fixed,journal,keep);
	strcpy(fixed+keep,".bin");
	return true;
}

// Whether path is a journal that holds nothing: a regular file of a whole
// journal, every byte erased, as keep_previous creates. Anything else, a file
// that cannot be read in full included, may hold settings: false.
static bool blank_journal(const char *path)
{
	// O_NONBLOCK: a FIFO in its place must not hold up the boot
	int fd = open(path,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
	if (fd < 0) return false;
	struct stat st;
	uint8_t *image = malloc(NVM_JOURNAL_SIZE);
	bool blank = image != NULL && fstat(fd,&st) == 0 && S_ISREG(st.st_mode) && st.st_size == NVM_JOURNAL_SIZE &&
		     pread(fd,image,NVM_JOURNAL_SIZE,0) == (ssize_t)NVM_JOURNAL_SIZE &&
		     nvm_all_erased(image,NVM_JOURNAL_SIZE);
	free(image);
	close(fd);
	return blank;
}

// Whether another model's journal is beside this one: a journal-<model>.bin
// of any other model (the 24-channel models and the 32-channel ones this one
// replaces: the loopback's clusters, then one stream port each way, changed
// the model each time), on a
// provisioned board a journal-soc-<id>-<model>.bin of another model or the
// fixed journal-soc-<id>.bin, whatever any of them holds, unless it is blank
// (blank_journal: it holds no settings, and keep_previous may have made it).
// Their settings are not carried: this model starts on its defaults in its own
// journal. Each is named once, at the warning level, and never written, so a
// fallback to the image that wrote it finds it as it was. A directory that
// cannot be read is named too.
static void other_model_journals(const char *parent, const char *journal, uint64_t model,
				 const struct model_update_target *t)
{
	char fixed[PATH_BYTES], stem[PATH_BYTES] = "journal-";
	const bool provisioned = fixed_name(journal,model,fixed,sizeof fixed);
	if (provisioned) {
		// "journal-soc-<id>-", which another model's journal of this board begins with
		const char *base = strrchr(fixed,'/');
		base = base != NULL ? base+1 : fixed;
		snprintf(stem,sizeof stem,"%.*s-",(int)(strlen(base)-4),base);
	}
	DIR *d = opendir(parent);
	if (d == NULL) {
		report(t,"saved state: %s cannot be read (%s): this model starts on its defaults",parent,strerror(errno));
		return;
	}
	for (;;) {
		errno = 0;
		struct dirent *entry = readdir(d);
		if (entry == NULL) {
			if (errno != 0) {
				report(t,"saved state: %s cannot be read (%s): this model starts on its defaults",parent,
				       strerror(errno));
			}
			break;
		}
		const char *name = entry->d_name;
		const char *digits = NULL;
		if (strncmp(name,"journal-",8) == 0 && isxdigit((unsigned char)name[8])) digits = name+8;
		else if (provisioned && strncmp(name,stem,strlen(stem)) == 0) digits = name+strlen(stem);
		if (digits == NULL || !isxdigit((unsigned char)digits[0])) continue;
		char *end;
		errno = 0;
		uint64_t id = strtoull(digits,&end,16);
		if (errno != 0 || end == digits || strcmp(end,".bin") != 0 || id == model) continue;
		char path[PATH_BYTES];
		if (snprintf(path,sizeof path,"%s/%s",parent,name) < (int)sizeof path && blank_journal(path)) continue;
		report(t,"saved state: %s/%s is model %016" PRIx64 "'s journal, whose settings this model does not carry: "
		       "it starts on its defaults, and leaves that file as it is",parent,name,id);
	}
	closedir(d);
	struct stat st;
	if (provisioned && (lstat(fixed,&st) == 0 || errno != ENOENT) && !blank_journal(fixed)) {
		report(t,"saved state: %s is an earlier image's journal, whose settings this model does not carry: "
		       "it starts on its defaults, and leaves that file as it is",fixed);
	}
}

// The models each one replaces on its board, whose images the other slot may
// hold: the images before this one (one port each way: the three before it;
// four: the two before it). The older one
// imports when its own journal is absent, and refuses to start beside a
// journal of a model it does not know, as this one would be; the newer one
// starts on its defaults then, after a warning. On a provisioned board the
// older one keeps every model's journal under the fixed name (fixed), the
// newer one under journal-soc-<id>-<its model>.bin.
static const struct { uint64_t model, previous; bool fixed; } replaces[] = {
	{UINT64_C(0x024B4C4250420205), UINT64_C(0x024B4C4250420204), false},
	{UINT64_C(0x024B4C4250420205), UINT64_C(0x024B4C4250420203), false},
	{UINT64_C(0x024B4C4250420205), UINT64_C(0x024B4C4250420202), true},
	{UINT64_C(0x024B4C534B000105), UINT64_C(0x024B4C534B000104), false},
	{UINT64_C(0x024B4C534B000105), UINT64_C(0x024B4C534B000103), false},
	{UINT64_C(0x024B4C534B000105), UINT64_C(0x024B4C534B000102), true},
	{UINT64_C(0x024B4C4250420204), UINT64_C(0x024B4C4250420203), false},
	{UINT64_C(0x024B4C4250420204), UINT64_C(0x024B4C4250420202), true},
	{UINT64_C(0x024B4C534B000104), UINT64_C(0x024B4C534B000103), false},
	{UINT64_C(0x024B4C534B000104), UINT64_C(0x024B4C534B000102), true},
};

// The journal the image of model previous opens on this board, beside this
// model's: journal-<previous>.bin, or on a provisioned board the fixed name
// (fixed) or journal-soc-<id>-<previous>.bin.
static bool previous_journal(const char *journal, uint64_t model, uint64_t previous, bool fixed, char *path,
			     size_t size)
{
	char directory[PATH_BYTES], name[PATH_BYTES];
	if (strlen(journal) >= sizeof directory) return false;
	if (fixed_name(journal,model,name,sizeof name)) {
		if (fixed) return snprintf(path,size,"%s",name) < (int)size;
		return snprintf(path,size,"%.*s-%" PRIX64 ".bin",(int)(strlen(name)-4),name,previous) < (int)size;
	}
	strcpy(directory,journal);
	return snprintf(path,size,"%s/journal-%" PRIX64 ".bin",dirname(directory),previous) < (int)size;
}

// Beside this model's journal, each previous image's must exist: an erased
// one, a blank state, where there is none, so a fallback to that image finds
// its own journal and never scans. Checked at every boot, also for a board
// whose journal an earlier image of this model made. An existing one is never
// touched. A failure is logged only: this model starts all the same.
static void keep_previous(const char *journal, uint64_t model, const struct model_update_target *t)
{
	for (size_t i=0; i<sizeof replaces/sizeof replaces[0]; ++i) {
		if (replaces[i].model != model) continue;
		char directory[PATH_BYTES], path[PATH_BYTES];
		struct stat st;
		if (!previous_journal(journal,model,replaces[i].previous,replaces[i].fixed,path,sizeof path)) continue;
		strcpy(directory,journal);
		const char *parent = dirname(directory);
		if (lstat(path,&st) == 0 || errno != ENOENT) continue;
		int dir = open(parent,O_RDONLY|O_DIRECTORY|O_CLOEXEC);
		int rc = dir < 0 ? -errno : 0;
		uint8_t *blank = rc == 0 ? malloc(NVM_JOURNAL_SIZE) : NULL;
		if (rc == 0 && blank == NULL) rc = -ENOMEM;
		if (rc == 0) {
			memset(blank,NVM_ERASED,NVM_JOURNAL_SIZE);
			rc = publish(path,blank,NVM_JOURNAL_SIZE,dir);
		}
		free(blank);
		if (dir >= 0) close(dir);
		if (t == NULL || rc == -EEXIST) continue;
		if (rc == 0) report(t,"saved state: %s created blank, for a fallback to model %016" PRIx64 "'s image",path,
				    replaces[i].previous);
		else report(t,"saved state: %s: %s; a fallback to model %016" PRIx64 "'s image may not start",path,
			    strerror(-rc),replaces[i].previous);
	}
}

int model_update_import(const char *journal, uint64_t model, const struct model_update_target *t)
{
	if (journal == NULL) return 0;
	struct stat st;
	if (lstat(journal,&st) == 0) {
		keep_previous(journal,model,t);
		return 0;
	}
	if (errno != ENOENT) return -errno;
	if (t == NULL || t->log == NULL || model != NVM_MODEL_ID) return -EINVAL;
	char directory[PATH_BYTES];
	if (strlen(journal) >= sizeof directory) return -ENAMETOOLONG;
	strcpy(directory,journal);
	char *parent = dirname(directory);
	int dir = open(parent,O_RDONLY|O_DIRECTORY|O_CLOEXEC);
	if (dir < 0) return -errno;
	// the directory lock: one milan-ctrld at a time, and one that made the
	// journal meanwhile has looked already
	int rc = flock(dir,LOCK_EX) != 0 ? -errno : 0;
	if (rc == 0 && lstat(journal,&st) == 0) goto done;
	if (rc == 0 && errno != ENOENT) rc=-errno;
	if (rc == 0) {
		// every other model's journal named, looked for before keep_previous
		// adds the previous images' blank ones
		other_model_journals(parent,journal,model,t);
		keep_previous(journal,model,t);
	}
done:
	close(dir);
	return rc;
}

