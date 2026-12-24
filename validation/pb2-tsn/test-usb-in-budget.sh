#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# The shipped USB IN pipeline, said in several places, must be one time:
#   - the gadget's IN requests (uac2-milan.env TDM8_REQ_NUMBER, one per
#     TDM8_HS_BINT interval): 4, 6 or 8, the supported depths (4 as shipped,
#     with usb0's requests queued on CPU 1; 8 without that thread, an
#     owner's depth kept), bInterval 1 to 4 in
#     the arithmetic, 1 in the shipped profile: 32 channels of 4 bytes need
#     1536 bytes a packet at interval 2, over the 1024 a high-speed
#     isochronous packet carries;
#   - what the playout accounts for: avb.env AVB_USB_IN_FLIGHT_NS empty (the
#     gadget's own, as milan-bridge.sh reads it) or equal to it;
#   - milan-bridge.sh's and milan-mediad's fallbacks without a profile, and
#     the drain test's board model: 4 x 125 us, as the profile ships;
#   - usb0's submit thread (TDM8_NCM_SUBMIT_CPU) on the controller's
#     interrupt CPU (avb.env AVB_USB_IRQ_CPU);
#   - the SK-AM62B-P1's image copies both files without changing these keys.
# Otherwise every frame reaches the host at another time than milan-dp's
# playout_usb_latency_ns says.
#
# usage: test-usb-in-budget.sh [BSP root]   Exit 0 = pass, 1 = fail.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
BSP=${1:-$HERE/../..}
OV=$BSP/br2-external/board/bb-pocketbeagle2/rootfs-overlay
value() { sed -n "s/^$1=//p" "$2"; }
fails=0
ok()  { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; fails=1; }

# <requests> <bInterval>: the IN time in ns, or nothing for numbers out of range
in_ns() {
	case "$1:$2" in
	[468]:[1-4]) echo "$(($1 * (125000 << ($2 - 1))))" ;;
	esac
}

# <local.env lines> [usb-net.env lines]: the profile's TDM8_REQ_NUMBER as the
# board resolves it, with these settings in place of the data partition's
resolved() {
	T=$(mktemp -d)
	printf '%s\n' "$1" > "$T/local.env"
	printf '%s\n' "${2:-}" > "$T/usb-net.env"
	sed -e "s#/data/etc/avb/#$T/#g" -e "s#/run/avb/#$T/run-#g" -e "s#/etc/avb/avb.env#$OV/etc/avb/avb.env#g" \
		"$OV/etc/avb/uac2-milan.env" > "$T/profile.env"
	env -i sh -c '. "$1" && echo "$TDM8_REQ_NUMBER"' resolved "$T/profile.env"
	rm -r "$T"
}

req=$(resolved '')
bint=$(value TDM8_HS_BINT "$OV/etc/avb/uac2-milan.env")
flight=$(value AVB_USB_IN_FLIGHT_NS "$OV/etc/avb/avb.env")
gadget=$(in_ns "$req" "$bint")
if [ -n "$gadget" ] && [ "$bint" = 1 ]; then
	ok "uac2-milan.env: $req IN requests, bInterval $bint: $gadget ns"
else
	bad "uac2-milan.env: TDM8_REQ_NUMBER '$req' (4, 6 or 8), TDM8_HS_BINT '$bint' (1 on the board)"
fi
if [ -z "$flight" ] || [ "$flight" = "$gadget" ]; then
	ok "avb.env AVB_USB_IN_FLIGHT_NS '${flight}': the gadget's"
else
	bad "avb.env AVB_USB_IN_FLIGHT_NS $flight, the gadget's $gadget"
