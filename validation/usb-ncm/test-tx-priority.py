#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3 puts the periodic IN endpoints' data before the others' (ncm-patches/0012).

Usage: test-tx-priority.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own functions that enable and disable an endpoint against a model of its registers. TI's manual of
the AM62x wants the bit of a TX FIFO set in GTXFIFOPRIDEV when its isochronous or interrupt IN endpoint is configured.
Each single enable and disable of a host's visit is judged by what was asked for, never by the driver's own flags:
  - the call succeeds, and exactly the endpoints asked for are enabled in DALEPENA;
  - each IN endpoint is configured with a FIFO of its own, by the table below;
  - the bits of the enabled isochronous and interrupt IN endpoints are set, and no other;
  - such a bit is set before its endpoint is enabled in DALEPENA;
  - the same bits come back after a soft reset, which clears the register;
  - the register stays untouched on cores other than DWC_usb3.
The model has no lock and no traffic: it says nothing of what the controller then does. Needs a C compiler. Exits nonzero
on failure.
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
typedef uint64_t dma_addr_t;
#define BIT(n) (1u << (n))
#define ESHUTDOWN 108
#define lower_32_bits(n) ((u32)(n))
#define upper_32_bits(n) ((u32)((n) >> 32))
#define trace_dwc3_gadget_ep_enable(...) do { } while (0)
#define trace_dwc3_gadget_ep_disable(...) do { } while (0)
enum { OFF = -1, CONTROL, ISOC, BULK, INT };    /* bmAttributes, USB 2.0 table 9-13 */
struct usb_endpoint_descriptor { int type; };
#define usb_endpoint_type(d) ((d)->type)
#define usb_endpoint_xfer_control(d) ((d)->type == CONTROL)
#define usb_endpoint_xfer_isoc(d) ((d)->type == ISOC)
#define usb_endpoint_xfer_bulk(d) ((d)->type == BULK)
#define usb_endpoint_xfer_int(d) ((d)->type == INT)
struct usb_ep { const struct usb_endpoint_descriptor *desc; const void *comp_desc; };
struct dwc3_trb { u32 bpl, bph, size, ctrl; };
struct dwc3 { u32 ip, revision; struct { u32 hwparams9; } hwparams; };
struct dwc3_ep {
	struct usb_ep endpoint; struct dwc3 *dwc; struct dwc3_trb *trb_pool; u32 flags, trb_enqueue, trb_dequeue;
	u8 number, type; bool stream_capable, direction;
};
struct dwc3_gadget_ep_cmd_params { u32 param2, param1, param0; };
@DEFINES@
static u32 dalepena, pridev;
static int pridev_accesses, late;
static int asked[32];                           /* the type asked for, or OFF */
static int fifo_of[32];                         /* as the driver configures it */
/* the FIFO each IN endpoint must get: endpoint address 0x8n, physical endpoint 2n + 1, FIFO n */
static const int fifo_wanted[32] = { [1] = 0, [3] = 1, [5] = 2, [7] = 3, [9] = 4, [31] = 15 };
static bool periodic_in(int n) { return (n & 1) && (asked[n] == ISOC || asked[n] == INT); }
static u32 dwc3_readl(struct dwc3 *dwc, u32 reg)
{
	(void)dwc;
	pridev_accesses += reg == 0xc610;
	return reg == DWC3_DALEPENA ? dalepena : reg == 0xc610 ? pridev : 0;
}
static void dwc3_writel(struct dwc3 *dwc, u32 reg, u32 value)
{
	pridev_accesses += reg == 0xc610;
	if (reg == 0xc610)
		pridev = value;
	if (reg != DWC3_DALEPENA)
		return;
	for (int n = 0; n < 32; n++)
		late += dwc->ip == DWC3_IP && (value & ~dalepena & BIT(n)) && periodic_in(n) &&
			!(pridev & BIT(fifo_wanted[n]));
	dalepena = value;
}
static int dwc3_gadget_resize_tx_fifos(struct dwc3_ep *dep) { (void)dep; return 0; }
static int dwc3_gadget_set_xfer_resource(struct dwc3_ep *dep) { (void)dep; return 0; }
static dma_addr_t dwc3_trb_dma_offset(struct dwc3_ep *dep, struct dwc3_trb *trb) { (void)dep; return (uintptr_t)trb; }
static int dwc3_send_gadget_ep_cmd(struct dwc3_ep *dep, u32 cmd, struct dwc3_gadget_ep_cmd_params *params)
{
	(void)dep, (void)cmd, (void)params;
	return 0;
}
static void dwc3_stop_active_transfer(struct dwc3_ep *dep, bool force, bool interrupt)
{
	(void)dep, (void)force, (void)interrupt;
}
static void dwc3_remove_requests(struct dwc3 *dwc, struct dwc3_ep *dep, int status)
{
	(void)dwc, (void)dep, (void)status;
}
static int __dwc3_gadget_ep_set_halt(struct dwc3_ep *dep, int value, int protocol)
{
	(void)dep, (void)value, (void)protocol;
	return 0;
}
/* the FIFO as the driver's own dwc3_gadget_set_ep_config() names it to the controller */
static int dwc3_gadget_set_ep_config(struct dwc3_ep *dep, unsigned int action)
{
	(void)action;
	if (dep->direction)
		fifo_of[dep->number] = @FIFO@;
	return 0;
}
@CODE@

static struct dwc3 dwc;
static struct dwc3_trb pool[32][DWC3_TRB_NUM];
static struct dwc3_ep eps[32];
static const struct usb_endpoint_descriptor types[] = { { CONTROL }, { ISOC }, { BULK }, { INT } };
static int cases, failed;

