#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3 arms ep0's next SETUP in the thread that started the status stage (ncm-patches/0013).

Usage: test-ep0-status.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own event loop and ep0 functions against a model controller with a clock of its own. The model
writes events into the ring, and ends a status stage a given time after its TRB was started. Wanted:
  - a status stage that ends within 50 us: the SETUP TRB armed before any other event is served;
  - one that ends later in the batch: armed after the event that was in hand;
  - one that ends after the batch: armed once, when its event has its turn;
  - a device event, or another event of ep0, that came first: ends the wait and is handled first;
  - each end of a status stage handled once, and every other event once and in its order;
  - the end of a data stage left to its turn, and no old transfer of ep0-in marked as started afterwards;
  - the interrupt masked for the whole batch, and a broken event count not used.
The model has no lock, no other CPU and no real time. It says nothing of how soon a real host ends a status stage,
and nothing of what the driver does after a reset: the model's restart of ep0 is simpler than the driver's.
Needs a C compiler. Exits nonzero on failure.
"""
from pathlib import Path
import re
import subprocess
import sys

MODEL = r"""
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int64_t s64;
typedef uint64_t u64;
typedef int64_t ktime_t;
typedef uint64_t dma_addr_t;
typedef u32 __le32;
typedef int irqreturn_t;
enum { IRQ_NONE, IRQ_HANDLED, IRQ_WAKE_THREAD };
#define BIT(n) (1u << (n))
#define __packed __attribute__((packed))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define lower_32_bits(x) ((u32)(x))
#define upper_32_bits(x) ((u32)((x) >> 32))
#define list_empty(l) (!*(l))
#define WARN(...) do { } while (0)
#define WARN_ON_ONCE(x) (void)(x)
#define dev_err(dev, ...) do { (void)(dev); say('E'); } while (0)
#define dev_warn(dev, ...) dev_err(dev)
#define wmb() do { } while (0)
#define complete(x) do { (void)(x); } while (0)
#define trace_dwc3_complete_trb(...) do { } while (0)
#define trace_dwc3_prepare_trb(...) do { } while (0)
#define trace_dwc3_event(...) do { } while (0)
#define usb_gadget_set_state(...) do { } while (0)
#define USB_STATE_CONFIGURED 0
enum { EP0_UNCONNECTED, EP0_SETUP_PHASE, EP0_DATA_PHASE, EP0_STATUS_PHASE };
enum { DWC3_EP0_UNKNOWN, DWC3_EP0_COMPLETE, DWC3_EP0_NRDY_DATA, DWC3_EP0_NRDY_STATUS };
@DEFINES@
@TYPES@
struct dwc3;
struct dwc3_event_buffer {
	void *buf, *cache; unsigned int length, lpos, end, taken, count, flags; dma_addr_t dma; struct dwc3 *dwc;
};
struct dwc3_trb { u32 bpl, bph, size, ctrl; };
struct dwc3_request { int unused; };
struct dwc3_ep { struct dwc3 *dwc; u32 flags; u8 number, resource_index; u32 trb_enqueue; int pending_list; };
struct dwc3_gadget_ep_cmd_params { u32 param2, param1, param0; };
struct dwc3 {
	void *dev, *gadget; int ep0_in_setup; struct dwc3_trb trbs[2], *ep0_trb; dma_addr_t ep0_trb_addr;
	struct dwc3_ep *eps[32]; struct dwc3_event_buffer *ev_buf; int ep0state, ep0_next_event;
	bool setup_packet_pending, three_stage_setup, ep0_expect_in, delayed_status, test_mode;
	bool softconnect, connected;
	int test_mode_nr; u32 imod_interval, erratic_errors;
};

/* the clock, in ns: a register access takes 200 ns */
static int64_t now, armed_at, started_at, status_ends_after;
static int64_t stolen;                  /* preempted for so long, in the wait's first look at the clock */
static int steal_in;
static char said[256];
static void say(char c) { size_t n = strlen(said); if (n + 1 < sizeof(said)) said[n] = c, said[n + 1] = 0; }
static ktime_t ktime_get(void)
{
	now += 50;
	if (steal_in && !--steal_in)
		now += stolen;
	return now;
}
#define ktime_add_us(t, us) ((t) + (us) * 1000LL)
#define ktime_before(a, b) ((a) < (b))
#define cpu_relax() do { now += 50; } while (0)

