#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3's wait after an End Transfer sent without the completion interrupt (ncm-patches/0011).

Usage: test-end-transfer.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own functions against a model controller with a clock of its own: the soft reset of the gadget's
start, then the endpoint's disable, from __dwc3_gadget_ep_disable() down to the command. As TI's manual has it, the
reset clears GUCTL2, and CmdAct tells the command's end only while GUCTL2.Rst_actbitlater is set, from DWC_usb3 3.10a
on. Otherwise CmdAct clears at once. The model knows when the controller has really finished with the buffers. Wanted:
  - no request given back before that moment, or before 1 ms, whichever comes first;
  - with the mode set, one given back within 5 us of that moment;
  - with the mode bit found clear, the full 1 ms;
  - a warning naming the endpoint when CmdAct is still set after 1 ms, and none otherwise.
A stop with the completion interrupt, as the audio's when the host closes a stream, reads CmdAct too. Wanted: no request
given back by it, the lock held no longer than the command or 5000 reads, and the interrupt awaited if it completed.
The model has no lock, no other CPU and no interrupt. It says nothing of how long a real controller takes.
Needs a C compiler. Exits nonzero on failure.
"""
from pathlib import Path
import re
import subprocess
import sys

MODEL = r"""
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef int64_t ktime_t;
#define BIT(n) (1u << (n))
#define EINVAL 22
#define EAGAIN 11
#define ESHUTDOWN 108
#define ETIMEDOUT 110
#define unlikely(x) (x)
#define dev_WARN(...) do { } while (0)
#define dev_warn(...) do { } while (0)
#define dev_err_ratelimited(...) do { } while (0)
#define dev_warn_ratelimited(dev, ...) ((void)(dev), snprintf(warning, sizeof(warning), __VA_ARGS__))
#define trace_dwc3_gadget_ep_cmd(...) do { } while (0)
#define trace_dwc3_gadget_ep_disable(...) do { } while (0)
#define usb_endpoint_xfer_isoc(d) ((void)(d), false)
#define USB_SPEED_HIGH 3
enum { EP0_UNCONNECTED, EP0_SETUP_PHASE, EP0_DATA_PHASE, EP0_STATUS_PHASE };
struct usb_endpoint_descriptor { int unused; };
struct usb_ep { const struct usb_endpoint_descriptor *desc; const void *comp_desc; };
struct usb_gadget { int speed; };
struct dwc3 {
	u32 ip, revision, current_dr_role; int ep0state; bool delayed_status; void *dev; struct usb_gadget *gadget;
};
struct dwc3_request { bool queued; };
struct dwc3_ep {
	struct usb_ep endpoint; struct dwc3 *dwc; u32 flags; u8 number, type, resource_index;
	bool stream_capable, direction;
	const char *name; struct dwc3_request started_list, pending_list, cancelled_list;
};
struct dwc3_gadget_ep_cmd_params { u32 param2, param1, param0; };
#define list_empty(l) (!(l)->queued)
#define next_request(l) (l)
#define __dwc3_gadget_ep_set_halt(...) do { } while (0)

/* the clock, in ns: a register access takes 200 ns */
static int64_t now, clears_at, done_at, resumed_at, given_at, stolen;
static u32 depcmd[32], phycfg, guctl2, dctl, dalepena;
static int given;
static char warning[128];
static ktime_t ktime_get(void) { return now; }
#define ktime_add_ms(t, ms) ((t) + (ms) * 1000000LL)
#define ktime_before(a, b) ((a) < (b))
#define mdelay(n) (now += (n) * 1000000LL)
#define msleep(n) mdelay(n)
static void udelay(int us) { now += us * 1000LL + stolen; stolen = 0; }   /* stolen: preempted here, once */
@DEFINES@
static int64_t takes_ns;                /* from the command until the controller is done */
static int active = -1;                 /* the endpoint whose command is under way */
static u32 dwc3_readl(struct dwc3 *dwc, u32 reg)
{
	(void)dwc;
	now += 200;
	for (int ep = 0; ep < 32; ep++)
		if (reg == DWC3_DEPCMD(ep))
			return ep == active && now < clears_at ? depcmd[ep] : depcmd[ep] & ~DWC3_DEPCMD_CMDACT;
	return reg == DWC3_GUSB2PHYCFG(0) ? phycfg : reg == DWC3_GUCTL2 ? guctl2 : reg == DWC3_DCTL ? dctl :
	       reg == DWC3_DALEPENA ? dalepena : 0;
}
static void dwc3_writel(struct dwc3 *dwc, u32 reg, u32 value)
{
	now += 200;
	for (int ep = 0; ep < 32; ep++) {
		if (reg != DWC3_DEPCMD(ep))
			continue;
		depcmd[ep] = value;
		active = ep;
		done_at = now + takes_ns;
		clears_at = DWC3_VER_IS_WITHIN(DWC3, 310A, ANY) && (guctl2 & DWC3_GUCTL2_RST_ACTBITLATER) ?
			    done_at : now + 1000;
	}
	if (reg == DWC3_GUSB2PHYCFG(0)) {
		if (value & DWC3_GUSB2PHYCFG_SUSPHY)
			resumed_at = now;
		phycfg = value;
	} else if (reg == DWC3_GUCTL2) {
		guctl2 = value;
	} else if (reg == DWC3_DALEPENA) {
		dalepena = value;
	} else if (reg == DWC3_DCTL) {
		if (value & DWC3_DCTL_CSFTRST)
			guctl2 = 0;
		dctl = value & ~DWC3_DCTL_CSFTRST;
	}
}
#define dwc3_gadget_dctl_write_safe(dwc, value) dwc3_writel(dwc, DWC3_DCTL, value)
static void dwc3_gadget_ep_get_transfer_index(struct dwc3_ep *dep) { (void)dep; }
/* the request's buffer is unmapped here, and its owner may free it */
static void dwc3_gadget_giveback(struct dwc3_ep *dep, struct dwc3_request *req, int status)
{
	(void)dep;
	(void)status;
	req->queued = false;
	given_at = now;
	given++;
}
@CODE@

