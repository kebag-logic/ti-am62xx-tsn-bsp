// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_loops_undo.c - the record of what milan-mediad -Z changed (rtc_poll.h RTC_POLL_UNDO_FILE): written as it goes,
// put back by the next milan-mediad when its owner was killed, left alone while the owner runs, and kept for a NAPI
// that cannot be changed because the port is down. The driver's flag, its map, the thread and the kernel's netlink
// answers are stand-ins.

#define _GNU_SOURCE
#include <linux/ethtool.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>

static char map_file[64], undo_file[64];
static unsigned driver_flags;
static bool flag_stuck;                 // the driver refuses to change its flags
static unsigned names_fail;             // the next calls for the flags' names that fail for want of memory
static unsigned raised, raised_unsaved; // threads raised to SCHED_FIFO, and those the record did not have by then
static bool sched_stuck;                // no thread takes another policy

static int fake_ioctl(int fd, unsigned long req, struct ifreq *ifr);
static ssize_t fake_send(int fd, const void *msg, size_t len, int flags);
static ssize_t fake_recv(int fd, void *buf, size_t size, int flags);
static int fake_setscheduler(pid_t pid, int policy, const struct sched_param *sp);
#define ioctl fake_ioctl
#define send fake_send
#define recv fake_recv
#define MAP_PARAM map_file
#define sched_setscheduler fake_setscheduler
#define if_nametoindex(name) 9u
#include "../src/rtc_poll.c"
#undef ioctl
#undef send
#undef recv
#undef sched_setscheduler
#undef if_nametoindex

#define FLAG 4u         // combined-napi's bit, as am65-cpsw's

static int fake_ioctl(int fd, unsigned long req, struct ifreq *ifr)
{
	(void)fd;
	if (req != SIOCETHTOOL || strcmp(ifr->ifr_name, "eth9") != 0) {
		return -1;
	}
	switch (*(uint32_t *)(void *)ifr->ifr_data) {
	case ETHTOOL_GSSET_INFO:
		((struct ethtool_sset_info *)(void *)ifr->ifr_data)->data[0] = FLAG + 1u;
		return 0;
	case ETHTOOL_GSTRINGS:
		if (names_fail != 0u) {
			names_fail--;
			errno = ENOMEM;
			return -1;
		}
		strcpy((char *)((struct ethtool_gstrings *)(void *)ifr->ifr_data)->data + FLAG * ETH_GSTRING_LEN, FLAG_NAME);
		return 0;
	case ETHTOOL_GPFLAGS:
		((struct ethtool_value *)(void *)ifr->ifr_data)->data = driver_flags;
		return 0;
	case ETHTOOL_SPFLAGS:
		if (flag_stuck) {
			errno = EBUSY;
			return -1;
		}
		driver_flags = ((struct ethtool_value *)(void *)ifr->ifr_data)->data;
		return 0;
	default:
		return -1;
	}
}

// the netdev family is number 99; with the port down no NAPI is found, with it up its settings are taken
#define FAMILY 99u
static struct req asked;
static bool port_down;
static unsigned send_fail;              // the next netlink requests that fail for want of buffers
static unsigned send_fail_at;           // or the one so many from now
static struct napi_was kernel_napi;

static ssize_t fake_send(int fd, const void *msg, size_t len, int flags)
{
	(void)flags;
	if (fd < 0) {
		errno = EBADF;
		return -1;
	}
	if (send_fail != 0u || (send_fail_at != 0u && --send_fail_at == 0u)) {
		send_fail -= send_fail != 0u;
		errno = ENOBUFS;
		return -1;
	}
	memcpy(&asked, msg, len);
	return (ssize_t)len;
}

static ssize_t fake_recv(int fd, void *buf, size_t size, int flags)
{
	(void)fd;
	(void)flags;
	struct req *a = buf;
	if (size < sizeof *a) {
		return -1;
	}
	if (asked.n.nlmsg_type == GENL_ID_CTRL) {
		uint16_t family = FAMILY;
		req_init(a, GENL_ID_CTRL, CTRL_CMD_NEWFAMILY, 0);
		put_attr(a, CTRL_ATTR_FAMILY_ID, &family, sizeof family);
	} else {
		struct nlmsgerr e = {.error = port_down ? -ENOENT : 0};
		if (!port_down) {
			const char *at = (const char *)&asked + NLMSG_LENGTH(GENL_HDRLEN);
			memcpy(&kernel_napi.id, at + NLA_HDRLEN, 4);
			memcpy(&kernel_napi.defer, at + NLA_ALIGN(NLA_HDRLEN + 4) + NLA_HDRLEN, 4);
			memcpy(&kernel_napi.gro, at + 2 * NLA_ALIGN(NLA_HDRLEN + 4) + NLA_HDRLEN, 8);
		}
		a->n = (struct nlmsghdr){.nlmsg_len = NLMSG_LENGTH(sizeof e), .nlmsg_type = NLMSG_ERROR};
		memcpy(NLMSG_DATA(&a->n), &e, sizeof e);
	}
	a->n.nlmsg_seq = asked.n.nlmsg_seq;
	return (ssize_t)a->n.nlmsg_len;
}