/* the controller: a ring of events, and what it will write next */
#define RING 64
static u32 ring[RING / 4], cache[RING / 4];
static unsigned int put, count, masked;
static struct { int64_t at; u32 raw; } due[16];
static int dues;
static u32 broken_count;                /* read once, in the wait: more than the ring holds */
static u32 ep_event(int ep, int what, int status) { return ep << 1 | what << 6 | status << 12; }
static u32 dev_event(int what) { return 1 | what << 8; }
static void later(int64_t at, u32 raw) { due[dues].at = at; due[dues++].raw = raw; }
static void controller(void)
{
	for (;;) {
		int next = -1;

		for (int i = 0; i < dues; i++)
			if (due[i].at <= now && (next < 0 || due[i].at < due[next].at))
				next = i;
		if (next < 0)
			return;
		ring[put / 4] = due[next].raw;
		put = (put + 4) % RING;
		count += 4;
		for (dues--; next < dues; next++)
			due[next] = due[next + 1];
	}
}
static u32 dwc3_readl(struct dwc3 *dwc, u32 reg)
{
	(void)dwc;
	now += 200;
	controller();
	if (reg != DWC3_GEVNTCOUNT(0))
		return 0;
	if (broken_count && started_at) {
		u32 value = broken_count;

		broken_count = 0;
		return value;
	}
	return count | DWC3_GEVNTCOUNT_EHB;     /* a bit beside the count */
}
static void dwc3_writel(struct dwc3 *dwc, u32 reg, u32 value)
{
	(void)dwc;
	now += 200;
	if (reg == DWC3_GEVNTCOUNT(0)) {
		/* what is acknowledged may be written over: with what no driver should read */
		for (u32 i = 0; i < (value & DWC3_GEVNTCOUNT_MASK); i += 4)
			ring[(put + RING - count + i) % RING / 4] = 0xffffffff;
		count -= value & DWC3_GEVNTCOUNT_MASK;
	}
	else if (reg == DWC3_GEVNTSIZ(0))
		masked = !!(value & DWC3_GEVNTSIZ_INTMASK);
}
static bool start_fails;
static int dwc3_send_gadget_ep_cmd(struct dwc3_ep *dep, unsigned int cmd, struct dwc3_gadget_ep_cmd_params *params)
{
	u32 type = DWC3_TRBCTL_TYPE(dep->dwc->ep0_trb->ctrl);

	(void)params;
	(void)cmd;
	now += 2000;
	if (type == DWC3_TRBCTL_CONTROL_SETUP) {
		say('A');
		armed_at = now;
	} else {
		say('s');
		if (start_fails)
			return -22;
		started_at = now;
		steal_in = 2;                   /* the first gives the deadline */
		if (status_ends_after >= 0)
			later(now + status_ends_after, ep_event(dep->number, DWC3_DEPEVT_XFERCOMPLETE, 0));
	}
	dep->flags |= DWC3_EP_TRANSFER_STARTED;
	return 0;
}
#define next_request(l) ((struct dwc3_request *)(l))
static void dwc3_gadget_giveback(struct dwc3_ep *dep, struct dwc3_request *req, int status)
{
	(void)req;
	(void)status;
	dep->pending_list = 0;
	now += 1000;
}
static int dwc3_gadget_set_test_mode(struct dwc3 *dwc, int mode) { (void)dwc; (void)mode; return 0; }
static void dwc3_stop_active_transfer(struct dwc3_ep *dep, bool force, bool interrupt)
{ (void)dep; (void)force; (void)interrupt; }
static void dwc3_remove_requests(struct dwc3 *dwc, struct dwc3_ep *dep, int status)
{ (void)dwc; (void)dep; (void)status; }
static void dwc3_ep0_out_start(struct dwc3 *dwc);
void dwc3_ep0_serve_status(struct dwc3 *dwc, unsigned int wait_us);
/*
 * Arms a SETUP at once. The driver's own starts no new transfer while the status stage's is still marked as started:
 * the reset cases show what is handled first, not what the driver does after a reset.
 */
