#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3 disconnects and connects again when erratic errors come in a row (ncm-patches/0014).

Usage: test-erratic-errors.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own event dispatch and restart against made-up streams of events, with a clock of its own. The
times are those of a traced loss: the first error 2.06 ms after the host's last request, then one each 4.375 ms, and a
healthy reset reported after 3.7 ms, its end 61.6 ms later. Wanted:
  - after 64 errors in a row, one disconnect and one connect, in this order and with the lock free;
  - none after fewer, none when they come one now and then, and none when any other event came between them: a reset, a
    request, a packet of a stream;
  - none in a healthy reset, even with an error at each moment that could have one, nor at a suspend and a disconnect;
  - at most 3 restarts in any 60 s, however long the errors go on, and more of them after that;
  - none when the errors ended before the work ran, when the gadget is switched off, or when the driver's own recovery
    is under way or has taken over;
  - a gadget that the user switches off, or off and on, while the work runs ends as the user wants it: never two
    connects in a row, never one without the interrupt, also when its first step comes while the work has the lock;
  - after a restart, 64 more errors before the next one;
  - a controller that does not halt in time connected all the same, with each step's error in the log;
  - the look before the restart taken with the lock: a reset that waits for the lock is seen;
  - the work set up before the gadget is there, none left over when the driver goes, and the driver as new when it
    comes back.
The model calls the work when the case says so. It has one other thread, the user's switch, and an event that comes
when a lock is taken. Each thread answers only for the lock and the mutex that it holds itself. What a real controller
does at the disconnect, and whether that brings the host back, it cannot say.
Needs a C compiler. Exits nonzero on failure.
"""
from pathlib import Path
import re
import subprocess
import sys

MODEL = r"""
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef int64_t ktime_t;
#define BIT(n) (1u << (n))
#define ETIMEDOUT 110
#define __packed __attribute__((packed))
#define container_of(p, type, member) ((type *)((char *)(p) - offsetof(type, member)))
#define dev_err(...) do { } while (0)
#define dev_WARN(...) do { } while (0)
#define dev_WARN_ONCE(...) do { } while (0)
#define dev_warn(dev, ...) ((void)(dev), snprintf(line, sizeof(line), __VA_ARGS__), lines++)
#define trace_dwc3_event(...) do { } while (0)
#define ktime_add_ms(t, ms) ((t) + (ms) * 1000000LL)
#define ktime_before(a, b) ((a) < (b))
#define ktime_after(a, b) ((a) > (b))
@DEFINES@
@TYPES@
struct work_struct { void (*func)(struct work_struct *work); bool due, disabled; };
struct dwc3_trb { u32 bpl, bph, size, ctrl; };
struct usb_gadget { int unused; };
struct mutex { pthread_mutex_t real; _Atomic bool held; };
typedef struct { pthread_mutex_t real; _Atomic bool held; } spinlock_t;
struct dwc3 {
	void *dev; int irq_gadget; spinlock_t lock; struct mutex connect_mutex; struct work_struct erratic_work, err_recovery_work;
	enum dwc3_err_state err_state; _Atomic bool softconnect, pullups_connected;
	u32 erratic_errors, erratic_restarts; ktime_t erratic_last, erratic_slots[DWC3_ERRATIC_RESTARTS]; bool erratic_restarting;
	struct usb_gadget *gadget; void *sysdev, *setup_buf, *bounce; struct dwc3_trb *ep0_trb;
	uint64_t bounce_addr, ep0_trb_addr;
};

