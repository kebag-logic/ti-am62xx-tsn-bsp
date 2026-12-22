#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0+
"""Compile the actual callback prefixes through their existing early returns.

Only ALSA work after the error/teardown handling is omitted. The kernel object
build checks that remainder. This fixture detects a missing/misplaced hook,
including ESHUTDOWN and disabled endpoints, without a USB device. It also runs
the always-on count of requests that missed their interval (uac2-patches
0010): -EXDEV on a streaming endpoint counts once in its own direction and
logs, once per direction until the rate limit's interval passes; teardown,
other statuses and successes count nothing; usb_in_missed and usb_out_missed
show each direction's own count.
"""
from pathlib import Path
import subprocess
import sys

source, scratch = map(Path, sys.argv[1:3])
scratch.mkdir(parents=True, exist_ok=True)
s = source.read_text()
def prefix(name, end):
    start = s.index("static void " + name + "(")
    return s[start:s.index(end, start)] + "}\n"
helper = ""
if "static void uac_completion_note(" in s:
    helper = s[s.index("static void uac_completion_note("):s.index("static int uac_completions_show(")]
if "static void u_audio_count_missed(" not in s:
    sys.exit(f"{source}: no u_audio_count_missed (uac2-patches 0010): missed packets go uncounted: FAIL")
missed = s[s.index("static void u_audio_count_missed("):s.index("static struct attribute *u_audio_missed_attrs[]")]
code = r'''#include "u_audio_diag.h"
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
struct usb_ep { int unused; };
struct usb_request { void *context, *buf; int status, actual, length; };
struct snd_pcm_substream; struct snd_pcm_runtime; struct g_audio;
struct snd_uac_chip;
#include <string.h>
#include <sys/types.h>
typedef long long s64;
typedef struct { s64 counter; } atomic64_t;
/* one message per interval: open until the test lets the interval pass */
struct ratelimit_state { int printed; };
struct device { struct snd_card *card; };
struct device_attribute { int unused; };
struct snd_card { struct device *dev; void *private_data; };
struct uac_rtd_params { struct snd_uac_chip *uac; bool ep_enabled, fb_ep_enabled; struct snd_pcm_substream *ss;
    atomic64_t missed; struct ratelimit_state missed_rs; };
struct uac_completion_diag { int lock; struct uac_diag_endpoint ep[3]; };
struct snd_uac_chip { struct uac_completion_diag *diag; struct g_audio *audio_dev; struct uac_rtd_params p_prm,c_prm;
    struct snd_card *card; };
static unsigned warnings;
static s64 atomic64_inc_return(atomic64_t *v) { return ++v->counter; }
static s64 atomic64_read(atomic64_t *v) { return v->counter; }
static int __ratelimit(struct ratelimit_state *rs) { return rs->printed++ == 0; }
static struct snd_card *dev_to_snd_card(struct device *dev) { return dev->card; }
#define sysfs_emit(buf, ...) snprintf((buf), 4096, __VA_ARGS__)
#define DEVICE_ATTR_RO(name) struct device_attribute dev_attr_##name
__attribute__((format(printf, 2, 3))) static void dev_warn(struct device *dev, const char *fmt, ...)
{ (void)dev; (void)fmt; warnings++; }
static unsigned clock_reads, freed;
static unsigned long long ktime_get_ns(void) { return ++clock_reads; }
#define spin_lock_irqsave(lock, flags) ((flags)=0)
#define spin_unlock_irqrestore(lock, flags) ((void)(flags))
#define pr_debug(...) ((void)0)
#define kfree(p) ((void)(p))
static void usb_ep_free_request(struct usb_ep *ep, struct usb_request *req) { (void)ep;(void)req; freed++; }
''' + helper + missed + prefix("u_audio_iso_complete", "\tsubstream = prm->ss;") + prefix("u_audio_iso_fback_complete", "\tu_audio_set_fback_frequency(") + r'''
static struct uac_completion_diag diag;
int main(void)
{
    struct device dev; struct snd_card card={.dev=&dev};
    struct snd_uac_chip chip={.diag=&diag,.card=&card};
    dev.card=&card; card.private_data=&chip;
    char shown[4096];
    chip.p_prm.uac=chip.c_prm.uac=&chip;
    struct usb_ep ep={0};
    struct usb_request req={.context=&chip.p_prm,.status=-ESHUTDOWN};
    u_audio_iso_complete(&ep,&req); // disabled endpoint still counted
    assert(freed==1 && diag.ep[0].error[ESHUTDOWN].count==1);
    chip.p_prm.ep_enabled=true;
    u_audio_iso_complete(&ep,&req); // enabled shutdown early return
    assert(diag.ep[0].error[ESHUTDOWN].count==2);
    req.context=&chip.c_prm;chip.c_prm.ep_enabled=true;req.status=-EXDEV;
    u_audio_iso_complete(&ep,&req);
    assert(diag.ep[1].error[EXDEV].count==1 && diag.ep[0].error[EXDEV].count==0);
    req.status=-ECONNRESET;
    u_audio_iso_fback_complete(&ep,&req);
    assert(diag.ep[2].error[ECONNRESET].count==1);
    unsigned reads=clock_reads;req.status=0;
    u_audio_iso_complete(&ep,&req);
    assert(clock_reads==reads); // successful packet pays no timestamp read
    // the always-on count: the OUT -EXDEV above counted once, OUT only
    assert(chip.c_prm.missed.counter==1 && chip.p_prm.missed.counter==0 && warnings==1);
    req.context=&chip.p_prm;req.status=-EXDEV;
    u_audio_iso_complete(&ep,&req);
    u_audio_iso_complete(&ep,&req); // counted; its line held by the rate limit
    assert(chip.p_prm.missed.counter==2 && chip.c_prm.missed.counter==1 && warnings==2);
    chip.p_prm.missed_rs.printed=0; // the interval passed: one line more
    u_audio_iso_complete(&ep,&req);
    assert(chip.p_prm.missed.counter==3 && warnings==3);
    req.status=-ECONNRESET; // another failure: not a missed packet
    u_audio_iso_complete(&ep,&req);
    req.status=-ESHUTDOWN; // teardown, streaming
    u_audio_iso_complete(&ep,&req);
    chip.p_prm.ep_enabled=false;req.status=-EXDEV; // teardown, endpoint disabled
    u_audio_iso_complete(&ep,&req);
    assert(chip.p_prm.missed.counter==3 && warnings==3);
    // each attribute shows its own direction's count
    chip.c_prm.missed.counter=5000000000LL;
    usb_in_missed_show(&dev,NULL,shown);
    assert(strcmp(shown,"3\n")==0);
    usb_out_missed_show(&dev,NULL,shown);
    assert(strcmp(shown,"5000000000\n")==0);
    puts("actual UAC callback prefixes: disabled/shutdown/data/feedback routing, missed requests counted and shown PASS");
}
'''
fixture=scratch/"hooks.c";fixture.write_text(code)
subprocess.run(["cc","-std=gnu11","-O2","-Wall","-Wextra","-Werror",
                "-Wno-unused-variable","-Wno-unused-function","-Wno-unused-parameter",
                "-I"+str(source.parent),
                str(fixture),"-o",str(scratch/"hooks")],check=True)
subprocess.run([str(scratch/"hooks")],check=True)
