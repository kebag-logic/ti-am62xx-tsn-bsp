// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_server.c - see tm_server.h.
//
// A connection moves through the table as:
//   READING  -> its request comes whole -> WAITING (or a refusal at once)
//   WAITING  -> its turn, the page ready -> SENDING
//   SENDING  -> every byte handed to the kernel, then FIN -> DRAINING
//   DRAINING -> the kernel's send queue is empty: the client has it all -> closed
// A deadline closes READING (2 s) and resets SENDING or DRAINING (paced
// time + 1 s), so no client can hold a slot longer than that.

#define _GNU_SOURCE
#include "tm_server.h"

#include <errno.h>
#include <linux/sockios.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

#include "tm_limit.h"
#include "tm_log.h"
#include "tm_page.h"
#include "tm_request.h"
#include "tm_time.h"

#define DRAIN_POLL_MS 5                 // how often an answer's last bytes are looked at

enum conn_state { CONN_FREE, CONN_READING, CONN_WAITING, CONN_SENDING, CONN_DRAINING };

struct conn {
	enum conn_state state;
	int fd;
	int64_t deadline_ns;            // READING: the request's; SENDING, DRAINING: the answer's
	int64_t ready_ns;               // WAITING: when its request came whole; answers go in that order
	size_t req_len;
	char req[TM_REQUEST_MAX];
};

// The one answer in flight: the head and tail are its own, the body is the
// current page, which is not rebuilt while it is sent.
struct answer {
	struct conn *conn;              // NULL: none in flight
	char head[192];
	char tail[TM_TAIL_MAX_BYTES];
	struct iovec iov[3];
	unsigned iov_at;                // the first part not yet wholly sent
};

struct server {
	const struct tm_server_config *cfg;
	struct tm_listen listen;
	struct conn conns[TM_CONN_SLOTS];
	struct answer answer;
	struct tm_limiter limiter;
	struct tm_state state;
	struct tm_body pages[2];        // a build fills the one not current
	unsigned current;
	uint64_t answers;
	uint64_t rejected[TM_REJECTS];
	int64_t next_refresh_ns;
};

static char page_buf[2][TM_PAGE_MAX_BYTES];
static struct server S;

// ---- closing and refusing ---------------------------------------------------------------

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

// A refusal has no body and fits any socket buffer, so it is sent at once,
// outside the answer slot.
static void send_refusal(int fd, int status)
{
	char text[192];
	const char *extra = status == 401 ? "WWW-Authenticate: Bearer\r\n" : status == 405 ? "Allow: GET\r\n" : "";
	int n = snprintf(text, sizeof text, "HTTP/1.0 %d %s\r\nContent-Length: 0\r\nConnection: close\r\n%s\r\n",
			 status, status_text(status), extra);
	(void)send(fd, text, (size_t)n, MSG_DONTWAIT | MSG_NOSIGNAL);
}

// Close after a refusal. Bytes of the client's still unread would make the
// close an RST, which may reach the client before it has read the refusal:
// FIN first, then what is waiting is read and dropped.
static void close_refused(int fd)
{
	char sink[512];
	shutdown(fd, SHUT_WR);
	int reads = 0;
	while (reads++ < 8 && recv(fd, sink, sizeof sink, MSG_DONTWAIT) > 0) {
		// a request is at most 1 kB: a few reads empty what is queued
	}
	close(fd);
}

static void refuse(struct conn *c, int status, enum tm_reject why)
{
	send_refusal(c->fd, status);
	++S.rejected[why];
	close_refused(c->fd);
	c->fd = -1;                     // closed above; conn_close frees the slot
	conn_close(c);
}

// ---- accepting and reading ----------------------------------------------------------------

static struct conn *free_conn(void)
{
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		if (S.conns[k].state == CONN_FREE) {
			return &S.conns[k];
		}
	}
	return NULL;
}

static void accept_all(int listener, int64_t now)
{
	int fd;
	while ((fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC)) >= 0) {
		struct conn *c = free_conn();
		if (c == NULL) {
			send_refusal(fd, 503);          // a ninth connection: the table is full
			++S.rejected[TM_REJ_FULL];
			close_refused(fd);
			continue;
		}
		// the kernel paces what this socket sends (TCP's own pacing)
		unsigned rate = TM_PACE_BYTES_PER_S;
		(void)setsockopt(fd, SOL_SOCKET, SO_MAX_PACING_RATE, &rate, sizeof rate);
		*c = (struct conn){.state = CONN_READING, .fd = fd, .deadline_ns = now + TM_REQUEST_NS};
	}
}