static int64_t now;                     /* ns */
static char line[200], said[64];
static int lines, asked, halt_fails, connect_fails;
static struct dwc3 dwc;
static ktime_t ktime_get(void) { return now; }
static char switched_in;                /* the step in which the user switches the gadget off */
static bool and_on;                     /* and on again */
static bool switch_failed;              /* the UDC core takes any value but 0 as a failure */
static bool irq_freed, look_at_the_end; /* what the lock last guarded: a full row, or the flag still set */
static __thread bool is_user;
static __thread bool has_lock, has_mutex; /* this thread's own: what the other one holds is no fault of a step */
static _Atomic bool user_waits;         /* for the mutex, or is through */
static pthread_t user;
static bool user_there;
static bool keep_lock;                  /* the user's first step comes while the restart has the lock */
static _Atomic bool user_came;          /* to its first step, or to the lock that the restart has, or is through */
static _Atomic bool restart_over;       /* it takes the lock no more */
static void *user_switches(void *unused);
static void say(char c) { size_t n = strlen(said); if (n + 1 < sizeof(said)) said[n] = c, said[n + 1] = 0; }
static bool reset_waits;                /* the interrupt thread has a reset in hand and waits for the lock */
static void waiting_reset(void);
static void take(spinlock_t *l)
{
	if (has_lock) {
		say('L');
		return;
	}
	if (is_user)
		user_came = true;
	pthread_mutex_lock(&l->real);
	l->held = has_lock = true;
}
static void give(spinlock_t *l)
{
	if (!has_lock) {
		say('L');
		return;
	}
	/* not with the mutex, which the user may wait for */
	while (keep_lock && user_there && !is_user && !has_mutex && !user_came)
		sched_yield();
	l->held = has_lock = false;
	pthread_mutex_unlock(&l->real);
}
#define spin_lock_irqsave(l, flags) do { (flags) = 0; waiting_reset(); take(l); } while (0)
#define spin_unlock_irqrestore(l, flags) do { (void)(flags); look(); give(l); } while (0)
static void look(void) { look_at_the_end = dwc.erratic_errors || dwc.erratic_restarting; }
static void mutex_lock(struct mutex *m)
{
	if (has_lock)
		say('L');
	if (is_user)
		user_waits = true;
	pthread_mutex_lock(&m->real);
	m->held = has_mutex = true;
}
static void mutex_unlock(struct mutex *m) { m->held = has_mutex = false; pthread_mutex_unlock(&m->real); }
enum { system_dfl_wq };
static void queue_work(int wq, struct work_struct *work) { (void)wq; work->due = !work->disabled; asked++; }
static void cancel_work_sync(struct work_struct *work) { work->due = false; }
static void disable_work_sync(struct work_struct *work) { work->due = false; work->disabled = true; }
#define INIT_WORK(work, f) (*(work) = (struct work_struct){ .func = (f) })

/* a step of the restart or of the user: with the pull-up's mutex, without the lock */
static void step(char c)
{
	if (is_user)
		user_waits = true;      /* or it came past the mutex */
	while (keep_lock && is_user && !user_came && !dwc.lock.held && !restart_over)
		sched_yield();
	if (has_lock || !has_mutex)
		say('L');
	say(is_user ? c - 'a' + 'A' : c);
	if (is_user)
		user_came = true;
	if (is_user || switched_in != c)
		return;
	/* the user comes in here, and gets as far as the mutex or through */
	switched_in = 0;
	user_there = !pthread_create(&user, NULL, user_switches, NULL);
	while (!user_waits)
		sched_yield();
}
static int dwc3_gadget_soft_disconnect(struct dwc3 *dwc)
{
	if (!dwc->pullups_connected)
		return 0;
	step('d');
	if (irq_freed)
		say('N');
	dwc->pullups_connected = false;
	return halt_fails ? -ETIMEDOUT : 0;
}
static int dwc3_gadget_soft_connect(struct dwc3 *dwc)
{
	if (dwc->pullups_connected)
		say('X');
	if (irq_freed)
		say('N');
	step('c');
	dwc->pullups_connected = true;
	return connect_fails ? -ETIMEDOUT : 0;
}
static void dwc3_disconnect_gadget_sleepable(struct dwc3 *dwc) { (void)dwc; step('g'); }
static void synchronize_irq(int irq) { (void)irq; step('i'); }

