#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3 disconnects and connects again when erratic errors come in a row (ncm-patches/0014).

Usage: test-erratic-errors.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own event dispatch and restart against made-up streams of events, with a clock of its own. The
times are those of a traced loss: the first error 2.06 ms after the host's last request, then one each 4.375 ms, and a
healthy reset reported after 3.7 ms, its end 61.6 ms later. Wanted:
  - after 64 errors in a row, one disconnect and one connect, in this order and with the lock free;
  - none after fewer, and none when any other event came between them: a reset, a request, a packet of a stream;
  - none in a healthy reset, even with an error at each moment that could have one, nor when the plug is pulled;
  - at most 3 restarts in any 60 s, however long the errors go on, and more of them after that;
  - none when the errors ended before the work ran, when the gadget is switched off, or during the driver's own recovery;
  - a gadget switched off while the work runs stays off;
  - a controller that does not halt in time connected all the same.
The model calls the work when the case says so; it has no other CPU. What a real controller does at the disconnect, and
whether that brings the host back, it cannot say.
Needs a C compiler. Exits nonzero on failure.
"""
from pathlib import Path
import re
import subprocess
import sys

MODEL = r"""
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
@DEFINES@
@TYPES@
struct work_struct { int unused; };
struct mutex { int held; };
typedef struct { int held; } spinlock_t;
struct dwc3 {
	void *dev; int irq_gadget; spinlock_t lock; struct mutex connect_mutex; struct work_struct erratic_work;
	enum dwc3_err_state err_state; bool softconnect, pullups_connected;
	u32 erratic_errors, erratic_restarts; ktime_t erratic_slots[DWC3_ERRATIC_RESTARTS]; bool erratic_restarting;
};

static int64_t now;                     /* ns */
static char line[200], said[64];
static int lines, asked, halt_fails;
static struct dwc3 dwc;
static ktime_t ktime_get(void) { return now; }
static char switched_off_in;            /* the step in which the user switches the gadget off */
static void say(char c) { size_t n = strlen(said); if (n + 1 < sizeof(said)) said[n] = c, said[n + 1] = 0; }
#define spin_lock_irqsave(l, flags) do { (flags) = 0; if ((l)->held++) say('L'); } while (0)
#define spin_unlock_irqrestore(l, flags) do { (void)(flags); (l)->held--; } while (0)
static void mutex_lock(struct mutex *m) { if (m->held++ || dwc.lock.held) say('L'); }
static void mutex_unlock(struct mutex *m) { m->held--; }
enum { system_dfl_wq };
static void queue_work(int wq, struct work_struct *work) { (void)wq; (void)work; asked++; }

/* a step of the restart: with the pull-up's mutex, without the lock */
static void step(char c)
{
	if (dwc.lock.held || !dwc.connect_mutex.held)
		say('L');
	say(c);
	/* dwc3_gadget_pullup(): the wish first; it waits for the mutex only when the controller runs */
	if (switched_off_in == c)
		dwc.softconnect = false;
}
static int dwc3_gadget_soft_disconnect(struct dwc3 *dwc)
{
	if (!dwc->pullups_connected)
		return 0;
	step('d');
	dwc->pullups_connected = false;
	return halt_fails ? -ETIMEDOUT : 0;
}
static int dwc3_gadget_soft_connect(struct dwc3 *dwc) { step('c'); dwc->pullups_connected = true; return 0; }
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
@CODE@

#define US 1000LL
#define MS 1000000LL
#define PERIOD (4375 * US)              /* from one erratic error to the next */
static int64_t restarts_at[64];
static int cases, failed;

static void begin(void)
{
	memset(&dwc, 0, sizeof(dwc));
	dwc.softconnect = dwc.pullups_connected = true;
	now = 7 * MS;                   /* soon after the boot */
	lines = asked = halt_fails = switched_off_in = 0;
	line[0] = said[0] = 0;
}
static void event(u32 raw)
{
	union dwc3_event event = { .raw = raw };

	/* as the interrupt thread calls it */
	dwc.lock.held = 1;
	dwc3_process_event_entry(&dwc, &event);
	dwc.lock.held = 0;
}
static void device_event(int what) { event(1 | what << 8); }
static void stream_event(int ep) { event(ep << 1 | DWC3_DEPEVT_XFERINPROGRESS << 6); }
static void work(void)
{
	if (asked) {
		if (asked <= 64)
			restarts_at[asked - 1] = now;
		dwc3_erratic_work(&dwc.erratic_work);
	}
}
static void errors(int n)
{
	for (; n > 0; n--) {
		now += PERIOD;
		device_event(DWC3_DEVICE_EVENT_ERRATIC_ERROR);
	}
}

/* said: d disconnected, g the functions told, i no event in hand, c connected, L a lock held or missing */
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
	else if (dwc.pullups_connected != dwc.softconnect)
		why = "not connected as the user wants it";
	cases++;
	failed += why != NULL;
	printf("%s: %s: \"%s\" asked %d times%s%s\n", why ? "FAIL" : "PASS", name, said, asked, why ? ": " : "",
	       why ? why : "");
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
	int64_t from;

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
	now += 100 * MS;
	device_event(DWC3_DEVICE_EVENT_RESET);
	device_event(DWC3_DEVICE_EVENT_CONNECT_DONE);
	errors(63);
	want("the host is back, a few errors later on", "dgic", 1);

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
	want("the plug pulled 1000 times", "", 0);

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
	switched_off_in = 'g';
	work();
	want("switched off after the disconnect", "dgi", 1);

	begin();
	errors(64);
	switched_off_in = 'c';
	work();
	want("switched off during the connect", "dgicd", 1);

	begin();
	halt_fails = 1;
	errors(64);
	work();
	want("the controller does not halt in time", "dgic", 1);

	begin();
	dwc.err_state = DWC3_ERR_RECOVERY;
	errors(200);
	want("the driver's own recovery is under way", "", 0);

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
    parts = ("dwc3_gadget_erratic_error_interrupt", "dwc3_gadget_interrupt", "dwc3_process_event_entry",
             "dwc3_erratic_errors_go_on", "dwc3_erratic_restart", "dwc3_erratic_work")
    gadget = (dwc3 / "gadget.c").read_text()
    bodies = [function(gadget, part) for part in parts]
    missing = [part for part, body in zip(parts, bodies) if not body]
    assert not missing, f"dwc3: not found: {', '.join(missing)}"
    c, program = out / "erratic-errors.c", out / "erratic-errors"
    c.write_text("#include <stddef.h>\n" + MODEL.replace("@DEFINES@", defines).replace("@TYPES@", types)
                 .replace("@CODE@", "\n".join(bodies)))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-fsanitize=address,undefined", str(c), "-o", str(program)], check=True)
    sys.exit(subprocess.run([str(program)]).returncode)


if __name__ == "__main__":
    main()
