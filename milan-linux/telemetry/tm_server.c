// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_server.c - see tm_server.h.
//
// A connection moves through the table as:
//   READING   -> its request comes whole -> WAITING, or REFUSING at once
//   WAITING   -> its turn, the page ready -> SENDING
//   SENDING   -> every byte handed to the kernel, then FIN -> DRAINING
//   DRAINING  -> the kernel's send queue is empty: the client has it all -> closed
//   REFUSING  -> the refusal handed to the kernel, then FIN -> closed
// A deadline ends each state but WAITING: READING after 2 s, SENDING and
// DRAINING after the paced time + 1 s (reset), REFUSING after 1 s. A
// client that leaves is seen by poll in every state, and its slot freed.
//
// Each turn of the loop, in this order:
//   over the CPU budget? -> a look at the reading clients, the deadlines
//                           that do not wait on the exporter, then sleep
//                           until the budget or such a deadline
//   a look at the reading clients -> deadlines -> the last poll's events
//   -> usb0 -> start answers (build) -> send what the pacers allow
//   ppoll until the next deadline, pacer time or event
// So the budget is looked at before anything is read after a wake-up. A
// look at the reading clients comes first then, before any build: a request
// whole by then leaves READING, however late the wake-up; one still in part
// past its deadline is closed and counted at that look, by the time the
// look is made at. It is a reading client's only read in the turn: the
// poll's events serve the other states, and bytes that come after the look
// wait for the next one. Then the deadlines, so a late wake-up never lets a
// late send through.
//
// During a CPU pause the exporter reads and sends nothing. A reading client
// keeps its deadline until its request is whole, in its buffer and the
// kernel's queue together: a silent one, or one that sent part of a request,
// has its own 2 s to finish, and is closed at the first look after them. A
// request whole when the loop looks waits for the pause's end, however late
// the look: telemetry served late does no harm. A look in a pause takes
// nothing: it peeks, and what it saw whole stays so until the resume reads
// it. A draining answer, which the kernel sends, keeps its deadline too.
// The others wait on the exporter: their deadlines move by the pause when
// it ends. Connections that arrive meanwhile wait in the kernel's backlog;
// their 2 s start when they are taken.

#define _GNU_SOURCE
#include "tm_server.h"

#include <errno.h>
#include <linux/sockios.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

#include "tm_budget.h"
#include "tm_limit.h"
#include "tm_log.h"
#include "tm_pace.h"
#include "tm_page.h"
#include "tm_request.h"
#include "tm_time.h"

#define MS_NS 1000000LL
#define DRAIN_CHECK_NS (5 * MS_NS)              // the shortest wait between looks at a draining answer
#define LISTEN_PAUSE_NS (100 * MS_NS)           // no accept for this long after it ran out of memory or files
#define CPU_RESUME_NS MS_NS                     // a CPU pause lasts until this much CPU is earned
#define REFUSAL_MAX 192u

enum conn_state { CONN_FREE, CONN_READING, CONN_WAITING, CONN_SENDING, CONN_DRAINING, CONN_REFUSING };

struct conn {
	enum conn_state state;
	int fd;
	unsigned gen;                   // which connection of this slot: poll's results name it
	bool kernel_full;               // the last send was short: wait for POLLOUT
	bool hung_up;                   // DRAINING: POLLHUP seen; out of the poll set, or it would spin
	bool whole;                     // READING: its request seen whole in a CPU pause, for the resume to read
	int64_t deadline_ns;            // the end of the state (none for WAITING)
	int64_t ready_ns;               // WAITING: when its request came whole; answers go in that order
	uint64_t arrival;               // the order connections were taken in: a tie of ready_ns goes to the earlier
	int64_t check_ns;               // DRAINING: when to look at the send queue again
	size_t req_len;
	char req[TM_REQUEST_MAX];
	size_t out_len, out_at;         // REFUSING: the refusal, and how much of it is out
	char out[REFUSAL_MAX];
};

// The one answer in flight: the head and tail are its own, the body is the
// current page, which is not rebuilt while it is sent.
struct answer {
	struct conn *conn;              // NULL: none in flight
	char head[192];
	char tail[TM_TAIL_MAX_BYTES];
	struct iovec iov[3];
	unsigned iov_at;                // the first part not yet wholly sent
	size_t left;                    // bytes not yet handed to the kernel
};