static void dwc3_endpoint_interrupt(struct dwc3 *dwc, const struct dwc3_event_depevt *event) { (void)dwc; (void)event; }
static void dwc3_gadget_disconnect_interrupt(struct dwc3 *dwc) { (void)dwc; }
static void dwc3_gadget_reset_interrupt(struct dwc3 *dwc) { (void)dwc; }
static void dwc3_gadget_conndone_interrupt(struct dwc3 *dwc) { (void)dwc; }
static void dwc3_gadget_wakeup_interrupt(struct dwc3 *dwc, unsigned int info) { (void)dwc; (void)info; }
static void dwc3_gadget_linksts_change_interrupt(struct dwc3 *dwc, unsigned int info) { (void)dwc; (void)info; }
static void dwc3_gadget_suspend_interrupt(struct dwc3 *dwc, unsigned int info) { (void)dwc; (void)info; }
#undef DWC3_VER_IS_PRIOR
#define DWC3_VER_IS_PRIOR(ip, ver) false
/* the user's way to the pull-up */
static struct dwc3 *const board = &dwc;
#define gadget_to_dwc(g) ((void)(g), board)
#define pm_runtime_barrier(dev) (void)(dev)
#define pm_runtime_suspended(dev) ((void)(dev), false)
#define pm_runtime_get_sync(dev) ((void)(dev), 1)
#define pm_runtime_put(dev) (void)(dev)
#define pm_runtime_set_suspended(dev) (void)(dev)
/* the driver goes: the rest of its exit */
static void usb_del_gadget(struct usb_gadget *gadget);
#define DWC3_BOUNCE_SIZE 1024
#define mutex_destroy(m) (void)(m)
#define dwc3_enable_susphy(dwc, on) (void)(dwc)
#define dwc3_gadget_free_endpoints(dwc) (void)(dwc)
#define usb_put_gadget(g) (void)(g)
#define dma_free_coherent(...) do { } while (0)
#define kfree(p) (void)(p)
@CODE@

#define US 1000LL
#define MS 1000000LL
#define PERIOD (4375 * US)              /* from one erratic error to the next */

/* as disconnect, or disconnect and connect, into soft_connect: the UDC core frees the interrupt in between */
static void *user_switches(void *unused)
{
	(void)unused;
	is_user = true;
	switch_failed = dwc3_gadget_pullup(NULL, 0) != 0;
	irq_freed = true;
	if (and_on) {
		irq_freed = false;
		switch_failed |= dwc3_gadget_pullup(NULL, 1) != 0;
	}
	user_waits = user_came = true;
	return NULL;
}

static int64_t restarts_at[64];
static int cases, failed;

static void begin(void)
{
	memset(&dwc, 0, sizeof(dwc));
	dwc.softconnect = dwc.pullups_connected = true;
	set_up_work(&dwc);
	now = 7 * MS;                   /* soon after the boot */
	lines = asked = halt_fails = connect_fails = switched_in = 0;
	reset_waits = and_on = switch_failed = irq_freed = user_waits = user_there = false;
	keep_lock = user_came = restart_over = has_lock = has_mutex = false;
	line[0] = said[0] = 0;
}
static void event(u32 raw)
{
	union dwc3_event event = { .raw = raw };

	/* as the interrupt thread calls it */
	take(&dwc.lock);
	dwc3_process_event_entry(&dwc, &event);
	give(&dwc.lock);
}
static void device_event(int what) { event(1 | what << 8); }
static void waiting_reset(void)
{
	if (!reset_waits)
		return;
	reset_waits = false;
	device_event(DWC3_DEVICE_EVENT_RESET);
}
static void stream_event(int ep) { event(ep << 1 | DWC3_DEPEVT_XFERINPROGRESS << 6); }
static void work(void)
{
	if (!dwc.erratic_work.due)
		return;
	dwc.erratic_work.due = false;
	if (asked <= 64)
		restarts_at[asked - 1] = now;
	if (dwc.erratic_work.func)
		dwc.erratic_work.func(&dwc.erratic_work);
	else
		say('0');
	restart_over = true;
	if (user_there)
		pthread_join(user, NULL);
	if (look_at_the_end)
		say('l');
}
static void errors(int n)
{
	for (; n > 0; n--) {
		now += PERIOD;
		device_event(DWC3_DEVICE_EVENT_ERRATIC_ERROR);
	}
}
static void errors_apart(int n, int64_t gap)
{
	for (; n > 0; n--) {
		now += gap - PERIOD;
		errors(1);
	}
}