// the loops' raise needs no privilege here: it is counted, and the record read
static int fake_setscheduler(pid_t pid, int policy, const struct sched_param *sp)
{
	if (sched_stuck) {
		errno = EPERM;
		return -1;
	}
	if (policy != SCHED_FIFO) {
		return sched_setscheduler(pid, policy, sp);
	}
	char line[128], want[32];
	bool saved = false;
	FILE *f = fopen(undo_file, "r");
	snprintf(want, sizeof want, "thread %d ", (int)pid);
	while (f != NULL && fgets(line, sizeof line, f) != NULL) {
		saved = saved || strncmp(line, want, strlen(want)) == 0;
	}
	if (f != NULL) {
		fclose(f);
	}
	raised++;
	raised_unsaved += !saved;
	return 0;
}

static int failures;
#define CHECK(cond) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
		} \
	} while (0)

static void quiet(int level, const char *fmt, ...)
{
	(void)level;
	(void)fmt;
}

static pid_t child(const char *name)
{
	pid_t pid = fork();
	if (pid == 0) {
		(void)prctl(PR_SET_NAME, name);
		pause();
		_exit(0);
	}
	char comm[20];
	while (comm_of(pid, comm, sizeof comm) != 0 || strcmp(comm, name) != 0) {
		usleep(1000);
	}
	return pid;
}

static void wait_state_z(pid_t pid)
{
	char path[64], stat[256] = "";
	snprintf(path, sizeof path, "/proc/%d/stat", (int)pid);
	while (file_read(path, stat, sizeof stat) == 0 && strstr(stat, ") Z ") == NULL) {
		usleep(1000);
	}
}

static void *rest(void *arg)
{
	pause();
	return arg;
}

// one whose first thread has ended while a second one runs on: in /proc it is in state Z, as one that has ended
static pid_t child_without_first(const char *name)
{
	pid_t pid = fork();
	if (pid == 0) {
		pthread_t second;
		(void)prctl(PR_SET_NAME, name);
		if (pthread_create(&second, NULL, rest, NULL) != 0) {
			_exit(1);
		}
		(void)syscall(SYS_exit, 0);
	}
	wait_state_z(pid);
	return pid;
}

static void end(pid_t pid)
{
	(void)kill(pid, SIGKILL);
	(void)waitpid(pid, NULL, 0);
}

// a run with the loops on, as start leaves it, then killed: its record, and a new process's empty state
static void killed_run(pid_t thread)
{
	CHECK(file_write(map_file, "-1,-1,-1,2,-1,-1,-1,-1") == 0);
	driver_flags = 1u;
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	CHECK(driver_flags == (1u | 1u << FLAG));
	S.napi[S.n_napi++] = (struct napi_was){.id = 8202, .defer = 1, .gro = 12345678901ull};
	S.hk[S.n_hk++] = (struct hk){.pid = thread, .policy = SCHED_BATCH, .prio = 0, .comm = "ktimers/3"};
	undo_save();
	S.n_napi = S.n_hk = 0;
	S.map_was[0] = '\0';
	S.flag_set = S.undo = false;
}

// another process's record: its owner line alone differs
static void owned_by(pid_t owner)
{
	char text[512], *body;
	FILE *f = fopen(undo_file, "r");
	size_t n = f != NULL ? fread(text, 1, sizeof text - 1u, f) : 0u;
	CHECK(f != NULL && n > 0u);
	if (f == NULL) {
		return;
	}
	fclose(f);
	text[n] = '\0';
	body = strchr(text, '\n');
	f = fopen(undo_file, "w");
	if (body != NULL && f != NULL) {
		fprintf(f, "owner %d%s", (int)owner, body);
	}
	if (f != NULL) {
		fclose(f);
	}
}

