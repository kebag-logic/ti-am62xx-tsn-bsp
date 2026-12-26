#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3's wait after an End Transfer sent without the completion interrupt (ncm-patches/0011).

Usage: test-end-transfer.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles dwc3_send_gadget_ep_cmd() from the tree against a model controller with a clock of its own, and sends End
Transfer as usb_ep_disable() does, with dwc->lock held. The model knows when the controller has really finished with
the buffers; CmdAct tells it only from DWC_usb3 3.10a on. Wanted of every core: no return before that moment. Of a core
that tells it: a return within 5 us of it, and after 1 ms at the latest.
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
#define EINVAL 22
#define EAGAIN 11
#define ETIMEDOUT 110
#define unlikely(x) (x)
#define dev_WARN(...) do { } while (0)
#define trace_dwc3_gadget_ep_cmd(...) do { } while (0)
#define usb_endpoint_xfer_isoc(d) ((void)(d), false)
#define USB_SPEED_HIGH 3
struct usb_endpoint_descriptor { int unused; };
struct usb_ep { const struct usb_endpoint_descriptor *desc; };
struct usb_gadget { int speed; };
struct dwc3 { u32 ip, revision; void *dev; struct usb_gadget *gadget; };
struct dwc3_ep { struct usb_ep endpoint; struct dwc3 *dwc; u32 flags; u8 number; const char *name; };
struct dwc3_gadget_ep_cmd_params { u32 param2, param1, param0; };

/* the clock, in ns: a register access takes 200 ns */
static int64_t now, clears_at, done_at, resumed_at;
static u32 depcmd, phycfg;
static ktime_t ktime_get(void) { return now; }
#define ktime_add_ms(t, ms) ((t) + (ms) * 1000000LL)
#define ktime_before(a, b) ((a) < (b))
#define udelay(n) (now += (n) * 1000LL)
#define mdelay(n) (now += (n) * 1000000LL)
@DEFINES@
static int64_t clears_ns, done_ns;      /* from the command: CmdAct clears; the controller is done */
static u32 dwc3_readl(struct dwc3 *dwc, u32 reg)
{
	(void)dwc;
	now += 200;
	if (reg == DWC3_GUSB2PHYCFG(0))
		return phycfg;
	return reg == DWC3_DEPCMD(2) && now < clears_at ? depcmd : depcmd & ~DWC3_DEPCMD_CMDACT;
}
static void dwc3_writel(struct dwc3 *dwc, u32 reg, u32 value)
{
	(void)dwc;
	now += 200;
	if (reg == DWC3_DEPCMD(2)) {
		depcmd = value;
		clears_at = now + clears_ns;
		done_at = now + done_ns;
	} else if (reg == DWC3_GUSB2PHYCFG(0)) {
		if (value & DWC3_GUSB2PHYCFG_SUSPHY)
			resumed_at = now;
		phycfg = value;
	}
}
static void dwc3_gadget_ep_get_transfer_index(struct dwc3_ep *dep) { (void)dep; }
@CODE@

static const struct { const char *name; u32 ip, revision; bool tells; } cores[] = {
	{ "DWC_usb3 3.00a", DWC3_IP, DWC3_REVISION_300A, false },
	{ "DWC_usb3 3.10a", DWC3_IP, DWC3_REVISION_310A, true },
	{ "DWC_usb3 3.30a", DWC3_IP, DWC3_REVISION_330A, true },
	{ "DWC_usb31 1.90a", DWC31_IP, DWC31_REVISION_190A, false },
};

int main(void)
{
	static const int takes[] = { 1, 40, 900, 5000 };  /* us; 5000: held back by a Setup packet */
	static const struct usb_endpoint_descriptor desc;
	struct usb_gadget gadget = { USB_SPEED_HIGH };
	struct dwc3_gadget_ep_cmd_params params = { 0 };
	int failed = 0;

	for (unsigned int c = 0; c < sizeof(cores) / sizeof(cores[0]); c++) {
		for (unsigned int t = 0; t < sizeof(takes) / sizeof(takes[0]); t++) {
			struct dwc3 dwc = { cores[c].ip, cores[c].revision, NULL, &gadget };
			struct dwc3_ep dep = { { &desc }, &dwc, 0, 2, "ep1out" };
			int64_t limit, held, start = now;
			const char *why = NULL;
			int ret;

			done_ns = takes[t] * 1000LL;
			clears_ns = cores[c].tells ? done_ns : 1000;
			phycfg = DWC3_GUSB2PHYCFG_SUSPHY;
			ret = dwc3_send_gadget_ep_cmd(&dep, DWC3_DEPCMD_ENDTRANSFER, &params);
			held = now - start;
			limit = cores[c].tells && takes[t] < 1000 ? takes[t] + 5 : 1005;
			if (ret)
				why = "an error returned";
			else if (now < done_at && held < 1000000)
				why = "returned while the controller used the buffers";
			else if (resumed_at < done_at && resumed_at - start < 1000000)
				why = "the PHY may suspend before the command has completed";
			else if (!(phycfg & DWC3_GUSB2PHYCFG_SUSPHY))
				why = "the PHY's suspend bit is not put back";
			else if (held > limit * 1000)
				why = "the lock is held too long";
			printf("%s: %s, done after %d us: held %.1f us, at most %lld%s%s\n", why ? "FAIL" : "PASS",
			       cores[c].name, takes[t], held / 1e3, (long long)limit, why ? ": " : "", why ? why : "");
			failed |= why != NULL;
		}
	}
	return failed;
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
    names = ("DWC3_DEPCMD", "DWC3_DEP_BASE", "DEPEVT_TRANSFER_", "DWC3_GUSB2PHYCFG", "DWC3_IP", "DWC31_IP",
             "DWC3_VER_IS", "DWC3_REVISION_", "DWC31_REVISION_", "DWC3_EP_TRANSFER_STARTED")
    defines = "\n".join(re.findall(rf"^#define (?:{'|'.join(names)})(?:.*\\\n)*.*$", header, re.M))
    source = (dwc3 / "gadget.c").read_text()
    code = function(source, "dwc3_wait_end_transfer") + function(source, "dwc3_send_gadget_ep_cmd")
    assert "DWC3_DEPCMD_ENDTRANSFER" in code, "gadget.c: no dwc3_send_gadget_ep_cmd() found"
    # CmdAct tells the end only with this mode, set for the cores the wait relies on
    core = (dwc3 / "core.c").read_text()
    assert re.search(r"if \(DWC3_VER_IS_WITHIN\(DWC3, 310A, ANY\)\) \{\n\t\treg = dwc3_readl\(dwc, DWC3_GUCTL2\);\n"
                     r"\t\treg \|= DWC3_GUCTL2_RST_ACTBITLATER;\n\t\tdwc3_writel\(dwc, DWC3_GUCTL2, reg\);", core), \
        "core.c: GUCTL2.Rst_actbitlater is not set from DWC_usb3 3.10a on"
    c, program = out / "end-transfer.c", out / "end-transfer"
    c.write_text(MODEL.replace("@DEFINES@", defines).replace("@CODE@", code))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-fsanitize=address,undefined", str(c), "-o", str(program)], check=True)
    sys.exit(subprocess.run([str(program)]).returncode)


if __name__ == "__main__":
    main()