struct server {
	const struct tm_server_config *cfg;
	const sigset_t *wake_mask;      // the mask ppoll waits with: SIGTERM and SIGINT let in
	struct tm_listen listen;
	struct conn conns[TM_CONN_TABLE];
	struct answer answer;
	struct tm_limiter limiter;
	struct tm_pace answer_pace, refusal_pace;
	struct tm_budget budget;        // the process's CPU, and its pauses
	struct tm_state state;
	struct tm_body pages[2];        // a build fills the one not current
	unsigned current;
	struct tm_tail counts;          // what the next tail reports, but its age
	int64_t next_refresh_ns;
	int64_t next_beat_ns;           // INT64_MAX without beats
	int64_t listen_paused_until_ns;
	unsigned accepts_left;          // of TM_ACCEPTS_PER_TURN, for all listeners together
	unsigned listen_first;          // the listener polled first, in turn, so none waits behind another
	uint64_t arrivals;              // connections taken so far: the next one's arrival
#ifdef TM_HOST_TEST
	int64_t cpu_charged_ns;         // CPU the host test made up (-C), counted against the budget
#endif
};

static char page_buf[2][TM_BODY_MAX_BYTES];
static struct server S;

static int64_t sooner(int64_t a, int64_t b)
{
	return a < b ? a : b;
}

// The process's CPU so far, as its budget counts it: the kernel's figure,
// and in the host test build what -C made up.
static int64_t process_cpu_ns(void)
{
#ifdef TM_HOST_TEST
	return tm_cpu_ns() + S.cpu_charged_ns;
#else
	return tm_cpu_ns();
#endif
}

// The host test's way to put the CPU budget in debt at a known moment: a 404
// counts -C more CPU. Nothing in the board's build.
static void charge_test_cpu(void)
{
#ifdef TM_HOST_TEST
	S.cpu_charged_ns += S.cfg->cpu_charge_ns;
#endif
}

// ---- closing --------------------------------------------------------------------------------

static void conn_close(struct conn *c)
{
	if (c->fd >= 0) {
		close(c->fd);
	}
	c->fd = -1;
	c->state = CONN_FREE;
	if (S.answer.conn == c) {
		S.answer.conn = NULL;
	}
}

// RST instead of FIN: the client learns at once that the answer is cut.
static void conn_reset(struct conn *c)
{
	struct linger hard = {.l_onoff = 1, .l_linger = 0};
	(void)setsockopt(c->fd, SOL_SOCKET, SO_LINGER, &hard, sizeof hard);
	conn_close(c);
}

static void conn_gone(struct conn *c)
{
	++S.counts.rejected[TM_REJ_GONE];
	conn_close(c);
}

// ---- refusing -------------------------------------------------------------------------------

static const char *status_text(int status)
{
	switch (status) {
	case 400: return "Bad Request";
	case 401: return "Unauthorized";
	case 404: return "Not Found";
	case 405: return "Method Not Allowed";
	case 429: return "Too Many Requests";
	default: return "Service Unavailable";
	}
}

// Close after a refusal. Bytes of the client's still unread would make the
// close an RST, which may reach the client before it has read the refusal:
// FIN first, then what is waiting is read and dropped.
static void close_refused(struct conn *c)
{
	char sink[512];
	shutdown(c->fd, SHUT_WR);
	int reads = 0;
	while (reads++ < 8 && recv(c->fd, sink, sizeof sink, MSG_DONTWAIT) > 0) {
		// a request is at most 1 kB: a few reads empty what is queued
	}
	conn_close(c);
}

// Hand the kernel what the refusals' pacer allows of it; closed once all out.
static void push_refusal(struct conn *c, int64_t now)
{
	size_t left = c->out_len - c->out_at;
	if (c->kernel_full || tm_pace_allowed(&S.refusal_pace, now) < left) {
		return;                 // a refusal goes out whole: it is smaller than the burst
	}
	ssize_t n = send(c->fd, c->out + c->out_at, left, MSG_DONTWAIT | MSG_NOSIGNAL);
	if (n < 0) {
		if (errno == EAGAIN || errno == EINTR) {
			c->kernel_full = errno == EAGAIN;
		} else {
			conn_close(c);  // the client went away; the refusal is counted already
		}
		return;
	}
	tm_pace_spend(&S.refusal_pace, now, (uint64_t)n);
	c->out_at += (size_t)n;
	if (c->out_at < c->out_len) {
		c->kernel_full = true;
		return;
	}
	close_refused(c);
}