/* the interrupt comes until the gadget is switched off in here */
static void usb_del_gadget(struct usb_gadget *gadget)
{
	(void)gadget;
	errors(64);
	dwc.softconnect = dwc.pullups_connected = false;
}

/* said: d disconnected, g the functions told, i no event in hand, c connected, L its thread has the lock or not the
 * mutex, 0 no work,
 * l the row or the flag not cleared with the lock; in capitals the user's; X connected twice, N without the interrupt */
static void want(const char *name, const char *order, int asks)
{
	const char *why = NULL;

	if (strcmp(said, order))
		why = "not these steps";
	else if (asked != asks)
		why = "not so often";
	else if (dwc.lock.held || dwc.connect_mutex.held)
		why = "a lock is left held";
	else if (lines != (order[0] != 0))
		why = "not one line for each restart";
	else if (switch_failed)
		why = "the user's switch says it failed";
	else if (dwc.pullups_connected != dwc.softconnect)
		why = "not connected as the user wants it";
	cases++;
	failed += why != NULL;
	printf("%s: %s: \"%s\" asked %d times%s%s\n", why ? "FAIL" : "PASS", name, said, asked, why ? ": " : "",
	       why ? why : "");
}

/* the log's line, whole: the two steps' errors and the number */
static void want_line(const char *name, const char *wanted)
{
	bool same = !strcmp(line, wanted);

	cases++;
	failed += !same;
	printf("%s: %s: %s", same ? "PASS" : "FAIL", name, line);
}

/* asks for the work whenever the driver does, for so long; the most restarts in any 60 s, and all of them */
static void go_on_for(int64_t time)
{
	int64_t end = now + time;
	int seen = asked, most = 0;

	while (now < end) {
		errors(1);
		if (asked != seen)
			work();
		seen = asked;
	}
	for (int i = 0; i < asked && i < 64; i++) {
		int n = 0;

		for (int j = i; j < asked && j < 64; j++)
			n += restarts_at[j] < restarts_at[i] + 60000 * MS;
		most = n > most ? n : most;
	}
	cases++;
	/* 3 at once, and 3 more after each minute */
	if (most != 3 || asked != 30 || lines != asked) {
		failed++;
		printf("FAIL: ");
	} else {
		printf("PASS: ");
	}
	printf("the errors go on for 10 minutes: %d restarts, at most %d in 60 s, %d lines\n", asked, most, lines);
}