static void dwc3_ep0_stall_and_restart(struct dwc3 *dwc)
{
	say('!');
	dwc->eps[0]->flags &= ~DWC3_EP_TRANSFER_STARTED;
	dwc->eps[1]->flags &= ~DWC3_EP_TRANSFER_STARTED;
	dwc->ep0state = EP0_SETUP_PHASE;
	dwc3_ep0_out_start(dwc);
}
static void dwc3_ep0_inspect_setup(struct dwc3 *dwc, const struct dwc3_event_depevt *event)
{ (void)event; say('S'); dwc->ep0state = EP0_DATA_PHASE; dwc->ep0_next_event = DWC3_EP0_NRDY_STATUS; }
static void dwc3_ep0_complete_data(struct dwc3 *dwc, const struct dwc3_event_depevt *event)
{ (void)event; say('D'); dwc->ep0_next_event = DWC3_EP0_NRDY_STATUS; }
#define dwc3_ep0_end_control_data(dwc, dep) (void)(dep)
/* a bus reset, as far as ep0 is concerned */
static void dwc3_gadget_interrupt(struct dwc3 *dwc, const struct dwc3_event_devt *event)
{
	(void)event;
	say('R');
	if (dwc->ep0state != EP0_SETUP_PHASE)
		dwc3_ep0_stall_and_restart(dwc);
}
/* every other endpoint: what the audio's and the network's completions cost */
static void other_endpoint(int ep)
{
	say('0' + ep);
	if (!masked)
		say('M');
	now += 13000;
}
@CODE@

static struct dwc3 dwc;
static struct dwc3_event_buffer evt;
static struct dwc3_ep eps[2];
static int cases, failed;

static void begin(unsigned int at, int64_t ends_after_us)
{
	memset(&dwc, 0, sizeof(dwc));
	memset(eps, 0, sizeof(eps));
	memset(ring, 0xff, sizeof(ring));
	evt = (struct dwc3_event_buffer){ .buf = ring, .cache = cache, .length = RING, .lpos = at, .taken = RING,
					 .dwc = &dwc };
	dwc.ep0_trb = dwc.trbs;
	dwc.ev_buf = &evt;
	dwc.three_stage_setup = dwc.ep0_expect_in = dwc.softconnect = dwc.connected = true;
	dwc.ep0state = EP0_DATA_PHASE;
	dwc.ep0_next_event = DWC3_EP0_NRDY_STATUS;
	for (int i = 0; i < 2; i++) {
		eps[i] = (struct dwc3_ep){ .dwc = &dwc, .flags = DWC3_EP_ENABLED, .number = i };
		dwc.eps[i] = &eps[i];
	}
	put = at;
	count = masked = dues = 0;
	status_ends_after = ends_after_us < 0 ? -1 : ends_after_us * 1000;
	armed_at = started_at = stolen = steal_in = 0;
	broken_count = 0;
	start_fails = false;
	said[0] = 0;
}

/* both halves of the interrupt, until the ring is empty; a wake-up takes 5 us */
static void run(void)
{
	for (int round = 0; round < 40; round++) {
		if (dwc3_check_event_buf(&evt) == IRQ_WAKE_THREAD) {
			now += 5000;
			dwc3_process_event_buf(&evt);
		} else if (dues) {
			now += 5000;
		} else {
			return;
		}
	}
	say('?');
}

#define NRDY_STATUS(ep) ep_event(ep, DWC3_DEPEVT_XFERNOTREADY, DEPEVT_STATUS_CONTROL_STATUS)
#define OTHER(ep) ep_event(ep, DWC3_DEPEVT_XFERINPROGRESS, 0)
#define RESET dev_event(1)

/*
 * said: s status started, + its end taken in the wait, w waited in vain, l its end taken by a look between events,
 * A SETUP armed, S SETUP seen, R reset, ! stall, 2..9 another endpoint's event, M the interrupt open during a batch
 */