static const struct core { const char *name; u32 ip, revision; bool tells; } cores[] = {
	{ "DWC_usb3 3.00a", DWC3_IP, DWC3_REVISION_300A, false },
	{ "DWC_usb3 3.10a", DWC3_IP, DWC3_REVISION_310A, true },
	{ "DWC_usb3 3.30b", DWC3_IP, 0x5533330b, true },            /* the AM62x's GSNPSID, by its manual */
	{ "DWC_usb31 1.90a", DWC31_IP, DWC31_REVISION_190A, false },
};
static int cases, failed;

static void disable_after_connect(const struct core *core, int number, int takes_us, bool lost, int preempted_us)
{
	static const struct usb_endpoint_descriptor desc;
	static const char *names[] = { "ep0out", "ep0in", "ep1out", "ep1in" };
	struct usb_gadget gadget = { USB_SPEED_HIGH };
	struct dwc3 dwc = { .ip = core->ip, .revision = core->revision, .current_dr_role = DWC3_GCTL_PRTCAP_DEVICE,
			    .ep0state = EP0_SETUP_PHASE, .gadget = &gadget };
	struct dwc3_ep dep = { .endpoint.desc = &desc, .dwc = &dwc, .number = number, .name = names[number],
			       .flags = DWC3_EP_ENABLED | DWC3_EP_TRANSFER_STARTED, .started_list.queued = true };
	bool tells = core->tells && !lost, late = tells && takes_us >= 1000;
	int64_t limit = tells && !late ? takes_us + 5 : 1005, start, least, held;
	const char *why = NULL;

	guctl2 = DWC3_GUCTL2_RST_ACTBITLATER;                     /* as the driver's start leaves it */
	if (dwc3_core_soft_reset(&dwc))
		why = "the reset failed";
	if (lost)
		guctl2 = 0;
	else if (!core->tells)
		guctl2 = DWC3_GUCTL2_RST_ACTBITLATER;             /* set, but without that meaning here */
	phycfg = DWC3_GUSB2PHYCFG_SUSPHY;
	takes_ns = takes_us * 1000LL;
	stolen = preempted_us * 1000LL;
	given = 0;
	warning[0] = 0;
	start = now;
	__dwc3_gadget_ep_disable(&dep);
	held = now - start;
	least = done_at < start + 1000000 ? done_at : start + 1000000;
	limit += preempted_us;
	if (why)
		;
	else if (given != 1)
		why = "the request is not given back once";
	else if (given_at < least)
		why = "given back while the controller used the buffer";
	else if (resumed_at < least)
		why = "the PHY may suspend before the command has completed";
	else if (!(phycfg & DWC3_GUSB2PHYCFG_SUSPHY))
		why = "the PHY's suspend bit is not put back";
	else if (held > limit * 1000)
		why = "held too long";
	else if (late ? strncmp(warning, dep.name, strlen(dep.name)) != 0 : warning[0] != 0)
		why = late ? "no warning that names the endpoint" : "a warning without cause";
	cases++;
	failed += why != NULL;
	printf("%s: %s %s, done after %d us%s%s: held %.1f us, at most %lld%s%s\n", why ? "FAIL" : "PASS", core->name,
	       dep.name, takes_us, lost ? ", mode bit clear" : "", preempted_us ? ", preempted" : "", held / 1e3,
	       (long long)limit, why ? ": " : "", why ? why : "");
}