// A refusal has no body. It is sent from the connection's own buffer,
// outside the answer slot, under the refusals' own share of the pacing.
static void refuse(struct conn *c, int status, enum tm_reject why, int64_t now)
{
	const char *extra = status == 401 ? "WWW-Authenticate: Bearer\r\n" : status == 405 ? "Allow: GET\r\n" : "";
	int n = snprintf(c->out, sizeof c->out, "HTTP/1.0 %d %s\r\nContent-Length: 0\r\nConnection: close\r\n%s\r\n",
			 status, status_text(status), extra);
	++S.counts.rejected[why];
	if (S.answer.conn == c) {
		S.answer.conn = NULL;
	}
	c->state = CONN_REFUSING;
	c->out_len = (size_t)n;
	c->out_at = 0;
	c->kernel_full = false;
	c->deadline_ns = now + TM_REFUSAL_NS;
	push_refusal(c, now);
}

// ---- accepting and reading ------------------------------------------------------------------

static unsigned conns_in(void)
{
	unsigned n = 0;
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		n += S.conns[k].state != CONN_FREE && S.conns[k].state != CONN_REFUSING;
	}
	return n;
}

static struct conn *free_conn(void)
{
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		if (S.conns[k].state == CONN_FREE) {
			return &S.conns[k];
		}
	}
	return NULL;
}

static void take_conn(int fd, int64_t now)
{
	struct conn *c = free_conn();
	if (c == NULL) {
		++S.counts.rejected[TM_REJ_FULL];       // not even a spare slot: closed with no word
		close(fd);
		return;
	}
	// the kernel's own pacing as a second bound; the pacers above are the first
	unsigned rate = TM_PACE_BYTES_PER_S;
	(void)setsockopt(fd, SOL_SOCKET, SO_MAX_PACING_RATE, &rate, sizeof rate);
	unsigned gen = c->gen + 1u;
	*c = (struct conn){.state = CONN_READING, .fd = fd, .gen = gen, .deadline_ns = now + TM_REQUEST_NS,
	                   .arrival = S.arrivals++};
	if (conns_in() > TM_CONN_SLOTS) {
		refuse(c, 503, TM_REJ_FULL, now);       // a ninth connection: refused from a spare slot
	}
}

// A few connections a turn, all listeners together, then back to the ones
// in the table: arrivals cannot starve them, and the rest wait in the
// kernel's backlog.
static void accept_some(int listener, int64_t now)
{
	while (S.accepts_left > 0) {
		--S.accepts_left;
		int fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
		if (fd >= 0) {
			take_conn(fd, now);
			continue;
		}
		if (errno == ECONNABORTED || errno == EINTR || errno == EPROTO) {
			continue;       // that one left before it was taken
		}
		if (errno != EAGAIN && errno != EWOULDBLOCK) {
			// out of memory or files: the listener stays readable, so poll
			// would return at once; leave it alone for a while instead
			S.listen_paused_until_ns = now + LISTEN_PAUSE_NS;
			++S.counts.accept_pauses;
		}
		return;
	}
}

// A whole request: refused at once, or queued for its answer. A request the
// limiter would refuse is refused now, not after waiting its turn.
static void on_request(struct conn *c, int64_t now)
{
	switch (tm_request_parse(c->req, c->req_len, S.cfg->token)) {
	case TM_REQ_INCOMPLETE:
		if (c->req_len == sizeof c->req) {
			refuse(c, 400, TM_REJ_TOO_LONG, now);
		}
		return;
	case TM_REQ_BAD: refuse(c, 400, TM_REJ_BAD, now); return;
	case TM_REQ_AUTH: refuse(c, 401, TM_REJ_AUTH, now); return;
	case TM_REQ_METHOD: refuse(c, 405, TM_REJ_METHOD, now); return;
	case TM_REQ_NOT_FOUND:
		charge_test_cpu();
		refuse(c, 404, TM_REJ_NOT_FOUND, now);
		return;
	case TM_REQ_METRICS: break;
	}
	if (tm_limit_choose(&S.limiter, now) == TM_REFUSE) {
		refuse(c, 429, TM_REJ_LIMITED, now);
		return;
	}
	c->state = CONN_WAITING;
	c->ready_ns = now;
}

static void read_request(struct conn *c, int64_t now)
{
	ssize_t n = recv(c->fd, c->req + c->req_len, sizeof c->req - c->req_len, MSG_DONTWAIT);
	if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) {
		conn_close(c);                  // the client went away before asking
		return;
	}
	if (n > 0) {
		c->req_len += (size_t)n;
		on_request(c, now);
	}
}

// ---- building and answering -----------------------------------------------------------------