// A whole request: refused at once, or queued for its answer. A request the
// limiter would refuse is refused now, not after waiting its turn.
static void on_request(struct conn *c, int64_t now)
{
	switch (tm_request_parse(c->req, c->req_len, S.cfg->token)) {
	case TM_REQ_INCOMPLETE:
		if (c->req_len == sizeof c->req) {
			refuse(c, 400, TM_REJ_TOO_LONG);
		}
		return;
	case TM_REQ_BAD: refuse(c, 400, TM_REJ_BAD); return;
	case TM_REQ_AUTH: refuse(c, 401, TM_REJ_AUTH); return;
	case TM_REQ_METHOD: refuse(c, 405, TM_REJ_METHOD); return;
	case TM_REQ_NOT_FOUND: refuse(c, 404, TM_REJ_NOT_FOUND); return;
	case TM_REQ_METRICS: break;
	}
	if (tm_limit_choose(&S.limiter, now) == TM_REFUSE) {
		refuse(c, 429, TM_REJ_LIMITED);
		return;
	}
	c->state = CONN_WAITING;
	c->ready_ns = now;
}

static void read_request(struct conn *c, int64_t now)
{
	ssize_t n = recv(c->fd, c->req + c->req_len, sizeof c->req - c->req_len, MSG_DONTWAIT);
	if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) {
		conn_close(c);                  // the client went away
		return;
	}
	if (n > 0) {
		c->req_len += (size_t)n;
		on_request(c, now);
	}
}

// ---- building and answering ----------------------------------------------------------------

// Build into the page that is not current, and make it current if whole.
// Called only while no answer is in flight, so no answer's body changes.
static bool build_page(int64_t now)
{
	unsigned next = S.current ^ 1u;
	int64_t cpu = tm_cpu_ns();
	bool ok = tm_page_build(&S.pages[next], &S.state, &S.cfg->page);
	int64_t end = tm_mono_ns();
	tm_limit_built(&S.limiter, now, end, tm_cpu_ns() - cpu, ok);
	S.state.last_build_ns = end - now;
	if (ok) {
		S.current = next;
		S.state.last_body_bytes = S.pages[next].len;
	}
	return ok;
}

// Move past n bytes sent: the parts wholly sent, then into the next one.
static void advance(struct answer *a, size_t n)
{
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

// Hand the kernel what it takes now. Once everything is in, FIN follows the
// last byte, and the answer drains: done when the client has acknowledged it.
static void push_answer(void)
{
	struct answer *a = &S.answer;
	struct conn *c = a->conn;
	while (a->iov_at < 3) {
		struct msghdr msg = {.msg_iov = &a->iov[a->iov_at], .msg_iovlen = 3 - a->iov_at};
		ssize_t n = sendmsg(c->fd, &msg, MSG_DONTWAIT | MSG_NOSIGNAL);
		if (n < 0) {
			if (errno != EAGAIN && errno != EINTR) {
				conn_close(c);  // the client went away
			}
			return;
		}
		advance(a, (size_t)n);
	}
	shutdown(c->fd, SHUT_WR);
	c->state = CONN_DRAINING;
}

static void begin_answer(struct conn *c, int64_t now)
{
	struct answer *a = &S.answer;
	const struct tm_body *page = &S.pages[S.current];
	// the tail counts this answer among the answers
	size_t tail = tm_page_tail(a->tail, sizeof a->tail, S.answers + 1u, S.rejected, now - S.limiter.page_ns);
	if (tail == 0u) {
		refuse(c, 503, TM_REJ_BUILD);
		return;
	}
	++S.answers;
	size_t total = page->len + tail;
	int head = snprintf(a->head, sizeof a->head,
			    "HTTP/1.0 200 OK\r\nContent-Type: text/plain; version=0.0.4; charset=utf-8\r\n"
			    "Content-Length: %zu\r\nConnection: close\r\n\r\n",
			    total);
	a->conn = c;
	a->iov[0] = (struct iovec){a->head, (size_t)head};
	a->iov[1] = (struct iovec){page->buf, page->len};
	a->iov[2] = (struct iovec){a->tail, tail};
	a->iov_at = 0;
	// its paced sending time, plus a second to take it
	int64_t paced_ns = (int64_t)(total + (size_t)head) * (1000000000LL / TM_PACE_BYTES_PER_S);
	c->state = CONN_SENDING;
	c->deadline_ns = now + paced_ns + TM_ANSWER_GRACE_NS;
	push_answer();
}

static struct conn *oldest_waiting(void)
{
	struct conn *best = NULL;
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state == CONN_WAITING && (best == NULL || c->ready_ns < best->ready_ns)) {
			best = c;
		}
	}
	return best;
}

// While the answer slot is free, give it to the oldest waiting request.
static void start_answers(int64_t now)
{
	struct conn *c;
	while (S.answer.conn == NULL && (c = oldest_waiting()) != NULL) {
		switch (tm_limit_choose(&S.limiter, now)) {
		case TM_REFUSE:
			refuse(c, 429, TM_REJ_LIMITED);
			break;
		case TM_BUILD:
			if (!build_page(now)) {
				refuse(c, 503, TM_REJ_BUILD);   // never a partial page
				break;
			}
			begin_answer(c, now);
			break;
		case TM_SERVE_LAST:
			begin_answer(c, now);
			break;
		}
	}
}