/* the audio's requests taken back, and an isochronous endpoint run empty: End Transfer with the interrupt */
static void stop_after_connect(const struct core *core, int number, int takes_us, bool lost)
{
	static const struct usb_endpoint_descriptor desc;
	struct usb_gadget gadget = { USB_SPEED_HIGH };
	struct dwc3 dwc = { .ip = core->ip, .revision = core->revision, .current_dr_role = DWC3_GCTL_PRTCAP_DEVICE,
			    .ep0state = EP0_SETUP_PHASE, .gadget = &gadget };
	struct dwc3_ep dep = { .endpoint.desc = &desc, .dwc = &dwc, .number = number, .name = "ep",
			       .flags = DWC3_EP_ENABLED | DWC3_EP_TRANSFER_STARTED, .started_list.queued = true };
	bool tells = core->tells && !lost;
	int64_t limit = !tells ? 5 : takes_us < 1000 ? takes_us + 5 : 1005, start, held;
	const char *why = NULL;

	if (dwc3_core_soft_reset(&dwc))
		why = "the reset failed";
	if (lost)
		guctl2 = 0;
	takes_ns = takes_us * 1000LL;
	given = 0;
	start = now;
	dwc3_stop_active_transfer(&dep, false, true);
	held = now - start;
	if (why)
		;
	else if (given)
		why = "a request is given back";
	else if (held > limit * 1000)
		why = "held too long";
	else if ((!tells || takes_us < 1000) && !(dep.flags & DWC3_EP_END_TRANSFER_PENDING))
		why = "the interrupt is not awaited";
	cases++;
	failed += why != NULL;
	printf("%s: %s ep%d, stop with the interrupt, done after %d us%s: held %.1f us, at most %lld%s%s\n",
	       why ? "FAIL" : "PASS", core->name, number, takes_us, lost ? ", mode bit clear" : "", held / 1e3,
	       (long long)limit, why ? ": " : "", why ? why : "");
}

int main(void)
{
	static const int takes[] = { 1, 40, 900, 5000 };  /* us; 5000: held back by a Setup packet */

	for (unsigned int c = 0; c < sizeof(cores) / sizeof(cores[0]); c++)
		for (int number = 2; number <= 3; number++)
			for (int lost = 0; lost <= 1; lost++)
				for (unsigned int t = 0; t < sizeof(takes) / sizeof(takes[0]); t++)
					disable_after_connect(&cores[c], number, takes[t], lost, 0);
	disable_after_connect(&cores[2], 3, 40, false, 2000);   /* completed meanwhile: no warning */
	for (int lost = 0; lost <= 1; lost++)
		for (unsigned int t = 0; t < sizeof(takes) / sizeof(takes[0]); t++)
			stop_after_connect(&cores[2], 3, takes[t], lost);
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
    # the constants as the driver has them, a continued line whole
    names = ("DWC3_DEPCMD", "DWC3_DEP_BASE", "DEPEVT_TRANSFER_", "DWC3_GUSB2PHYCFG", "DWC3_GUCTL2", "DWC3_DCTL",
             "DWC3_DALEPENA", "DWC3_GTXFIFOPRIDEV", "DWC3_GCTL_PRTCAP", "DWC3_IP", "DWC31_IP", "DWC32_IP", "DWC3_VER_IS",
             "DWC3_REVISION_", "DWC31_REVISION_", "DWC3_EP_")
    defines = "\n".join(re.findall(rf"^#define (?:{'|'.join(names)})(?:.*\\\n)*.*$", header, re.M))
    # the driver's functions, each before its first caller; the first three only where the tree has them
    parts = (("core.c", "dwc3_enable_endxfer_polling"), ("gadget.c", "dwc3_wait_end_transfer"),
             ("gadget.c", "dwc3_gadget_set_tx_priority"),
             ("core.c", "dwc3_core_soft_reset"), ("gadget.c", "dwc3_send_gadget_ep_cmd"),
             ("gadget.c", "__dwc3_stop_active_transfer"), ("gadget.c", "dwc3_stop_active_transfer"),
             ("gadget.c", "dwc3_remove_requests"), ("gadget.c", "__dwc3_gadget_ep_disable"))
    bodies = [function((dwc3 / name).read_text(), part) for name, part in parts]
    missing = [part for (_, part), body in list(zip(parts, bodies))[3:] if not body]
    assert not missing, f"dwc3: not found: {', '.join(missing)}"
    c, program = out / "end-transfer.c", out / "end-transfer"
    c.write_text(MODEL.replace("@DEFINES@", defines).replace("@CODE@", "\n".join(bodies)))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-fsanitize=address,undefined", str(c), "-o", str(program)], check=True)
    sys.exit(subprocess.run([str(program)]).returncode)


if __name__ == "__main__":
    main()