// Build into the page that is not current, and make it current if whole.
// Called only while no answer is in flight, so no answer's body changes.
static bool build_page(int64_t start)
{
	unsigned next = S.current ^ 1u;
	int64_t cpu = tm_cpu_ns();
	bool ok = tm_page_build(&S.pages[next], &S.state, &S.cfg->page);
#ifdef TM_HOST_TEST
	if (S.cfg->build_delay_ns > 0) {        // a slow build, for the host test
		struct timespec ts = {S.cfg->build_delay_ns / 1000000000LL, S.cfg->build_delay_ns % 1000000000LL};
		nanosleep(&ts, NULL);
	}
#endif
	int64_t end = tm_mono_ns();
	tm_limit_built(&S.limiter, start, end, tm_cpu_ns() - cpu, ok);
	S.state.last_build_ns = end - start;
	if (ok) {
		S.current = next;
	}
	return ok;
}

// Move past n bytes sent: the parts wholly sent, then into the next one.
static void advance(struct answer *a, size_t n)
{
	a->left -= n;
	while (a->iov_at < 3) {
		struct iovec *v = &a->iov[a->iov_at];
		if (n < v->iov_len) {
			v->iov_base = (char *)v->iov_base + n;
			v->iov_len -= n;
			return;
		}
		n -= v->iov_len;
		v->iov_len = 0;
		++a->iov_at;
	}
}

// The parts not yet sent, cut to at most max bytes, into out.
static unsigned next_parts(const struct answer *a, size_t max, struct iovec *out)
{
	unsigned n = 0;
	for (unsigned k = a->iov_at; k < 3 && max > 0; ++k) {
		size_t len = a->iov[k].iov_len < max ? a->iov[k].iov_len : max;
		out[n++] = (struct iovec){a->iov[k].iov_base, len};
		max -= len;
	}
	return n;
}

// What may go now: a chunk at least, or what is left if less, so a pacer
// that has earned a few bytes does not wake the loop for each of them.
static size_t answer_chunk(const struct answer *a)
{
	return a->left < TM_PACE_CHUNK ? a->left : TM_PACE_CHUNK;
}

// Hand the kernel what the answers' pacer allows. Once everything is in,
// FIN follows the last byte, and the answer drains: done when the client has
// acknowledged it.
static void push_answer(int64_t now)
{
	struct answer *a = &S.answer;
	struct conn *c = a->conn;
	while (a->left > 0 && !c->kernel_full) {
		uint64_t allowed = tm_pace_allowed(&S.answer_pace, now);
		if (allowed < answer_chunk(a)) {
			return;         // the loop wakes when the pacer has earned a chunk
		}
		struct iovec parts[3];
		struct msghdr msg = {.msg_iov = parts, .msg_iovlen = next_parts(a, (size_t)allowed, parts)};
		size_t asked = 0;
		for (unsigned k = 0; k < msg.msg_iovlen; ++k) {
			asked += parts[k].iov_len;
		}
		ssize_t n = sendmsg(c->fd, &msg, MSG_DONTWAIT | MSG_NOSIGNAL);
		if (n < 0) {
			if (errno == EAGAIN) {
				c->kernel_full = true;
			} else if (errno != EINTR) {
				conn_gone(c);   // the client went away
				return;
			}
			continue;
		}
		tm_pace_spend(&S.answer_pace, now, (uint64_t)n);
		advance(a, (size_t)n);
		c->kernel_full = (size_t)n < asked;
	}
	if (a->left == 0) {
		shutdown(c->fd, SHUT_WR);
		c->state = CONN_DRAINING;
		c->check_ns = now;
	}
}

static void begin_answer(struct conn *c, int64_t now)
{
	struct answer *a = &S.answer;
	const struct tm_body *page = &S.pages[S.current];
	// the tail counts this answer among the answers
	struct tm_tail counts = S.counts;
	++counts.answers;
	counts.age_ns = now - S.limiter.page_ns;
	size_t tail = tm_page_tail(a->tail, sizeof a->tail, &counts);
	if (tail == 0u) {
		refuse(c, 503, TM_REJ_BUILD, now);
		return;
	}
	++S.counts.answers;
	size_t total = page->len + tail;
	S.state.last_answer_bytes = total;
	int head = snprintf(a->head, sizeof a->head,
			    "HTTP/1.0 200 OK\r\nContent-Type: text/plain; version=0.0.4; charset=utf-8\r\n"
			    "Content-Length: %zu\r\nConnection: close\r\n\r\n",
			    total);
	a->conn = c;
	a->iov[0] = (struct iovec){a->head, (size_t)head};
	a->iov[1] = (struct iovec){page->buf, page->len};
	a->iov[2] = (struct iovec){a->tail, tail};
	a->iov_at = 0;
	a->left = (size_t)head + total;
	// its paced time, from a pacer that may have spent its burst already,
	// plus a second for the client to take it
	c->state = CONN_SENDING;
	c->kernel_full = false;
	c->deadline_ns = now + S.answer_pace.burst_ns + tm_pace_ns(&S.answer_pace, a->left) + TM_ANSWER_GRACE_NS;
	push_answer(now);
}

