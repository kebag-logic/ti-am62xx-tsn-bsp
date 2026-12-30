#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

# Apply the Ethernet Cap's CPSW patches (res/tdm8-pb2/ethcap-patches/) to a
# kernel tree, in lexical order, for the USB-to-Milan bridge:
#
#   0001  2048 TX descriptors per channel
#   0002  AF_XDP zero-copy transmit
#   0003  an XDP program attached without a port restart
#   0004  the RX flow count at probe (ti_am65_cpsw_nuss.rx_flows=)
#   0005  the DMA IRQs not force-threaded
#   0006  the DMA IRQ disabled before its flag is set
#   0007  AF_XDP zero-copy receive per RX flow (zc_rx_flows, default 2 and 3)
#         and, in both receive paths, a frame without a valid ingress port dropped
#   0008  RX steering by destination MAC (ethtool -N ... action FLOW)
#   0009  the host port blocked across an AF_XDP RX restart
#   0010  each queue names its NAPI (netdev netlink, for milan-napi)
#   0011  the cbs qdisc offloaded to the port's per-priority shaper (avb-shaper.sh)
#   0012  an ALE entry read twice alike, and the VLAN entries kept across the rx-mode update (a lost VLAN 0
#         dropped every untagged frame)
#   0013  RX steering by EtherType and priority (ethtool -N ... proto TYPE [vlan PCP<<13 m 0x1fff]), and no
#         priority from an IP frame's DSCP unless ti_am65_cpsw_nuss.dscp_map=1 (avb-prio.sh)
#   0014  guarded Q8 mqprio layout: DMA determines FIFO; PCP3 preserved on wire
#
#   0015  allow arm64 to append slot-local Q8 parameters without forcing a root device or RAUC slot
#   0016  restore the Q8 TX map after port and qdisc lifecycle events
#   0017  dump the queried external port, including CPSW port 2
#   0022  a classifier entry rewritten in place: an RX steering rule never stops matching while the rx-mode update
#         writes it again
#
#   0023  the TX NAPI ID patch: each TX channel's NAPI has an ID, so netdev netlink names its thread (milan-napi,
#         avb-irq.sh napi), and the netdev family's NAPI dump lists every ID once, whatever the order of the
#         device's NAPI list (validation/pb2-tsn/test-napi-dump.py)
#   0024  device tree binding: ti,tx-dma-channels, ti,tx-dma-strict-priority, ti,host-port-fixed-priority
#   0025  a K3 UDMA glue TX channel's DMA scheduling bin, sent through TISCI at channel request
#   0026  strict TX DMA priority from the device tree at probe, changed with the tx-dma-strict-bins
#         private flag (ethtool --set-priv-flags); ethtool -S shows the bins sent, not a readback
#   0027  with Q8 and strict priority: FIFOs 4-7, class A first toward the host, cbs on class A only
#   0028  device tree binding: ti,dma-bus-priority-levels, ti,rx-dma-bus-priority
#   0029  a K3 UDMA glue TX or RX channel's bus priority level, sent through TISCI at channel request
#   0030  every CPSW DMA channel on a bus priority level of its own, from the device tree or the
#         dma-bus-levels private flag; ethtool -S shows the levels sent
#   0031  under strict priority, the external port's priority 2 and an all-zero DSCP map: toward the host,
#         class A first, untagged non-IP control second (P0 TX_PRI_MAP 0x00007600), IP last
#   0032  a refused channel change (ethtool --set-priv-flags or -L) rebuilds the old channels from an empty
#         state; when that fails too, no channel, IRQ or NAPI is left and ndo_open refuses the interface
#   0033  XDP_TX from the page-pool RX path on the same channel as every other XDP transmit (channel 0 strict)
#   0034  tx-dma-bins-reset: the strict layout with every TX channel in scheduling bin 0 (a bench A/B only)
#   0035  after a failed change whose restore failed too, ethtool -l shows no channel, so the counts asked for
#         again reach the driver and rebuild (the ethtool core skips a request equal to the counts shown)
#   0036  ethtool -L refused below an attached mqprio's traffic classes (class A's tc would be mapped to tc 0)
#   0037  the strict port armed only after userspace placed NAPI and verified the live queue policy;
#         CBS applied and read back before the MAC is enabled at link-up
#   0038  DP83867 copper training started at probe (kebag-logic,boot-training)
#   0039  AF_XDP frames queued while a port was down dropped as it opens, counted in tx_dropped
#   0040  the TPS65219's interrupt flags latched before Linux cleared once at probe and logged, before its
#         IRQ chip registers, its parent IRQ left disabled unless nINT then reads released (no IRQ storm at
#         power-on; validation/pb2-tsn/test-pmic-irq-ack.py)
#   0041  device tree binding: ti,int-pwdn-output (DP83867)
#   0042  DP83867 INT/PWDN an interrupt output right after every reset with ti,int-pwdn-output (a
#         power-down input only from the reset to that write), written from known bits and read back (the
#         SK's PHY pin shares EXTINTn with the PMIC; validation/pb2-tsn/test-sk-phy-int-output.py)
#   0043  combined-napi private flag (off by default): an RX flow's NAPI also serves a TX channel
#         (combined_napi_flows=, default 4,6,5,2), so a busy poller polls one NAPI per queue
#   0044  no interrupt randomness from nohz_full CPUs: its timer restarted the tick of a loop's CPU and ran above
#         the loop (ktimers/N)
#   0045  the tick dependency re-checked when the fair server leaves the run queue: it could stay set, and the
#         tick of a loop's CPU on
#   0046  a receive the RX channel's teardown cut short given back to its buffer's owner: an AF_XDP bind or unbind
#         under traffic could panic in the flow's NAPI
#   0047  idle_poll_cpus, a CPU list written at run time: those CPUs poll while idle instead of waiting in WFI
#   0048  DP83867 polled, autonegotiated, link up: a BMCR read with reserved bits and the restart bit set (a missed
#         MDIO read, 0xffff, on davinci_mdio's manual mode) is read once more, used only if valid and BMSR then reads
#         up; otherwise as before (mdio_invalid_bmcr_seen/_repaired; validation/pb2-tsn/test-dp83867-mdio-check.py)
#   0049  DP83867 polled, autonegotiated, link up: a BMSR reading that would take the link down is read once more;
#         the link stays up only if that fresh read is up with autonegotiation complete and PHYSTS shows the same
#         speed and duplex (link_down_debounced; docs/link-policy.md)
#   0050  the same reading not used while the MAC keeps receiving: its good-frame count read, and again 250 ms later,
#         then PHYSTS; a rise, with PHYSTS up at the MAC's speed and duplex, keeps the link up (link_down_vetoed_rx)
#   0051  davinci_mdio manual mode: each MANUAL_IF write is read back before mdio-bitbang's next delay, so the delays
#         space the edges at the pins (value kept in the driver: one register read per change, as before)
#   0052  DP83867 polled: PHYIDR2 read once a poll against the known ID, wrong reads counted by kind (one bit late or
#         early, 0xffff, other) and the read timed (mdio_check_*, mdio_read_ns_min/_max)
#   0053  DP83867 polled, with a reset line: no answer to PHYSTS and PHYIDR2 for 3 polls running -> the reset line
#         pulsed, the PHY set up again as at attach, autonegotiation restarted; 30 s apart, doubling to 8 min
#         while it stays silent (mdio_wedge_resets)
#   0054  device tree binding: kebag-logic,int-poll-gpios (DP83867)
#   0055  DP83867 polled, with kebag-logic,int-poll-gpios: the INT/PWDN pin armed for the link events and tested
#         at each set-up (config_init); with the link up, its GPIO line read every 250 ms and the PHY over MDIO
#         only with the pin asserted, after a poll that did not confirm the link, and every 10 s; with the link
#         down, or a pin that failed its test, polled every second as before (dp83867.int_poll=0 at boot: the pin
#         not used; int_poll_state, int_*; docs/link-policy.md)
#   0056  DP83867 polled, autonegotiated or forced, at the poll that brings the link up: a PHYSTS value counts
#         if up and resolved at phylib's mode or at the value's before; up to two more reads; none: held down for
#         the poll, up after two held polls at a mode two values show (a link up between the PHYSTS and BMCR
#         reads was given to the MAC at 10 half or the link's mode before; link_up_physts_again, link_up_held,
#         link_up_unresolved)
#   0057  dp83867.int_poll writable at run time, each write counted, value and count one word: the first poll
#         after a write sets the pin up as it is, 0 masked and released (INT_OE kept, never the power-down input),
#         1 armed, the same value a retry; each loss counted once by the line read first (int_link_down_flagged,
#         _unflagged, _unsampled); a failed line read is no level
#   0058  the INT/PWDN pin with a forced link too: the gate, and the mode check while the link stays up, no
#         longer need autonegotiation (a forced link was read in full every second); the line read before an
#         ethtool -s set-up, a loss the pin signalled then counted as flagged
#   0059  DP83867: the chip's ID read before the driver's first write, up to three times at probe and, until it is
#         right, at each attach; another ID read twice in all: no write, the port refused, its ID in phy_id (sysfs);
#         neither: attached as before
#   0060  RTL8211F: the ID read the same way; nothing is written, and the port stays closed, until it is right; at
#         each set-up the chip's autonomous EEE and ALDPS off and read back; untested on hardware
#   0061  DP83867, polled: an unanswered read of STAT1000 is no master/slave fault: the link is held down for the
#         poll and the PHY no longer stops; the first readable value decides; shown on a model only
#   0062  am65-cpts, from mainline, unchanged (c2a95c9fdb1f, merged after 7.4: 7.4 does not have it): a wait after
#         each timestamp taken from the queue, so that "is there another" is asked once the answer is valid; drop it
#         with a kernel that has it
#   0063  DP83867, polled: a master/slave fault without the partner's offer of 1000 Mb/s is a word read one bit
#         late, treated as an unanswered read (0061); shown on a model only
#   0064  DP83867: the training at probe (0038) writes CTRL1000 back only as two reads running gave it, without a
#         test mode; the first attach compares the whole word; shown on a model only
#   0065  RTL8211F: PHYCR1, PHYCR2 and the two registers with the RGMII delays are noted at the reset; after the
#         set-up (0060) each has the device tree's settings and every other bit as noted, whatever single read was
#         bad; a repair is followed by one more software reset; shown on a model only
#   0066  RTL8211F, polled: a value that would change the link is read again first; shown on a model only
#   0067  RTL8211F, polled: a chip that answers no read is reset and set up again; no link counts before what the
#         kernel wrote (the offer and the role, or a forced speed) is read back; shown on a model only
#
# Idempotent and all-or-nothing, from any prefix of the series: the patches
# touch the same functions, so a tree is taken as carrying the first k
# patches only when all k reverse, last first, on a scratch copy of the files
# the series touches (k = every patch: already applied). From the longest
# such prefix, the rest is applied in order to another scratch copy; only
# when every one fits are the files copied back into the tree. Otherwise the
# first patch that does not fit is named and nothing is written. Before the
# first file is written, each one that changes must be writable and its
# original is kept aside; a write that fails or does not read back puts every
# file written back as it was (read back), so a failed run leaves the tree as
# it found it and the next run starts from the same prefix. A patch added to
# this directory needs no step of its own here.
# Usage: apply-ethcap-kernel.sh [<linux-src>]   (default: ../../linux)
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
KSRC=${1:-$(cd "$HERE/../.." && pwd)/linux}
# The NCM series also overlaps its own earlier patches. Its entry point
# uses the same prefix check and rollback when upgrading a cached tree.
case ${2:-ethcap} in
ethcap) PATCHES="$HERE/ethcap-patches"; series_name="Ethernet Cap" ;;
ncm) PATCHES="$HERE/ncm-patches"; series_name="NCM" ;;
*) echo "unknown patch series: $2" >&2; exit 2 ;;
esac
# cp(1) for the files written into the tree (a test makes one fail)
CP=${ETHCAP_CP:-cp}