/* one call for one endpoint, TYPE or OFF, and all that must hold after it */
static void step(const char *what, int number, int type)
{
	struct dwc3_ep *dep = &eps[number];
	u32 enabled = 0, first = 0;
	bool fifos = true, right;
	int ret;

	asked[number] = type;
	late = 0;
	if (type == OFF) {
		ret = __dwc3_gadget_ep_disable(dep);
	} else {
		*dep = (struct dwc3_ep){ .endpoint.desc = &types[type], .dwc = &dwc, .trb_pool = pool[number],
					 .number = number, .direction = number & 1, .flags = dep->flags };
		fifo_of[number] = -1;
		ret = __dwc3_gadget_ep_enable(dep, DWC3_DEPCFG_ACTION_INIT);
	}
	for (int n = 0; n < 32; n++) {
		if (asked[n] == OFF)
			continue;
		enabled |= BIT(n);
		if (n & 1)
			fifos &= fifo_of[n] == fifo_wanted[n];
		if (periodic_in(n))
			first |= BIT(fifo_wanted[n]);
	}
	if (dwc.ip != DWC3_IP)
		first = 0;
	right = !ret && dalepena == enabled && fifos && !late && pridev == first && (dwc.ip == DWC3_IP || !pridev_accesses);
	cases++;
	failed += !right;
	printf("%s: %s, endpoint %d: priority 0x%x, wanted 0x%x; enabled 0x%x, wanted 0x%x%s%s%s\n", right ? "PASS" : "FAIL",
	       what, number, pridev, first, dalepena, enabled, ret ? "; the call failed" : "",
	       fifos ? "" : "; another FIFO than wanted", late ? "; enabled before its priority" : "");
}

/* physical endpoints: OUT 2n, IN 2n + 1. This gadget: feedback 3, audio IN 5, audio OUT 2, network 7, 4 and notify 9 */
static void visit(void)
{
	step("connected", 0, CONTROL);
	step("connected", 1, CONTROL);
	step("the network's notifications", 9, INT);
	step("the network to the host", 7, BULK);
	step("the network from the host", 4, BULK);
	step("a recording", 5, ISOC);
	step("the network from the host stops beside it", 4, OFF);
	step("and starts again", 4, BULK);
	step("a playback beside it", 2, ISOC);
	step("its feedback", 3, ISOC);
	step("the playback closed", 2, OFF);
	step("its feedback too", 3, OFF);
	step("the network to the host stops", 7, OFF);
	step("the recording closed", 5, OFF);
	step("the notifications stop", 9, OFF);
	step("the network from the host stops", 4, OFF);
	step("the audio's endpoint used for bulk", 5, BULK);
	step("and left", 5, OFF);
	step("the last endpoint", 31, ISOC);
	step("and left", 31, OFF);
	step("a recording at the end", 5, ISOC);
}

int main(void)
{
	static const u32 ips[] = { DWC3_IP, DWC31_IP, DWC32_IP };

	for (unsigned int i = 0; i < sizeof(ips) / sizeof(ips[0]); i++) {
		dwc.ip = ips[i];
		printf("core 0x%x\n", dwc.ip);
		memset(eps, 0, sizeof(eps));
		for (int n = 0; n < 32; n++)
			asked[n] = OFF;
		dalepena = 0, pridev = 0, pridev_accesses = 0;
		visit();
		/* the next connect: the endpoints stop, the soft reset clears the register */
		step("disconnected", 5, OFF);
		step("disconnected", 0, OFF);
		step("disconnected", 1, OFF);
		pridev = 0;
		visit();
	}
	printf("%d of %d as wanted\n", cases - failed, cases);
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
    header, gadget = (dwc3 / "core.h").read_text(), (dwc3 / "gadget.c").read_text()
    names = ("DWC3_DEPCMD_", "DWC3_DEPCFG_ACTION", "DWC3_DALEPENA", "DWC3_GTXFIFOPRIDEV", "DWC3_IP", "DWC31_IP",
             "DWC32_IP", "DWC3_EP_", "DWC3_TRB_", "DWC3_TRBCTL_", "DWC3_GHWPARAMS9_")
    defines = "\n".join(re.findall(rf"^#define (?:{'|'.join(names)})(?:.*\\\n)*.*$",
                                   header + (dwc3 / "gadget.h").read_text(), re.M))
    fifo = re.search(r"DWC3_DEPCFG_FIFO_NUMBER\((.*dep.*)\);", function(gadget, "dwc3_gadget_set_ep_config"))
    assert fifo, "dwc3: the FIFO's number is not found in dwc3_gadget_set_ep_config()"
    # the first only where the tree has it: without it the cases fail, as they should
    parts = ("dwc3_gadget_set_tx_priority", "__dwc3_gadget_ep_enable", "__dwc3_gadget_ep_disable")
    bodies = [function(gadget, part) for part in parts]
    missing = [part for part, body in list(zip(parts, bodies))[1:] if not body]
    assert not missing, f"dwc3: not found: {', '.join(missing)}"
    c, program = out / "tx-priority.c", out / "tx-priority"
    c.write_text(MODEL.replace("@DEFINES@", defines).replace("@FIFO@", fifo.group(1))
                 .replace("@CODE@", "\n".join(bodies)))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", "-O1",
                    "-fsanitize=address,undefined", str(c), "-o", str(program)], check=True)
    sys.exit(subprocess.run([str(program)]).returncode)


if __name__ == "__main__":
    main()