// True when a waits ahead of b. The requests one turn reads share its time,
// and the turn reads them in slot order, not in the order they came: a slot
// freed between two arrivals goes to the later one. So a tie goes to the
// connection taken first.
static bool ahead_of(const struct conn *a, const struct conn *b)
{
	return a->ready_ns != b->ready_ns ? a->ready_ns < b->ready_ns : a->arrival < b->arrival;
}

static struct conn *oldest_waiting(void)
{
	struct conn *best = NULL;
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state == CONN_WAITING && (best == NULL || ahead_of(c, best))) {
			best = c;
		}
	}
	return best;
}

// While the answer slot is free, give it to the oldest waiting request. The
// clock is read again after a build: the answer's time starts when its page
// is ready, and the page's age is told from then.
static void start_answers(int64_t now)
{
	struct conn *c;
	while (S.answer.conn == NULL && (c = oldest_waiting()) != NULL) {
		switch (tm_limit_choose(&S.limiter, now)) {
		case TM_REFUSE:
			refuse(c, 429, TM_REJ_LIMITED, now);
			break;
		case TM_BUILD:
			if (!build_page(now)) {
				refuse(c, 503, TM_REJ_BUILD, tm_mono_ns());     // never a partial page
				break;
			}
			now = tm_mono_ns();
			begin_answer(c, now);
			break;
		case TM_SERVE_LAST:
			begin_answer(c, now);
			break;
		}
	}
}

// ---- draining -------------------------------------------------------------------------------

enum drain { DRAIN_PENDING, DRAIN_DONE, DRAIN_GONE };

// The kernel's send queue holds the bytes not yet acknowledged, FIN
// included. It never empties for a client that has gone: its reset, or the
// kernel's retries given up, leave the TCP state CLOSE with bytes queued.
// SO_ERROR decides nothing: it also holds soft errors, ICMP ones that the
// connection retries past.
// The socket is read before its queue: CLOSE is final, so a queue read
// after it is final too. The other way round, a clean client's last ACK and
// FIN can land between the two reads: a full queue, then CLOSE, a clean
// close counted as gone.
static bool socket_closed(int fd)
{
	struct tcp_info ti;
	socklen_t len = sizeof ti;
	return getsockopt(fd, IPPROTO_TCP, TCP_INFO, &ti, &len) == 0 && ti.tcpi_state == TCP_CLOSE;
}

static enum drain drain_state(const struct conn *c, int *queued)
{
	bool closed = socket_closed(c->fd);
	*queued = 0;
	if (ioctl(c->fd, SIOCOUTQ, queued) == 0 && *queued == 0) {
		return DRAIN_DONE;
	}
	return closed ? DRAIN_GONE : DRAIN_PENDING;
}

// Look at a draining answer, then again after the time its queue takes at
// the paced rate, 5 ms at least: not 200 times a second for a slow client.
static void check_drain(struct conn *c, int64_t now)
{
	int queued;
	switch (drain_state(c, &queued)) {
	case DRAIN_DONE: conn_close(c); return;
	case DRAIN_GONE: conn_gone(c); return;
	case DRAIN_PENDING: break;
	}
	int64_t wait = tm_pace_ns(&S.answer_pace, (uint64_t)(queued > 0 ? queued : 0));
	c->check_ns = now + (wait > DRAIN_CHECK_NS ? wait : DRAIN_CHECK_NS);
}

// ---- deadlines and the CPU budget -----------------------------------------------------------

// Whether a reading client's request is whole: the bytes read so far and
// those the kernel holds for it, looked at without taking them, up to the
// request's room. A request that fills the room is whole too: its refusal is
// the exporter's to send. Bytes after a whole request never undo it: the
// parse ends at the first request's end.
static bool request_whole_unread(const struct conn *c)
{
	char whole[TM_REQUEST_MAX];
	memcpy(whole, c->req, c->req_len);
	ssize_t n = recv(c->fd, whole + c->req_len, sizeof whole - c->req_len, MSG_PEEK | MSG_DONTWAIT);
	if (n <= 0) {
		return false;                   // nothing more, or the client gone: its own deadline
	}
	size_t len = c->req_len + (size_t)n;
	return len == sizeof whole || tm_request_parse(whole, len, S.cfg->token) != TM_REQ_INCOMPLETE;
}