static void want(const char *name, const char *order, int64_t armed_us)
{
	int64_t took = (armed_at - started_at) / 1000;
	const char *armed = strrchr(said, 'A'), *seen = strrchr(said, 'S'), *why = NULL;
	bool waiting = armed && (!seen || armed > seen);        /* a SETUP TRB armed, its SETUP not yet come */

	if (strcmp(said, order))
		why = "not this order";
	else if (armed_us && took > armed_us)
		why = "armed too late";
	else if (evt.taken != RING)
		why = "an event is still to be skipped";
	else if (evt.lpos != put || count || masked)
		why = "the ring is not empty and open";
	else if (eps[1].flags & DWC3_EP_TRANSFER_STARTED || (waiting && !(eps[0].flags & DWC3_EP_TRANSFER_STARTED)))
		why = "the wrong transfer is marked as started";
	cases++;
	failed += why != NULL;
	printf("%s: %s: %s, wanted %s, armed %lld us after the start%s%s\n",
	       why ? "FAIL" : "PASS", name, said, order, (long long)took,
	       why ? ": " : "", why ? why : "");
}

int main(void)
{
	/* every place of the ring, so that the batch and the events behind it wrap */
	for (unsigned int at = 0; at < RING; at += 4) {
		begin(at, 5);
		later(now, OTHER(2)); later(now, NRDY_STATUS(0)); later(now, OTHER(3)); later(now, OTHER(4));
		run();
		want("ends after 5 us, two events left in the batch", "2s+A34", 10);

		begin(at, 6);
		later(now, NRDY_STATUS(0)); later(now + 4000, OTHER(5)); later(now + 5000, OTHER(6));
		run();
		want("others' events written before it", "s+A56", 11);

		begin(at, 45);
		later(now, NRDY_STATUS(0)); later(now, OTHER(3));
		run();
		want("ends after 45 us: still in the wait", "s+A3", 50);

		begin(at, 90);
		later(now, NRDY_STATUS(0)); later(now, OTHER(3));
		run();
		want("ends after 90 us: in its turn", "sw3A", 0);

		begin(at, 60);
		later(now, NRDY_STATUS(0)); later(now, OTHER(2)); later(now, OTHER(3)); later(now, OTHER(4));
		run();
		want("ends after 60 us, during the batch's second event", "sw2lA34", 75);

		/* a function's late answer brings the end into the batch itself; so does an end between two batches */
		begin(at, 0);
		dwc.ep0state = EP0_STATUS_PHASE;
		later(now, OTHER(2)); later(now, OTHER(3)); later(now, OTHER(4));
		__dwc3_ep0_do_control_status(&dwc, &eps[1]);
		run();
		want("the end is the last event of the batch", "s2lA34", 25);
	}

	begin(8, 4);
	dwc.three_stage_setup = false;
	later(now, NRDY_STATUS(1)); later(now, OTHER(3));
	run();
	want("a two-stage request, status on ep0in", "s+A3", 10);

	begin(8, 4);
	dwc.three_stage_setup = false;
	later(now, NRDY_STATUS(1)); later(now, OTHER(3)); later(now + 100000, ep_event(0, DWC3_DEPEVT_XFERCOMPLETE, 0));
	later(now + 200000, NRDY_STATUS(1)); later(now + 200000, OTHER(4));
	run();
	want("a second request after a two-stage one", "s+A3Ss+A4", 10);

	begin(0, 5);
	dwc.ep0_next_event = DWC3_EP0_COMPLETE;
	eps[1].flags |= DWC3_EP_TRANSFER_STARTED;
	later(now, OTHER(2)); later(now, OTHER(3)); later(now, ep_event(1, DWC3_DEPEVT_XFERCOMPLETE, 0));
	run();
	want("the end of a data stage: in its turn", "23D", 0);

	/* an end that comes after a reset belongs to the new SETUP TRB, as without the patch */
	begin(0, 5);
	later(now, NRDY_STATUS(0)); later(now, OTHER(3)); later(now, RESET);
	run();
	want("a reset left in the batch", "sw3R!AS", 20);

	begin(0, 8);
	later(now, NRDY_STATUS(0)); later(now + 3500, RESET);
	run();
	want("a reset written before the end", "swR!AS", 12);

	begin(0, 30);
	later(now, NRDY_STATUS(0)); later(now, OTHER(2)); later(now, OTHER(3)); later(now + 25000, RESET);
	run();
	want("a reset written before a later end", "sw23R!AS", 60);

	begin(0, 3);
	later(now, NRDY_STATUS(0)); later(now + 40000, RESET);
	run();
	want("a reset after the end", "s+AR", 8);

	begin(0, 5);
	later(now, NRDY_STATUS(0)); later(now + 2000, ep_event(0, DWC3_DEPEVT_EPCMDCMPLT, 0));
	run();
	want("another event of ep0 first", "swlA", 12);

	begin(0, 30);
	stolen = 200000;
	later(now, NRDY_STATUS(0)); later(now, OTHER(3));
	run();
	want("preempted for 200 us in the wait", "s+A3", 215);

	/* a broken count must not lead to an old event: the look stops, the end has its turn */
	begin(0, 90);
	ring[2] = ep_event(0, DWC3_DEPEVT_XFERCOMPLETE, 0);
	broken_count = RING + 4;
	later(now, NRDY_STATUS(0)); later(now, OTHER(3));
	run();
	want("the count is broken", "sw3A", 0);

	begin(0, 5);
	dwc.delayed_status = true;
	later(now, NRDY_STATUS(0)); later(now, OTHER(3));
	run();
	want("the function answers later", "3", 0);

	begin(0, 5);
	dwc.ep0state = EP0_STATUS_PHASE;
	later(now, OTHER(2)); later(now, OTHER(3));
	__dwc3_ep0_do_control_status(&dwc, &eps[1]);
	run();
	want("the function has answered, the end comes during a batch", "s2lA3", 25);

	begin(0, 0);
	dwc.ep0state = EP0_STATUS_PHASE;
	later(now, OTHER(2)); later(now, OTHER(3)); later(now, RESET);
	__dwc3_ep0_do_control_status(&dwc, &eps[1]);
	run();
	want("the end is in the batch, behind a reset", "s23R!AS", 0);

	begin(0, 5);
	dwc.ep0state = EP0_SETUP_PHASE;
	eps[0].flags |= DWC3_EP_TRANSFER_STARTED;
	later(now, OTHER(2)); later(now, OTHER(3)); later(now + 7000, ep_event(0, DWC3_DEPEVT_XFERCOMPLETE, 0));
	run();
	want("a SETUP comes during a batch: in its turn", "23S", 0);

	/* no controller should send this; the driver then does what it did without the patch */
	begin(0, 5);
	later(now, NRDY_STATUS(0)); later(now + 2000, ep_event(1, DWC3_DEPEVT_XFERCOMPLETE, 0));
	run();
	want("the end of ep0's other direction first", "swS", 0);

	begin(0, 5);
	start_fails = true;
	later(now, NRDY_STATUS(0)); later(now, OTHER(3));
	run();
	want("the status stage does not start", "sE3", 0);

	/* three requests back to back; the SETUP's own end must not be taken for the skipped event */
	begin(52, 5);
	for (int i = 0; i < 3; i++) {
		later(now + 100000 * i, NRDY_STATUS(0));
		later(now + 100000 * i, OTHER(3));
		later(now + 100000 * i + 50000, ep_event(0, DWC3_DEPEVT_XFERCOMPLETE, 0));
	}
	run();
	want("three requests back to back", "s+A3Ss+A3Ss+A3S", 10);

	/* the ring set up again while an event was still to be skipped */
	begin(0, 60);
	evt.taken = 4;                          /* where the end of the status stage will be */
	dwc3_event_buffers_setup(&dwc);
	later(now, NRDY_STATUS(0));
	put = 0;
	run();
	want("the ring set up again", "swA", 0);

	begin(0, 60);
	evt.taken = 20;
	later(now, NRDY_STATUS(0));
	run();
	evt.taken = evt.taken == 20 ? RING : 0;
	want("another place is to be skipped", "swA", 0);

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
    names = ("DWC3_GEVNT", "DWC3_DEPCMD", "DWC3_DEPEVT_", "DEPEVT_", "DWC3_TRB", "DWC3_EVENT_", "DWC3_EP_",
             "DWC3_EP0_STATUS_WAIT_US", "DWC3_DEV_IMOD", "DWC3_ENDPOINTS_NUM")
    defines = "\n".join(re.findall(rf"^#define (?:{'|'.join(names)})(?:.*\\\n)*.*$", header, re.M))
    types = "\n".join(re.search(rf"^{t} \{{.*?^\}}[^\n]*;\n", header, re.M | re.S).group()
                      for t in ("struct dwc3_event_type", "struct dwc3_event_depevt", "struct dwc3_event_devt",
                                "struct dwc3_event_gevt", "union dwc3_event"))
    parts = (("ep0.c", "dwc3_ep0_prepare_one_trb"), ("ep0.c", "dwc3_ep0_start_trans"), ("ep0.c", "dwc3_ep0_out_start"),
             ("ep0.c", "dwc3_ep0_complete_status"), ("ep0.c", "dwc3_ep0_xfer_complete"),
             ("ep0.c", "dwc3_ep0_start_control_status"), ("ep0.c", "__dwc3_ep0_do_control_status"),
             ("ep0.c", "dwc3_ep0_do_control_status"), ("gadget.c", "dwc3_event_concerns_ep0"),
             ("gadget.c", "dwc3_event_ends_ep0_transfer"), ("gadget.c", "dwc3_gadget_find_ep0_status"),
             ("gadget.c", "dwc3_gadget_take_ep0_status"), ("ep0.c", "dwc3_ep0_serve_status"), ("ep0.c", "dwc3_ep0_xfernotready"), ("ep0.c", "dwc3_ep0_interrupt"),
             ("gadget.c", "dwc3_process_event_entry"), ("gadget.c", "dwc3_process_event_buf"),
             ("core.c", "dwc3_event_buffers_setup"))
    bodies = [function((dwc3 / name).read_text(), part) for name, part in parts]
    missing = [part for (_, part), body in zip(parts, bodies) if not body]
    assert not missing, f"dwc3: not found: {', '.join(missing)}"
    code = "\n".join(bodies)
    # the top half without its power management and its check of a broken count
    top = function((dwc3 / "gadget.c").read_text(), "dwc3_check_event_buf")
    top = re.sub(r"\tif \(pm_runtime_suspended.*?^\t\}\n", "", top, flags=re.M | re.S)
    top = re.sub(r"\tif \(count > evt->length\).*?^\t\}\n", "", top, flags=re.M | re.S)
    # endpoints but ep0 go to the model; the driver's own dispatch of them needs the whole gadget
    dispatch = ("static void dwc3_endpoint_interrupt(struct dwc3 *dwc, const struct dwc3_event_depevt *event)\n"
                "{\n\tif (event->endpoint_number <= 1)\n\t\tdwc3_ep0_interrupt(dwc, event);\n"
                "\telse\n\t\tother_endpoint(event->endpoint_number);\n}\n")
    code = code.replace("static void dwc3_process_event_entry", dispatch + "static void dwc3_process_event_entry")
    # the model says how each end was taken
    told = ("static bool told_take(struct dwc3 *dwc, unsigned int wait_us, union dwc3_event *end)\n"
            "{\n\tbool taken = dwc3_gadget_take_ep0_status(dwc, wait_us, end);\n\n"
            "\tif (taken || wait_us)\n\t\tsay(!taken ? 'w' : wait_us ? '+' : 'l');\n\treturn taken;\n}\n"
            "#define dwc3_gadget_take_ep0_status told_take\n")
    code = code.replace("void dwc3_ep0_serve_status", told + "void dwc3_ep0_serve_status")
    code = code.replace("\nvoid dwc3_ep0_out_start", "\nstatic void dwc3_ep0_out_start")
    c, program = out / "ep0-status.c", out / "ep0-status"
    c.write_text(MODEL.replace("@DEFINES@", defines).replace("@TYPES@", types)
                 .replace("@CODE@", code + top))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-fsanitize=address,undefined", "-fno-sanitize=shift", str(c), "-o", str(program)], check=True)
    sys.exit(subprocess.run([str(program)]).returncode)


if __name__ == "__main__":
    main()
