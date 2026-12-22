// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// usb_missed.h - the USB audio gadget's isochronous data requests that
// completed with -EXDEV, as the kernel counts them since the gadget was bound
// (u_audio, res/tdm8-pb2/uac2-patches/0010): /sys/class/sound/card<N>/
// usb_in_missed and usb_out_missed. Each such request's interval passed
// before its packet was sent or received: it was queued late, or the host did
// not service that interval. Not a count of empty packets (an interval with
// no request queued is not counted), and requests differ in size, so no
// number of lost frames follows from it. milan-dp prints them.
#ifndef USB_MISSED_H
#define USB_MISSED_H

// The counts of the lowest-numbered card (card<N>, N compared as a number)
// that has both files under <sysfs>/class/sound. 0 with *in and *out set;
// -1 when no card has them (a kernel without the counter, or no gadget
// bound).
int usb_missed_read(const char *sysfs, long long *in, long long *out);

#endif