[ -f "$KSRC/Makefile" ] || { echo "not a kernel tree: $KSRC" >&2; exit 1; }
command -v patch >/dev/null 2>&1 || { echo "no patch(1): cannot apply $PATCHES" >&2; exit 1; }

SERIES=$(ls "$PATCHES"/*.patch)
N=$(echo "$SERIES" | wc -l)
FILES=$(sed -n 's|^+++ b/||p' $SERIES | sort -u)
WORK=$(mktemp -d)
# The scratch directory goes at the exit, and only then. A signal (INT, TERM,
# HUP) stops the run, exit 1: before the first write into the tree with
# nothing written; from the first write until the whole series is verified in
# the tree after putting every file back as a failed write does (putback,
# below); after that, with the series complete in the tree.
phase=
stopped() { # <signal>
	trap '' INT TERM HUP
	case "$phase" in
	writing)
		echo "patch: stopped by SIG$1 while writing $KSRC: putting back the files written" >&2
		putback
		;;
	done) echo "patch: stopped by SIG$1 after the whole series was written into $KSRC and verified" >&2 ;;
	*) echo "patch: stopped by SIG$1 before writing $KSRC: nothing written" >&2 ;;
	esac
	exit 1
}
trap 'rm -rf "$WORK"' EXIT
trap 'stopped INT' INT
trap 'stopped TERM' TERM
trap 'stopped HUP' HUP

# the k-th patch of the series (1-based), its number
nth() { echo "$SERIES" | sed -n "${1}p"; }
num() { n=${1##*/}; echo "${n%%-*}"; }