int main(void)
{
	static const int others[] = {
		DWC3_DEVICE_EVENT_DISCONNECT, DWC3_DEVICE_EVENT_RESET, DWC3_DEVICE_EVENT_CONNECT_DONE,
		DWC3_DEVICE_EVENT_LINK_STATUS_CHANGE, DWC3_DEVICE_EVENT_WAKEUP, DWC3_DEVICE_EVENT_SUSPEND,
	};
	struct usb_gadget gadget;
	int64_t from;

	setvbuf(stdout, NULL, _IOLBF, 0);       /* what a hang interrupts is not lost */

	/* the traced loss: the host's first reset is seen, its second is not */
	begin();
	device_event(DWC3_DEVICE_EVENT_RESET);
	now += 61600 * US;
	device_event(DWC3_DEVICE_EVENT_CONNECT_DONE);
	now += 113 * MS;
	event(0 << 1 | DWC3_DEPEVT_XFERCOMPLETE << 6);
	from = now;
	now += 2060 * US - PERIOD;
	errors(63);
	want("63 errors in a row", "", 0);
	errors(1);
	printf("      the 64th comes %.1f ms after the last request\n", (now - from) / 1e6);
	work();
	want("the 64th", "dgic", 1);
	errors(63);
	want("63 more, without the host", "dgic", 1);
	errors(1);
	work();
	lines--;                                /* two restarts, two lines */
	want("the next 64th", "dgicdgic", 2);

	begin();
	errors(64);
	work();
	now += 100 * MS;
	device_event(DWC3_DEVICE_EVENT_RESET);
	device_event(DWC3_DEVICE_EVENT_CONNECT_DONE);
	errors(63);
	want("the host is back, a few errors later on", "dgic", 1);

	/* a loss at the first of two resets: configured, packets until then, and no reset seen at all */
	begin();
	for (int i = 0; i < 1000; i++) {
		stream_event(3);
		stream_event(4);
		now += MS;
	}
	errors(64);
	work();
	want("lost while configured, no reset before", "dgic", 1);
	want_line("both steps went well",
		  "no bus reset but erratic errors: disconnected (0) and connected (0), time 1\n");

	begin();
	errors(64);
	errors(500);
	want("the work has not run yet: not asked again", "", 1);
	work();
	want("it runs late", "dgic", 1);

	/* a healthy reset has none at all in the trace; here one at each moment that could have one, and it is long */
	begin();
	for (int i = 0; i < 1000; i++) {
		errors(3720 * US / PERIOD + 1);
		device_event(DWC3_DEVICE_EVENT_RESET);
		errors(200 * MS / PERIOD);
		device_event(DWC3_DEVICE_EVENT_CONNECT_DONE);
	}
	want("1000 healthy resets of 200 ms, full of errors", "", 0);

	begin();
	for (int i = 0; i < 1000; i++) {
		errors(1);
		device_event(DWC3_DEVICE_EVENT_SUSPEND);
		device_event(DWC3_DEVICE_EVENT_DISCONNECT);
		now += 1000 * MS;
	}
	want("an error, a suspend and a disconnect, 1000 times", "", 0);

	/* an idle link gives no event at all: a stray error now and then is no row */
	begin();
	errors_apart(1000, 60000 * MS);
	want("1000 errors, one a minute", "", 0);
	errors_apart(1000, 51 * MS);
	want("1000 errors, 51 ms apart", "", 0);
	errors_apart(63, 50 * MS);
	work();
	want("63 more, 50 ms apart: the interrupt thread may be late", "dgic", 1);

	begin();
	for (int i = 0; i < 1000; i++) {
		errors(63);
		stream_event(3);
	}
	want("one packet of a stream after each 63", "", 0);

	for (unsigned int i = 0; i < sizeof(others) / sizeof(others[0]); i++) {
		char name[64];

		begin();
		errors(63);
		device_event(others[i]);
		errors(63);
		snprintf(name, sizeof(name), "device event %d between twice 63", others[i]);
		want(name, "", 0);
	}

	begin();
	go_on_for(600000 * MS);

	begin();
	errors(64);
	device_event(DWC3_DEVICE_EVENT_RESET);
	work();
	want("a reset came before the work ran", "", 1);

	begin();
	errors(64);
	reset_waits = true;
	work();
	want("a reset waits for the lock when the work looks", "", 1);
	errors(64);
	work();
	want("lost again after that", "dgic", 2);

	begin();
	errors(64);
	dwc.softconnect = dwc.pullups_connected = false;
	work();
	want("switched off before the work ran", "", 1);

	begin();
	errors(64);
	switched_in = 'g';
	work();
	want("switched off after the disconnect", "dgi", 1);

	begin();
	errors(64);
	switched_in = 'g';
	and_on = true;
	work();
	want("switched off and on after the disconnect", "dgiIC", 1);

	begin();
	errors(64);
	switched_in = 'c';
	work();
	want("switched off during the connect", "dgicID", 1);

	begin();
	errors(64);
	switched_in = 'c';
	and_on = true;
	work();
	want("switched off and on during the connect", "dgicIDIC", 1);

	begin();
	errors(64);
	switched_in = 'c';
	and_on = keep_lock = true;
	work();
	want("the same, its first step while the restart holds the lock", "dgicIDIC", 1);

	begin();
	halt_fails = 1;
	errors(64);
	work();
	want("the controller does not halt in time", "dgic", 1);
	want_line("the log names it",
		  "no bus reset but erratic errors: disconnected (-110) and connected (0), time 1\n");

	begin();
	connect_fails = 1;
	errors(64);
	work();
	want("the controller does not start in time", "dgic", 1);
	want_line("the log names it",
		  "no bus reset but erratic errors: disconnected (0) and connected (-110), time 1\n");

	begin();
	dwc.err_state = DWC3_ERR_RECOVERY;
	errors(200);
	want("the driver's own recovery is under way", "", 0);

	begin();
	errors(64);
	dwc.err_state = DWC3_ERR_UNRECOVERABLE;
	work();
	want("it has given up before the work ran", "", 1);

	begin();
	dwc.gadget = &gadget;
	dwc3_gadget_exit(&dwc);
	cases++;
	failed += dwc.erratic_work.due;
	printf("%s: the driver goes while errors come: asked %d times, %s\n", dwc.erratic_work.due ? "FAIL" : "PASS",
	       asked, dwc.erratic_work.due ? "the work is left over" : "no work left over");
	/* it comes back in the same memory, as a dual-role port's does; the row and the flag may be set */
	dwc.softconnect = dwc.pullups_connected = true;
	dwc.erratic_errors = 63;
	dwc.erratic_restarting = true;
	set_up_work(&dwc);
	asked = 0;
	errors(63);
	want("the driver is back: 63 errors", "", 0);
	errors(1);
	work();
	want("the 64th", "dgic", 1);

	printf("%d of %d cases as wanted\n", cases - failed, cases);
	return failed != 0;
}
"""


def function(source, name):
    """The definition of NAME, from its first line to its closing brace; empty when the tree has none."""
    m = re.search(rf"^(?:static )?\w+ {name}\([^;{{]*\)\n\{{.*?^\}}\n", source, re.M | re.S)
    return m.group() if m else ""


def main():
    kernel, out = map(Path, sys.argv[1:])
    dwc3 = kernel / "drivers/usb/dwc3"
    header = (dwc3 / "core.h").read_text() + (dwc3 / "gadget.h").read_text()
    names = ("DWC3_DEPEVT_", "DWC3_EVENT_", "DWC3_DEVICE_EVENT_", "DWC3_ERRATIC_")
    defines = "\n".join(re.findall(rf"^#define (?:{'|'.join(names)})(?:.*\\\n)*.*$", header, re.M))
    types = "\n".join(re.search(rf"^{t} \{{.*?^\}}[^\n]*;\n", header, re.M | re.S).group()
                      for t in ("struct dwc3_event_type", "struct dwc3_event_depevt", "struct dwc3_event_devt",
                                "struct dwc3_event_gevt", "union dwc3_event", "enum dwc3_err_state"))
    parts = ("dwc3_gadget_pullup", "dwc3_gadget_erratic_error_interrupt", "dwc3_gadget_interrupt", "dwc3_process_event_entry",
             "dwc3_erratic_errors_go_on", "dwc3_erratic_restart", "dwc3_erratic_work", "dwc3_gadget_exit")
    gadget = (dwc3 / "gadget.c").read_text()
    bodies = [function(gadget, part) for part in parts]
    missing = [part for part, body in zip(parts, bodies) if not body]
    assert not missing, f"dwc3: not found: {', '.join(missing)}"
    # from the driver's set-up, only what it does for this work before others can use the gadget
    before = re.search(r"^int dwc3_gadget_init\(.*?usb_add_gadget\(", gadget, re.M | re.S).group()
    set_up = re.findall(r"^\t(?:INIT_WORK\(&dwc->erratic_work,.*|dwc->erratic_\w+ = .*);$", before, re.M)
    bodies.append("static void set_up_work(struct dwc3 *dwc)\n{\n\t(void)dwc;\n" + "\n".join(set_up) + "\n}\n")
    c, program = out / "erratic-errors.c", out / "erratic-errors"
    c.write_text("#include <stddef.h>\n" + MODEL.replace("@DEFINES@", defines).replace("@TYPES@", types)
                 .replace("@CODE@", "\n".join(bodies)))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-pthread", "-fsanitize=address,undefined", str(c), "-o", str(program)], check=True)
    try:
        sys.exit(subprocess.run([str(program)], timeout=60).returncode)
    except subprocess.TimeoutExpired:
        sys.exit("FAIL: the model hangs: a lock left held, or never taken?")


if __name__ == "__main__":
    main()