// The kernel's send queue: bytes not yet acknowledged, FIN included.
static bool drained(const struct conn *c)
{
	int queued = 0;
	return ioctl(c->fd, SIOCOUTQ, &queued) == 0 && queued == 0;
}

// ---- the loop ----------------------------------------------------------------------------

static void expire(int64_t now)
{
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		struct conn *c = &S.conns[k];
		if (c->state == CONN_DRAINING && drained(c)) {
			conn_close(c);
		} else if (c->state == CONN_READING && now >= c->deadline_ns) {
			++S.rejected[TM_REJ_TIMEOUT];
			conn_close(c);
		} else if ((c->state == CONN_SENDING || c->state == CONN_DRAINING) && now >= c->deadline_ns) {
			++S.rejected[TM_REJ_RESET];
			conn_reset(c);
		}
	}
}

static void refresh_listeners(int64_t now)
{
	if (now < S.next_refresh_ns) {
		return;
	}
	S.next_refresh_ns = now + TM_REFRESH_NS;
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

// The poll set: the listeners, then a connection per slot in use. slot_of
// maps each entry back to its connection (-1: a listener).
static nfds_t poll_set(struct pollfd *p, int *slot_of)
{
	nfds_t n = 0;
	for (unsigned k = 0; k < S.listen.n; ++k) {
		if (S.listen.fd[k] >= 0) {
			p[n] = (struct pollfd){.fd = S.listen.fd[k], .events = POLLIN};
			slot_of[n++] = -1;
		}
	}
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		const struct conn *c = &S.conns[k];
		short ev = c->state == CONN_READING ? POLLIN : c->state == CONN_SENDING ? POLLOUT : 0;
		if (ev != 0) {
			p[n] = (struct pollfd){.fd = c->fd, .events = ev};
			slot_of[n++] = (int)k;
		}
	}
	return n;
}

// Until the next deadline or usb0 check; every 5 ms while an answer drains.
static int poll_timeout_ms(int64_t now)
{
	int64_t until = S.next_refresh_ns;
	bool draining = false;
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		const struct conn *c = &S.conns[k];
		if (c->state == CONN_READING || c->state == CONN_SENDING || c->state == CONN_DRAINING) {
			until = c->deadline_ns < until ? c->deadline_ns : until;
		}
		draining |= c->state == CONN_DRAINING;
	}
	int64_t ms = until > now ? (until - now + 999999) / 1000000 : 0;
	if (draining && ms > DRAIN_POLL_MS) {
		ms = DRAIN_POLL_MS;
	}
	return (int)ms;
}

static void handle(const struct pollfd *p, const int *slot_of, nfds_t n, int64_t now)
{
	for (nfds_t i = 0; i < n; ++i) {
		if (p[i].revents == 0) {
			continue;
		}
		if (slot_of[i] < 0) {
			accept_all(p[i].fd, now);
			continue;
		}
		struct conn *c = &S.conns[slot_of[i]];
		if (c->fd != p[i].fd) {
			continue;               // closed and reused while handling this round
		}
		if (c->state == CONN_READING) {
			read_request(c, now);
		} else if (c->state == CONN_SENDING) {
			push_answer();
		}
	}
}

int tm_server_run(const struct tm_server_config *cfg, volatile sig_atomic_t *stop)
{
	memset(&S, 0, sizeof S);
	S.cfg = cfg;
	tm_listen_init(&S.listen);
	tm_limit_init(&S.limiter, cfg->cost_factor);
	for (unsigned k = 0; k < 2; ++k) {
		tm_body_init(&S.pages[k], page_buf[k], sizeof page_buf[k], TM_PAGE_MAX_LINES - TM_TAIL_LINES);
	}
	for (unsigned k = 0; k < TM_CONN_SLOTS; ++k) {
		S.conns[k].fd = -1;
	}
	struct pollfd p[TM_LISTEN_MAX + TM_CONN_SLOTS];
	int slot_of[TM_LISTEN_MAX + TM_CONN_SLOTS];
	while (!*stop) {
		int64_t now = tm_mono_ns();
		refresh_listeners(now);
		expire(now);
		start_answers(now);
		nfds_t n = poll_set(p, slot_of);
		if (poll(p, n, poll_timeout_ms(now)) < 0 && errno != EINTR) {
			tm_log("poll: %s", strerror(errno));
			return 1;
		}
		handle(p, slot_of, n, tm_mono_ns());
	}
	tm_listen_close(&S.listen);
	return 0;
}
