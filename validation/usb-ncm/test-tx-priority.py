#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dwc3 puts the periodic IN endpoints' data before the others' (ncm-patches/0012).

Usage: test-tx-priority.py PATCHED_KERNEL OUTPUT_DIRECTORY

Compiles the driver's own functions that enable and disable an endpoint against a model of its registers. TI's manual of
the AM62x wants the bit of a TX FIFO set in GTXFIFOPRIDEV when its isochronous or interrupt IN endpoint is configured.
Wanted, after each step of a host's visit:
  - the bits of the enabled isochronous and interrupt IN endpoints, and no other;
  - by the number of the FIFO the endpoint is configured with;
  - the same bits again after a soft reset, which clears the register;
  - the register untouched on cores other than DWC_usb3.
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
enum { CONTROL, ISOC, BULK, INT };              /* bmAttributes, USB 2.0 table 9-13 */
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
static int pridev_accesses, fifo_of[32];
static u32 dwc3_readl(struct dwc3 *dwc, u32 reg)
{
	(void)dwc;
	pridev_accesses += reg == 0xc610;
	return reg == DWC3_DALEPENA ? dalepena : reg == 0xc610 ? pridev : 0;
}
static void dwc3_writel(struct dwc3 *dwc, u32 reg, u32 value)
{
	(void)dwc;
	pridev_accesses += reg == 0xc610;
	if (reg == DWC3_DALEPENA)
		dalepena = value;
	else if (reg == 0xc610)
		pridev = value;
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
	fifo_of[dep->number] = @FIFO@;
	return 0;
}
@CODE@

static struct dwc3 dwc;
static struct dwc3_trb pool[32][DWC3_TRB_NUM];
static struct dwc3_ep eps[32];
static const struct usb_endpoint_descriptor types[] = { { CONTROL }, { ISOC }, { BULK }, { INT } };
static int cases, failed;

static void enable(int number, int type)
{
	struct dwc3_ep *dep = &eps[number];

	*dep = (struct dwc3_ep){ .endpoint.desc = &types[type], .dwc = &dwc, .trb_pool = pool[number], .number = number,
				 .direction = number & 1, .flags = dep->flags };
	__dwc3_gadget_ep_enable(dep, DWC3_DEPCFG_ACTION_INIT);
}

static void disable(int number) { __dwc3_gadget_ep_disable(&eps[number]); }

static void check(const char *what)
{
	u32 wanted = 0;
	bool right;

	for (int n = 0; n < 32; n++)
		if ((n & 1) && (eps[n].flags & DWC3_EP_ENABLED) && (eps[n].type == ISOC || eps[n].type == INT))
			wanted |= BIT(fifo_of[n]);
	right = dwc.ip == DWC3_IP ? pridev == wanted : !pridev_accesses;
	cases++;
	failed += !right;
	printf("%s: %s: 0x%x, wanted 0x%x\n", right ? "PASS" : "FAIL", what, pridev, dwc.ip == DWC3_IP ? wanted : 0);
}

/* physical endpoints: OUT 2n, IN 2n + 1. This gadget: feedback 3, audio IN 5, audio OUT 2, network 7, 4 and notify 9 */
static void visit(void)
{
	enable(0, CONTROL), enable(1, CONTROL);
	check("connected");
	enable(9, INT), enable(7, BULK), enable(4, BULK);
	check("the network's interface");
	enable(5, ISOC);
	check("a recording");
	enable(2, ISOC), enable(3, ISOC);
	check("a playback beside it");
	disable(2), disable(3);
	check("the playback closed");
	disable(5), disable(7), disable(4), disable(9);
	check("the interfaces left");
	enable(5, BULK);
	check("the audio's endpoint used for bulk");
	disable(5);
	enable(31, ISOC);
	check("the last endpoint");
}

int main(void)
{
	static const u32 ips[] = { DWC3_IP, DWC31_IP, DWC32_IP };

	for (unsigned int i = 0; i < sizeof(ips) / sizeof(ips[0]); i++) {
		dwc.ip = ips[i];
		printf("core 0x%x\n", dwc.ip);
		memset(eps, 0, sizeof(eps));
		pridev = 0, pridev_accesses = 0;
		visit();
		for (int n = 0; n < 32; n++)
			if (eps[n].flags & DWC3_EP_ENABLED)
				disable(n);
		pridev = 0;                             /* the soft reset of the next connect */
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