// run(quiet) with every file descriptor of this process taken
static void without_fds(void (*run)(void (*log)(int level, const char *fmt, ...)))
{
	int fds[64], n = 0;
	struct rlimit was, few;
	CHECK(getrlimit(RLIMIT_NOFILE, &was) == 0);
	few = was;
	few.rlim_cur = 32;
	CHECK(setrlimit(RLIMIT_NOFILE, &few) == 0);
	while (n < 64 && (fds[n] = dup(0)) >= 0) {
		++n;
	}
	CHECK(errno == EMFILE);
	run(quiet);
	while (n > 0) {
		close(fds[--n]);
	}
	CHECK(setrlimit(RLIMIT_NOFILE, &was) == 0);
}

static int prepared;
static void prepare(void (*log)(int level, const char *fmt, ...))
{
	prepared = rtc_poll_socket_prepare("eth9", 3, log);
}

int main(void)
{
	char dir[] = "/tmp/test-loops-undo.XXXXXX", map[64], ifname[IFNAMSIZ];
	if (mkdtemp(dir) == NULL) {
		perror(dir);
		return 1;
	}
	snprintf(map_file, sizeof map_file, "%s/map", dir);
	snprintf(undo_file, sizeof undo_file, "%s/undo", dir);
	close(creat(map_file, 0600));
	S.undo_file = undo_file;
	pid_t thread = child("ktimers/3");

	// what is written is what is read
	killed_run(thread);
	CHECK(undo_load(ifname));
	CHECK(strcmp(ifname, "eth9") == 0 && strcmp(S.map_was, "-1,-1,-1,2,-1,-1,-1,-1") == 0 && S.flag_set);
	CHECK(S.n_napi == 1u && S.napi[0].id == 8202u && S.napi[0].defer == 1u && S.napi[0].gro == 12345678901ull);
	CHECK(S.n_hk == 1u && S.hk[0].pid == thread && S.hk[0].policy == SCHED_BATCH && S.hk[0].prio == 0 &&
	      strcmp(S.hk[0].comm, "ktimers/3") == 0);
	S.n_napi = S.n_hk = 0;
	S.map_was[0] = '\0';
	S.flag_set = false;

	// the owner still runs: nothing changes, and no loops start on what it changed
	pid_t owner = child("milan-mediad");
	owned_by(owner);
	rtc_poll_undo(quiet);
	CHECK(access(undo_file, F_OK) == 0 && driver_flags == (1u | 1u << FLAG) && sched_getscheduler(thread) == SCHED_OTHER);
	CHECK(S.n_napi == 0u && S.n_hk == 0u && !S.flag_set);
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == -EBUSY);
	rtc_poll_stop();
	CHECK(access(undo_file, F_OK) == 0 && driver_flags == (1u | 1u << FLAG) && sched_getscheduler(thread) == SCHED_OTHER);
	// the same when the start's look had no file descriptor for the record
	without_fds(rtc_poll_undo);
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == -EBUSY);
	rtc_poll_stop();
	CHECK(access(undo_file, F_OK) == 0 && driver_flags == (1u | 1u << FLAG) && sched_getscheduler(thread) == SCHED_OTHER);

	// nor when only its first thread has ended: the others may still have the loops' sockets
	end(owner);
	owner = child_without_first("milan-mediad");
	owned_by(owner);
	rtc_poll_undo(quiet);
	CHECK(access(undo_file, F_OK) == 0 && driver_flags == (1u | 1u << FLAG) && sched_getscheduler(thread) == SCHED_OTHER);

	// it was killed, its parent has not cleared it yet: the flag, the map and the thread are back, the other flags stay,
	// the record is gone
	end(owner);
	owner = child("milan-mediad");
	owned_by(owner);
	(void)kill(owner, SIGKILL);
	wait_state_z(owner);
	rtc_poll_undo(quiet);
	(void)waitpid(owner, NULL, 0);
	CHECK(driver_flags == 1u);
	CHECK(file_read(map_file, map, sizeof map) == 0 && strcmp(map, "-1,-1,-1,2,-1,-1,-1,-1") == 0);
	CHECK(sched_getscheduler(thread) == SCHED_BATCH);
	CHECK(kernel_napi.id == 8202u && kernel_napi.defer == 1u && kernel_napi.gro == 12345678901ull);
	CHECK(access(undo_file, F_OK) != 0);

	// it still runs when the next one starts, and ends before that one's loops do: its changes go back first, so the
	// loops record what was found before it, and the stop leaves that
	struct sched_param zero = {.sched_priority = 0};
	CHECK(sched_setscheduler(thread, SCHED_OTHER, &zero) == 0);
	killed_run(thread);
	owner = child("milan-mediad");
	owned_by(owner);
	memset(&kernel_napi, 0, sizeof kernel_napi);
	rtc_poll_undo(quiet);
	CHECK(driver_flags == (1u | 1u << FLAG) && kernel_napi.id == 0u);
	end(owner);
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	CHECK(strcmp(S.map_was, "-1,-1,-1,2,-1,-1,-1,-1") == 0 && sched_getscheduler(thread) == SCHED_BATCH);
	CHECK(kernel_napi.id == 8202u && kernel_napi.defer == 1u && kernel_napi.gro == 12345678901ull);
	rtc_poll_stop();
	CHECK(file_read(map_file, map, sizeof map) == 0 && strcmp(map, "-1,-1,-1,2,-1,-1,-1,-1") == 0);
	CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);

	// no file descriptor for the record at either look: not taken for none, no loops start, and it stays
	CHECK(sched_setscheduler(thread, SCHED_OTHER, &zero) == 0);
	killed_run(thread);
	owned_by(owner);
	without_fds(rtc_poll_undo);
	without_fds(prepare);
	CHECK(prepared == -EMFILE);
	CHECK(access(undo_file, F_OK) == 0 && driver_flags == (1u | 1u << FLAG) && sched_getscheduler(thread) == SCHED_OTHER);
	// one at the second look: put back, and what was found is recorded
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	CHECK(strcmp(S.map_was, "-1,-1,-1,2,-1,-1,-1,-1") == 0 && sched_getscheduler(thread) == SCHED_BATCH);
	rtc_poll_stop();
	CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);

	// killed, then the port went down: the record keeps the NAPI alone until a start finds the port up
	killed_run(thread);
	owned_by(owner);
	memset(&kernel_napi, 0, sizeof kernel_napi);
	port_down = true;
	rtc_poll_undo(quiet);
	CHECK(driver_flags == 1u && kernel_napi.id == 0u && access(undo_file, F_OK) == 0);
	// the stop at the exit comes after the one above and has no netlink socket
	rtc_poll_stop();
	CHECK(access(undo_file, F_OK) == 0 && S.n_napi == 1u);
	// so does the stop of a start that fails before it opens one
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	rtc_poll_stop();
	CHECK(driver_flags == 1u && access(undo_file, F_OK) == 0 && S.n_napi == 1u);
	// loops started in this process find the loops' own settings on it, and list what it had before them
	napi_found(8202, &(struct napi_info){.defer = DEFER_IRQS, .gro = RTC_POLL_SOCKET_HOLDOFF_NS});
	CHECK(S.n_napi == 1u && S.napi[0].defer == 1u && S.napi[0].gro == 12345678901ull);
	S.n_napi = 0;
	S.undo = false;
	port_down = false;
	rtc_poll_undo(quiet);
	CHECK(driver_flags == 1u && kernel_napi.id == 8202u && kernel_napi.defer == 1u && access(undo_file, F_OK) != 0);

	// its pid is another program's by now, and the thread's too: the flag goes, the other program keeps its policy
	CHECK(sched_setscheduler(thread, SCHED_OTHER, &zero) == 0);
	killed_run(getpid());
	owned_by(thread);
	rtc_poll_undo(quiet);
	CHECK(driver_flags == 1u && sched_getscheduler(0) == SCHED_OTHER && access(undo_file, F_OK) != 0);

	// a stop puts back and removes its own record; without one, undo does nothing
	killed_run(thread);
	S.undo = S.flag_set = true;
	rtc_poll_stop();
	CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);
	driver_flags = 1u | 1u << FLAG;
	rtc_poll_undo(quiet);
	CHECK(driver_flags == (1u | 1u << FLAG));

	// a housekeeping thread is recorded before it is raised; hk_back puts its policy back
	S.sockets = S.undo = true;
	S.cfg.tx_cpu = 3;
	S.cfg.rx_cpu = 2;
	S.hk_prio = 71;
	CHECK(hk_raise() == 0);
	CHECK(raised != 0u && raised_unsaved == 0u && S.n_hk == raised);
	CHECK(!hk_back() && S.n_hk == 0u);
	// one that cannot be recorded is not raised, and the start hears of it
	raised = 0;
	S.undo_file = "/nonexistent/undo";
	CHECK(hk_raise() != 0 && raised == 0u && S.n_hk == 0u);
	S.undo_file = undo_file;
	S.sockets = false;
	(void)unlink(undo_file);

	// no record, no change: the loops are refused
	S.undo = false;
	S.undo_file = "/nonexistent/undo";
	driver_flags = 1u;
	CHECK(file_write(map_file, "-1,-1,-1,-1,-1,-1,-1,-1") == 0);
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) != 0);
	CHECK(driver_flags == 1u && file_read(map_file, map, sizeof map) == 0 && strcmp(map, "-1,-1,-1,-1,-1,-1,-1,-1") == 0);
	S.undo_file = undo_file;

	// a flag the driver does not clear stays on the record, and the next start clears it
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	flag_stuck = true;
	rtc_poll_stop();
	CHECK(driver_flags == (1u | 1u << FLAG) && access(undo_file, F_OK) == 0);
	flag_stuck = false;
	rtc_poll_undo(quiet);
	CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);

	// the flag's name cannot be read when the loops start: the stop still clears the flag that was set
	CHECK(rtc_poll_socket_prepare("eth9", 3, quiet) == 0);
	CHECK(driver_flags == (1u | 1u << FLAG));
	struct rtc_poll_cfg cfg = {.ifname = "eth9", .cpu = -1, .xsk_tx = 3, .xsk_rx = 2, .log = quiet, .sockets = true,
				   .tx_cpu = 3, .rx_cpu = 2, .loop_prio = 70};
	names_fail = 1;
	CHECK(rtc_poll_start(&cfg) != 0);       // no loop threads here
	names_fail = 0;
	// the loops' sockets are bound by then: nothing goes back until the loops have stopped
	CHECK(driver_flags == (1u | 1u << FLAG) && access(undo_file, F_OK) == 0);
	rtc_poll_stop();
	CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);

	// one call that fails while a killed run's changes go back leaves its part on the record, for the next start
	driver_flags = 1u;
	(void)unlink(undo_file);
	CHECK(truncate(map_file, 0) == 0);      // a map written here before was longer
	for (unsigned what = 0; what < 5u; ++what) {
		S.n_napi = S.n_hk = 0;
		S.map_was[0] = '\0';
		CHECK(sched_setscheduler(thread, SCHED_OTHER, &zero) == 0);
		killed_run(thread);
		owned_by(owner);
		memset(&kernel_napi, 0, sizeof kernel_napi);
		names_fail = what == 0u;
		send_fail = what == 1u;                 // the family's number
		sched_stuck = what == 3u;
		if (what == 4u) {
			CHECK(chmod(map_file, 0400) == 0);
		}
		if (what == 2u) {
			send_fail_at = 2;               // the NAPI's settings
		}
		rtc_poll_undo(quiet);
		CHECK(access(undo_file, F_OK) == 0);
		CHECK((driver_flags == 1u) == (what != 0u));
		names_fail = send_fail = send_fail_at = 0;
		sched_stuck = false;
		(void)chmod(map_file, 0600);
		// the next start is another process
		S.n_napi = S.n_hk = 0;
		S.map_was[0] = '\0';
		rtc_poll_undo(quiet);
		CHECK(driver_flags == 1u && access(undo_file, F_OK) != 0);
		CHECK(kernel_napi.id == 8202u && kernel_napi.defer == 1u && kernel_napi.gro == 12345678901ull);
		CHECK(sched_getscheduler(thread) == SCHED_BATCH);
		CHECK(file_read(map_file, map, sizeof map) == 0 && strcmp(map, "-1,-1,-1,2,-1,-1,-1,-1") == 0);
	}

	// NAPIs with new IDs at each open: the list stays within its size, the latest on it
	for (uint32_t id = 1; id <= 3u * MAX_IDS; ++id) {
		napi_found(id, &(struct napi_info){.defer = 0, .gro = 0});
	}
	CHECK(S.n_napi == MAX_IDS && S.napi[0].id == 2u * MAX_IDS + 1u && S.napi[MAX_IDS - 1].id == 3u * MAX_IDS);

	end(thread);
	(void)unlink(map_file);
	(void)rmdir(dir);
	printf("%s: the record of the loops' changes\n", failures ? "FAIL" : "PASS");
	return failures ? 1 : 0;
}