// A deadline that waits on the exporter while it is paused: the client's
// request was seen whole but not read, or its answer or refusal is not all
// sent.
static bool waits_on_exporter(const struct conn *c)
{
	return c->state == CONN_SENDING || c->state == CONN_REFUSING || (c->state == CONN_READING && c->whole);
}

static void time_out(struct conn *c)
{
	++S.counts.rejected[TM_REJ_TIMEOUT];
	conn_close(c);
}

// A look outside a pause, before any deadline or build: each reading
// client's bytes taken. Whole, its request leaves READING, to be answered or
// refused, all of this look's at now, so they are answered in the order the
// clients came; in part past its deadline, by the clock after the read, it
// is closed and counted at this look.
static void look_reading(int64_t now)
{
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state != CONN_READING) {
			continue;
		}
		read_request(c, now);
		if (c->state == CONN_READING && tm_mono_ns() >= c->deadline_ns) {
			time_out(c);
		}
	}
}

// A look in a CPU pause, before any other: each reading client's request
// looked at without taking it, then the clock. Whole, it waits for the
// resume, and no later look undoes that; in part past its deadline, closed
// and counted at this look, with no second one; in part before it, kept.
static void look_paused(void)
{
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state != CONN_READING || c->whole) {
			continue;
		}
		if (request_whole_unread(c)) {
			c->whole = true;
		} else if (tm_mono_ns() >= c->deadline_ns) {
			time_out(c);
		}
	}
}

// Ends each connection whose time is up, but the reading ones: the looks
// above decide those. During a CPU pause, those whose deadline waits on the
// exporter are kept: their time moves by the pause.
// A draining answer is looked at at its deadline too, even with its next
// look later: a queue emptied since the last look is done, not reset.
static void expire(int64_t now, bool paused)
{
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state == CONN_DRAINING && (now >= c->check_ns || now >= c->deadline_ns)) {
			check_drain(c, now);
		}
		if (c->state == CONN_FREE || c->state == CONN_WAITING || c->state == CONN_READING ||
		    now < c->deadline_ns) {
			continue;
		}
		if (paused && waits_on_exporter(c)) {
			continue;
		}
		if (c->state == CONN_REFUSING) {
			conn_reset(c);          // counted already, under its reason
		} else {
			++S.counts.rejected[TM_REJ_RESET];
			conn_reset(c);
		}
	}
}

// The process's own CPU, everything it does: over its budget the loop
// pauses (pause_turn) until it has earned its way back (tm_budget.h). Builds
// have their own limiter too (tm_limit.h), which keeps pages coming within
// this. Returns when the pause ends, or 0 when there is none; *began when
// it begins now.
static int64_t cpu_pause_until(int64_t now, bool *began)
{
	return tm_budget_pause_until(&S.budget, now, process_cpu_ns(), began);
}

// ---- the loop -------------------------------------------------------------------------------

static void refresh_listeners(int64_t now)
{
	if (now < S.next_refresh_ns) {
		return;
	}
	S.next_refresh_ns = now + TM_REFRESH_NS;
	tm_log_flush();
	char note[160];
	tm_listen_refresh(&S.listen, &S.cfg->listen, note, sizeof note);
	// the first line says what started: the log takes one line a minute
	static bool started;
	if (!started) {
		tm_log("version %s%s: %s", S.cfg->page.version, S.cfg->token != NULL ? ", token required" : "",
		       note[0] != '\0' ? note : "started");
		started = true;
	} else if (note[0] != '\0') {
		tm_log("%s", note);
	}
}

// Send what the pacers have earned since the last turn: a send that waited
// for its pacer has no event to wake it, only the time.
static void push_all(int64_t now)
{
	if (S.answer.conn != NULL && S.answer.conn->state == CONN_SENDING) {
		push_answer(now);
	}
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		if (S.conns[k].state == CONN_REFUSING) {
			push_refusal(&S.conns[k], now);
		}
	}
}

// Every connection is in the poll set, so one that is gone is seen in every
// state: POLLERR and POLLHUP come whatever is asked, POLLRDHUP is its FIN.
static short events_of(const struct conn *c)
{
	switch (c->state) {
	case CONN_READING: return POLLIN | POLLRDHUP;
	case CONN_WAITING: return POLLRDHUP;
	case CONN_SENDING:
	case CONN_REFUSING: return c->kernel_full ? POLLOUT : 0;
	default: return 0;
	}
}