# a fresh copy of the touched files as the tree has them in <dir>
copy() { # <dir>
	rm -rf "$1"
	mkdir -p "$1"
	for f in $FILES; do
		[ -f "$KSRC/$f" ] || continue
		mkdir -p "$1/$(dirname "$f")"
		cp -p "$KSRC/$f" "$1/$f"
	done
}

# the tree carries the first <k> patches: they reverse, last first, on a copy
carries() { # <k>
	copy "$WORK/r"
	i=$1
	while [ "$i" -ge 1 ]; do
		patch -d "$WORK/r" -p1 -F0 -R -f -s < "$(nth "$i")" > /dev/null 2>&1 || return 1
		i=$((i - 1))
	done
}

if carries "$N"; then
	echo "$series_name kernel patches already applied to $KSRC"
	exit 0
fi
k=$((N - 1))
while [ "$k" -gt 0 ] && ! carries "$k"; do k=$((k - 1)); done
if [ "$k" -gt 0 ]; then from="the complete $(num "$(nth 1)")-$(num "$(nth "$k")") prefix"; else from="no prefix of the series"; fi

# the rest on a copy, in order; the first one that does not fit stops it all
copy "$WORK/f"
i=$((k + 1))
while [ "$i" -le "$N" ]; do
	p=$(nth "$i")
	if ! patch -d "$WORK/f" -p1 -F0 -f -s < "$p" > "$WORK/err" 2>&1; then
		echo "patch: ${p##*/} does not apply after $from on $KSRC (checked on a copy: nothing written)" >&2
		sed 's/^/  /' "$WORK/err" >&2
		exit 1
	fi
	i=$((i + 1))