fi
# the depth the profile picks: 4 with the submit thread on the controller's
# interrupt CPU, 8 without it or with it elsewhere, an owner's own kept
shipped=$(resolved '')
elsewhere=$(resolved TDM8_NCM_SUBMIT_CPU=0)
moved=$(resolved 'TDM8_NCM_SUBMIT_CPU=2
AVB_USB_IRQ_CPU=2')
noirq=$(resolved 'TDM8_NCM_SUBMIT_CPU=
AVB_USB_IRQ_CPU=')
cpu0=$(resolved TDM8_NCM_SUBMIT_CPU=-1)
unset_cpu=$(resolved TDM8_NCM_SUBMIT_CPU=)
rndis=$(resolved '' TDM8_NET_FUNCTION=rndis)
ecm=$(resolved '' TDM8_NET_FUNCTION=ecm)
kept=$(resolved 'TDM8_NCM_SUBMIT_CPU=-1
TDM8_REQ_NUMBER=4')
six=$(resolved TDM8_REQ_NUMBER=6)
if [ "$shipped $elsewhere $moved $noirq $cpu0 $unset_cpu $rndis $ecm $kept $six" = "4 8 4 8 8 8 4 8 4 6" ]; then
	ok "the profile's depth: 4 as shipped, 8 with the thread on CPU 0, 4 with both moved to CPU 2, 8 with both empty, 8 with TDM8_NCM_SUBMIT_CPU -1 or empty, 4 on RNDIS, 8 on ECM, local.env's 4 and 6 kept"
else
	bad "the profile's depth: shipped '$shipped', CPU 0 '$elsewhere', both CPU 2 '$moved', both empty '$noirq', -1 '$cpu0', empty '$unset_cpu', RNDIS '$rndis', ECM '$ecm', local.env 4 '$kept' and 6 '$six'; want 4 8 4 8 8 8 4 8 4 6"
fi
# usb0's submit thread on the controller's interrupt CPU: two settings, one CPU
submit=$(value TDM8_NCM_SUBMIT_CPU "$OV/etc/avb/uac2-milan.env")
irq=$(value AVB_USB_IRQ_CPU "$OV/etc/avb/avb.env")
if [ -n "$submit" ] && [ "$submit" = "$irq" ]; then
	ok "uac2-milan.env TDM8_NCM_SUBMIT_CPU $submit: avb.env AVB_USB_IRQ_CPU's"
else
	bad "uac2-milan.env TDM8_NCM_SUBMIT_CPU '$submit', avb.env AVB_USB_IRQ_CPU '$irq': not one CPU"
fi
# the checks of in_ns itself: what it must refuse and the depth it must take
if [ -z "$(in_ns 5 1)" ] && [ -z "$(in_ns 6 65)" ] && [ -z "$(in_ns 6 0)" ] && [ -z "$(in_ns 16 1)" ] &&
	[ "$(in_ns 4 1)" = 500000 ] && [ "$(in_ns 8 1)" = 1000000 ] && [ "$(in_ns 6 2)" = 1500000 ]; then
	ok "5 requests, bInterval 0 and 65, 16 requests refused; 4 x 125 us = 500000, 8 x 125 us = 1000000, 6 x 250 us = 1500000"
else
	bad "the range check: 5/1 '$(in_ns 5 1)' 6/65 '$(in_ns 6 65)' 4/1 '$(in_ns 4 1)' 8/1 '$(in_ns 8 1)'"
fi

# the fallbacks: 4 x 125 us, the profile's own
bridge=$(sed -n 's/^INFLIGHT=.*:-\([0-9]*\)}}$/\1/p' "$BSP/milan-linux/scripts/milan-bridge.sh")
mediad=$(sed -n 's/^\t\.in_flight_ns = \([0-9]*\),$/\1/p' "$BSP/milan-linux/src/milan_mediad.c")
help=$(grep -c '"  -R NS .*(500000: 4 x 125 us)' "$BSP/milan-linux/src/milan_mediad.c")
drain=$(sed -n 's/^[[:space:]]*\.in_flight_ns = \([0-9]*\),$/\1/p' "$BSP/milan-linux/tests/test_playout_drain.c")
if [ "$bridge" = 500000 ] && [ "$mediad" = 500000 ] && [ "$help" = 1 ] && [ "$drain" = 500000 ] &&
	[ "$gadget" = 500000 ]; then
	ok "fallbacks: milan-bridge.sh, milan-mediad (and its -R help) and the drain test's model at 500000, the profile's"
else
	bad "fallbacks: milan-bridge.sh '$bridge', milan-mediad '$mediad' (help $help), test_playout_drain '$drain', the profile '$gadget', want 500000"
fi

# the SK-AM62B-P1: its post-build.sh copies both files and changes none of these keys
SK=$BSP/br2-external/board/ti-sk-am62b/post-build.sh
if grep -qx 'board_copy etc/avb/avb.env' "$SK" && grep -qx 'board_copy etc/avb/uac2-milan.env' "$SK" &&
	! grep -Eq '(set|add|del)_key etc/avb/[a-z0-9-]+\.env (TDM8_REQ_NUMBER|TDM8_HS_BINT|AVB_USB_IN_FLIGHT_NS|AVB_PLAYOUT_QUEUE_NS)' "$SK"; then
	ok "SK-AM62B-P1: avb.env and uac2-milan.env copied, the IN pipeline's keys unchanged"
else
	bad "SK-AM62B-P1: post-build.sh does not copy both files, or changes an IN pipeline key"
fi
exit $fails