// The poll set: the listeners, then each connection. slot_of maps each
// entry back to its connection (-1: a listener), gen_of to which one.
static nfds_t poll_set(struct pollfd *p, int *slot_of, unsigned *gen_of, int64_t now)
{
	nfds_t n = 0;
	for (unsigned i = 0; i < S.listen.n && now >= S.listen_paused_until_ns; ++i) {
		unsigned k = (S.listen_first + i) % S.listen.n;
		if (S.listen.fd[k] >= 0) {
			p[n] = (struct pollfd){.fd = S.listen.fd[k], .events = POLLIN};
			slot_of[n++] = -1;
		}
	}
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		const struct conn *c = &S.conns[k];
		if (c->state != CONN_FREE && !(c->state == CONN_DRAINING && c->hung_up)) {
			p[n] = (struct pollfd){.fd = c->fd, .events = events_of(c)};
			gen_of[n] = c->gen;
			slot_of[n++] = (int)k;
		}
	}
	return n;
}

// When the loop must look again with no event: a deadline, a drain check, a
// pacer that will have earned enough, the listener's pause, usb0's check, a
// beat.
// At once when the answer slot is free and a request waits: an answer that
// ended in this turn's sends (its client gone) has no event to wake the next.
static int64_t next_wake_ns(int64_t now)
{
	if (S.answer.conn == NULL && oldest_waiting() != NULL) {
		return now;
	}
	int64_t until = sooner(S.next_refresh_ns, S.next_beat_ns);
	if (S.listen_paused_until_ns > now) {
		until = sooner(until, S.listen_paused_until_ns);
	}
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		const struct conn *c = &S.conns[k];
		if (c->state == CONN_FREE || c->state == CONN_WAITING) {
			continue;
		}
		until = sooner(until, c->deadline_ns);
		if (c->state == CONN_DRAINING) {
			until = sooner(until, c->check_ns);
		} else if (c->state == CONN_SENDING && !c->kernel_full) {
			until = sooner(until, tm_pace_ready_ns(&S.answer_pace, now, answer_chunk(&S.answer)));
		} else if (c->state == CONN_REFUSING && !c->kernel_full) {
			until = sooner(until, tm_pace_ready_ns(&S.refusal_pace, now, c->out_len - c->out_at));
		}
	}
	return until;
}

static void on_event(struct conn *c, short revents, int64_t now)
{
	if (revents & (POLLERR | POLLHUP)) {
		if (c->state == CONN_DRAINING) {
			check_drain(c, now);    // a client that took it all and closed: done
			c->hung_up = true;      // or one that shut its side and still reads: the timer looks
		} else if (c->state == CONN_REFUSING || c->state == CONN_READING) {
			conn_close(c);          // nothing owed: counted already, or never asked
		} else {
			conn_gone(c);
		}
		return;
	}
	switch (c->state) {
	case CONN_READING:
		// Nothing: the turn's look read it, a FIN included, and decided by
		// its clock. What came since waits in the kernel for the next look,
		// and wakes the next poll.
		break;
	case CONN_WAITING:
		// POLLRDHUP: it shut its side before its answer; HTTP/1.x clients
		// keep it open to read the answer, so it has gone. A POLLIN alone
		// was asked for while it was reading: the look since took its request
		if (revents & POLLRDHUP) {
			conn_gone(c);
		}
		break;
	case CONN_SENDING:
		c->kernel_full = false;
		push_answer(now);
		break;
	case CONN_REFUSING:
		c->kernel_full = false;
		push_refusal(c, now);
		break;
	default:
		break;
	}
}

static void handle(const struct pollfd *p, const int *slot_of, const unsigned *gen_of, nfds_t n, int64_t now)
{
	S.accepts_left = TM_ACCEPTS_PER_TURN;
	++S.listen_first;
	for (nfds_t i = 0; i < n; ++i) {
		if (p[i].revents == 0) {
			continue;
		}
		if (slot_of[i] < 0) {
			accept_some(p[i].fd, now);
			continue;
		}
		struct conn *c = &S.conns[slot_of[i]];
		if (c->state == CONN_FREE || c->gen != gen_of[i]) {
			continue;               // closed, or closed and reused, in this turn
		}
		on_event(c, p[i].revents, now);
	}
}

// A beat that finds no reader is lost: the exporter serves on without a
// supervisor, until S98telemetry starts both again.
static void beat(int64_t now)
{
	if (now < S.next_beat_ns) {
		return;
	}
	S.next_beat_ns = now + TM_BEAT_NS;
	ssize_t written = write(STDOUT_FILENO, "\n", 1);
	(void)written;
}