done
# the files that change, each writable, its original kept aside: all checked
# before the first write. Whether each was there, and the checksum of each
# that was, are kept in the shell too (NEW, SUMS), apart from the copies in
# the scratch directory: the put-back judges by them.
CHANGED=
NEW=
SUMS=
mkdir -p "$WORK/b"
for f in $FILES; do
	[ -f "$WORK/f/$f" ] || continue
	! cmp -s "$WORK/f/$f" "$KSRC/$f" 2>/dev/null || continue
	if [ -e "$KSRC/$f" ]; then
		if [ ! -w "$KSRC/$f" ] || ! { mkdir -p "$WORK/b/$(dirname "$f")" && cp -p "$KSRC/$f" "$WORK/b/$f"; }; then
			echo "patch: $KSRC/$f cannot be written or kept aside: nothing written" >&2
			exit 1
		fi
		SUMS="$SUMS$f $(cksum < "$KSRC/$f")
"
	else
		NEW="$NEW $f "
	fi
	CHANGED="$CHANGED $f"
done
# <file>: its checksum at the preflight
was() { printf '%s' "$SUMS" | awk -v f="$1" '$1 == f { $1 = ""; sub(/^ /, ""); print; exit }'; }
# Every file the run changes back as it was, each read back against the
# checksum the preflight took: one that was there is copied back from the
# copy kept aside; one the series makes (not there at the preflight) is
# removed; one that was there and cannot be put back (its copy gone or not
# written) is named and left, never removed. Then the exit, 1.
putback() {
	trap '' INT TERM HUP
	notback=
	for g in $CHANGED; do
		case "$NEW" in
		*" $g "*)
			rm -f "$KSRC/$g" && [ ! -e "$KSRC/$g" ] || notback="$notback $g"
			continue
			;;
		esac
		want=$(was "$g")
		[ "$(cksum 2>/dev/null < "$KSRC/$g")" != "$want" ] || continue
		{ [ -f "$WORK/b/$g" ] && cp -p "$WORK/b/$g" "$KSRC/$g" && [ "$(cksum 2>/dev/null < "$KSRC/$g")" = "$want" ]; } 2>/dev/null ||
			notback="$notback $g"
	done
	if [ -z "$notback" ]; then
		echo "patch: nothing written: every file of $KSRC back as it was (read back)" >&2
	else
		echo "patch: NOT put back in $KSRC:$notback (its original: $WORK/b, kept)" >&2
		trap - EXIT
	fi
	exit 1
}
# a write that failed: the run's files back as they were
unwrite() { # <the file that failed>
	echo "patch: writing $KSRC/$1 failed (above): putting back the files written" >&2
	putback
}
phase=writing
for f in $CHANGED; do
	{ mkdir -p "$KSRC/$(dirname "$f")" && $CP -p "$WORK/f/$f" "$KSRC/$f" && cmp -s "$WORK/f/$f" "$KSRC/$f"; } || unwrite "$f"
done
# the whole series, verified in the tree, ends the writing; a tree that does
# not carry it is put back too
carries "$N" || { echo "patch: $KSRC does not carry the whole series after it was applied: putting back the files written" >&2; putback; }
phase=done
# each patch written, against what it went onto (the tree carried 0001-<k>,
# and every patch from there was applied in order; the whole series is
# verified above): "patch: applied 0023 after verifying the complete
# 0001-0022 prefix"; from a tree with no prefix, its file name
i=$((k + 1))
while [ "$i" -le "$N" ]; do
	p=$(nth "$i")
	if [ "$k" -gt 0 ]; then
		echo "patch: applied $(num "$p") after verifying the complete $(num "$(nth 1)")-$(num "$(nth $((i - 1)))") prefix"
	else
		echo "patch: applied ${p##*/}"
	fi
	i=$((i + 1))
done
echo "$series_name kernel patches applied to $KSRC"