static struct timespec timeout_of(int64_t until, int64_t now)
{
	int64_t ns = until > now ? until - now : 0;
	return (struct timespec){ns / 1000000000LL, ns % 1000000000LL};
}

// The earliest time a pause must wake for: a deadline or a drain check
// that does not wait on the exporter, or the pause's end.
static int64_t next_pause_wake_ns(int64_t until)
{
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		const struct conn *c = &S.conns[k];
		if (c->state == CONN_FREE || c->state == CONN_WAITING || waits_on_exporter(c)) {
			continue;
		}
		until = sooner(until, c->deadline_ns);
		if (c->state == CONN_DRAINING) {
			until = sooner(until, c->check_ns);
		}
	}
	return until;
}

// A turn over the CPU budget: a look at the reading clients and the
// deadlines that do not wait on the exporter, which cost microseconds, then
// a sleep until the budget allows a turn again or one of them is due. No
// accept, read, build or send. The look takes time: what follows reads the
// clock again.
static void pause_turn(int64_t until, bool began)
{
	if (began) {
		++S.counts.cpu_pauses;
	}
	look_paused();
	expire(tm_mono_ns(), true);
	int64_t wake = next_pause_wake_ns(until);
	struct timespec ts = timeout_of(wake, tm_mono_ns());
	(void)ppoll(NULL, 0, &ts, S.wake_mask);
}

// The end of a pause: an answer's or a refusal's deadline moves by it, so no
// client loses time the exporter took. A request seen whole needs none: the
// look that follows reads it.
static void resume(int64_t now)
{
	int64_t paused = tm_budget_resume(&S.budget, now);
	S.counts.cpu_paused_ns += paused;
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state == CONN_SENDING || c->state == CONN_REFUSING) {
			c->deadline_ns += paused;
		}
	}
}

static void init(const struct tm_server_config *cfg, const sigset_t *wake_mask)
{
	memset(&S, 0, sizeof S);
	S.cfg = cfg;
	S.wake_mask = wake_mask;
	S.next_beat_ns = cfg->beats ? 0 : INT64_MAX;
	tm_listen_init(&S.listen);
	tm_limit_init(&S.limiter, cfg->cost_factor);
	tm_pace_init(&S.answer_pace, TM_PACE_ANSWER_BYTES_PER_S, TM_PACE_BURST_NS);
	tm_pace_init(&S.refusal_pace, TM_PACE_REFUSAL_BYTES_PER_S, TM_PACE_BURST_NS);
	tm_budget_init(&S.budget, TM_CPU_NS_PER_S, TM_CPU_BURST_NS, CPU_RESUME_NS, process_cpu_ns());
	for (unsigned k = 0; k < 2; ++k) {
		tm_body_init(&S.pages[k], page_buf[k], sizeof page_buf[k], cfg->body_lines);
	}
	for (unsigned k = 0; k < TM_CONN_TABLE; ++k) {
		S.conns[k].fd = -1;
	}
}

int tm_server_run(const struct tm_server_config *cfg, const sigset_t *wake_mask, volatile sig_atomic_t *stop)
{
	init(cfg, wake_mask);
	struct pollfd p[TM_LISTEN_MAX + TM_CONN_TABLE];
	int slot_of[TM_LISTEN_MAX + TM_CONN_TABLE];
	unsigned gen_of[TM_LISTEN_MAX + TM_CONN_TABLE];
	nfds_t n = 0;                   // the last poll's entries, handled at the next turn's start
	while (!*stop) {
		int64_t now = tm_mono_ns();
		bool began;
		int64_t pause = cpu_pause_until(now, &began);
		if (pause != 0) {
			pause_turn(pause, began);
			n = 0;                  // its events wait: poll gives them again after the pause
			continue;
		}
		if (tm_budget_paused(&S.budget)) {
			resume(now);
		}
		beat(now);              // after the pauses: a beat says that requests are served
		look_reading(now);
		expire(now, false);
		handle(p, slot_of, gen_of, n, now);
		refresh_listeners(now);
		start_answers(now);
		now = tm_mono_ns();
		push_all(now);
		n = poll_set(p, slot_of, gen_of, now);
		struct timespec ts = timeout_of(next_wake_ns(now), now);
		if (ppoll(p, n, &ts, S.wake_mask) < 0) {
			if (errno != EINTR) {
				tm_log_fatal("poll: %s", strerror(errno));
				return 1;
			}
			n = 0;                  // SIGTERM: the loop's test ends it
		}
	}
	tm_listen_close(&S.listen);
	return 0;
}
