#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Self-test of the validation kit itself (checks V1.1, V1.2, V1.3), on a host
# with python3. No board, no network.
#
#   V1.1  every script gives the expected verdict on the committed samples,
#         including one failing sample per script
#         and the audio checkers give no PASS on recordings with too little
#         ramp, or with more than silence round it
#   V1.2  latency-peer.py reports known injected latencies within 1 us
#         (nanosecond and microsecond captures, across a 32-bit AVTP wrap)
#   V1.3  ramp-check.py finds one dropped frame, one repeated frame and one
#         flipped bit, each at its position, in a 10-minute 8-channel ramp
#
# usage: selftest.sh [--skip-v13]
#   BUSYBOX=/path/to/busybox selftest.sh   runs the board scripts under BusyBox ash/awk
#
# Exit 0 = every check passed, 1 = a check failed.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
S=$HERE/samples
PY="python3 -I"
SKIP_V13=no
[ "${1:-}" = --skip-v13 ] && SKIP_V13=yes
FAILS=0
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM

ok()   { echo "  ok    $*"; }
bad()  { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }
# a test this host cannot run. In CI that is a FAIL: a skip there would read as a PASS. No skip is allowed in CI today;
# one that must be gets a case of its own here, with its reason
skip() { # <test> <why it is not run>
	if [ "${CI:-}" = true ]; then bad "$1: not run in CI: $2"; else echo "  skip  $1: $2"; fi
}

# a failed test's own FAIL lines, wherever they are in its output, then its last lines
report() { # <its output>
	{ grep '^ *FAIL ' "$1"; echo "..."; tail -5 "$1"; } | sed 's/^/        /'
}

# run a command, compare its exit code
expect() { # <want rc> <label> <cmd...>
	w=$1; l=$2; shift 2
	"$@" > "$T/out" 2>&1; r=$?
	if [ "$r" -eq "$w" ]; then ok "$l (exit $r)"; else bad "$l: exit $r, want $w"; report "$T/out"; fi
	if grep 'SKIPPED' "$T/out"; then skip "$l, in part" "the lines above"; fi
}

# the board scripts: plain sh, or BusyBox applets first in PATH
SH=sh
BBENV=
if [ -n "${BUSYBOX:-}" ]; then
	mkdir -p "$T/bb"
	for a in sh awk sed cat dirname basename rm mkdir sort tail head grep tr cut wc sleep mv touch ls expr; do
		ln -s "$BUSYBOX" "$T/bb/$a"
	done
	SH="env PATH=$T/bb:$PATH $T/bb/sh"
	BBENV="env PATH=$T/bb:$PATH"
	echo "board scripts run under $BUSYBOX"
fi
# the boot-order tests: their scripts and every tool the board takes from
# BusyBox (od, kill and date as well), BusyBox's first
SHB=sh
if [ -n "${BUSYBOX:-}" ]; then
	mkdir -p "$T/bbb"
	for a in "$T"/bb/* od kill date; do ln -s "$BUSYBOX" "$T/bbb/${a##*/}"; done
	SHB="env PATH=$T/bbb:$PATH $T/bbb/sh"
fi

if (CI=true; FAILS=0; skip "a test" "no tool" > "$T/out"; [ "$FAILS" -eq 1 ]); then ok "a skip fails a CI run"; else bad "a skip passes a CI run"; fi
if (CI=; FAILS=0; skip "a test" "no tool" > "$T/out"; [ "$FAILS" -eq 0 ]); then ok "a skip elsewhere is only named"; else bad "a skip fails outside CI"; fi

expect 0 "pause off before first ifup" $PY "$HERE/test-pause-pre-up.py"

expect 0 "avb-trace.sh: persistent daemon trace on a procfs fixture" sh "$HERE/test-avb-trace.sh"

echo "V1.1 every script on the committed samples"
for s in check-rt.sh check-gptp.sh check-shaper.sh check-usbnet.sh check-prio.sh; do
	expect 0 "$s --self-test" $SH "$HERE/$s" --self-test
done
expect 0 "bench-intpoll-summary pass sample (an idle hour with the INT pin, 256 ms ticks)" $PY \
	"$HERE/bench-intpoll-summary.py" "$S/intpoll-pass.csv"
expect 0 "bench-intpoll-summary --baseline sample (an image without the pin)" $PY "$HERE/bench-intpoll-summary.py" \
	--baseline "$S/intpoll-baseline.csv"
expect 0 "bench-intpoll-summary pass sample with the fixed-link bus fixed-0 (never read, not checked)" $PY \
	"$HERE/bench-intpoll-summary.py" "$S/intpoll-pass-fixed.csv"
expect 0 "bench-intpoll-summary --forced pass sample (autonegotiation off: 8 reads a safety poll, 2806 an hour)" \
	$PY "$HERE/bench-intpoll-summary.py" --forced "$S/intpoll-forced.csv"
expect 1 "bench-intpoll-summary fail sample (the same forced record without --forced: over 1900 reads an hour)" \
	$PY "$HERE/bench-intpoll-summary.py" "$S/intpoll-forced.csv"
expect 1 "bench-intpoll-summary --forced fail sample (6 reads a safety poll, fewer than 8)" $PY \
	"$HERE/bench-intpoll-summary.py" --forced "$S/intpoll-fail-forced-flat.csv"
expect 0 "bench-intpoll-summary --forced pass sample with 0057's loss counters, all still" $PY \
	"$HERE/bench-intpoll-summary.py" --forced "$S/intpoll-forced-counted.csv"
expect 1 "bench-intpoll-summary --forced fail sample (a loss counted flagged at minute 20)" $PY \
	"$HERE/bench-intpoll-summary.py" --forced "$S/intpoll-fail-forced-loss.csv"
expect 0 "bench-intpoll-summary --baseline sample with the fixed-link bus fixed-0" $PY \
	"$HERE/bench-intpoll-summary.py" --baseline "$S/intpoll-baseline-fixed.csv"
for f in "fail-reads:14400 MDIO reads an hour, the pin not armed" "fail-missed:int_missed_changes rose" \
	"fail-faults:int_isr_invalid, mdio_check_other, mdio_wedge_resets rose" "fail-cadence:half the polls full" \
	"fail-flat:a bus that does not count" "fail-safety:no safety poll" \
	"fail-events:int_polls_event and int_polls_unconfirmed rose on the idle link" \
	"fail-idle:link_down_debounced and mdio_invalid_bmcr_seen rose on the idle link"; do
	expect 1 "bench-intpoll-summary fail sample (${f#*:})" $PY "$HERE/bench-intpoll-summary.py" \
		"$S/intpoll-${f%%:*}.csv"
done
for f in "bad-empty:no bus, no counter" "bad-time:the time not rising" "bad-reset:a counter going back" \
	"bad-row:a short row" "baseline:no int_* column, without --baseline" "bad-short:30 minutes of 60" \
	"bad-gap:a sample missing" "bad-columns:int_full_runs and int_mode_mismatch missing" \
	"bad-fixed-only:the fixed-link bus alone, no bus with a PHY"; do
	expect 2 "bench-intpoll-summary record not whole (${f#*:})" $PY "$HERE/bench-intpoll-summary.py" \
		"$S/intpoll-${f%%:*}.csv"
done
# the sampler on a fake sysfs and ethtool: the header, then one line with as many fields; INTPOLL_ETHTOOL_FAIL
# makes the fake ethtool fail at that call, INTPOLL_ETHTOOL_RENAME rename a counter from that call on, and
# INTPOLL_ETHTOOL_BUMP add a read to the bus at each call up to that one (a poll during ethtool)
intpoll_sample() { # <buses: 0 or 1> <ethtool call that fails, or 0> <ethtool call that renames, or 0> <bumps>
	d=$T/intpoll
	mkdir -p "$d/bin" "$d/sys/class/mdio_bus/8000f00.mdio/statistics"
	echo 0 > "$d/calls"
	if [ "$1" = 1 ]; then
		echo 2160 > "$d/sys/class/mdio_bus/8000f00.mdio/statistics/reads_0"
	else
		rm -f "$d/sys/class/mdio_bus/8000f00.mdio/statistics/reads_0"
	fi
	cat > "$d/bin/ethtool" <<-'EOF'
		#!/bin/sh
		n=$(($(cat "$INTPOLL_CALLS") + 1))
		echo "$n" > "$INTPOLL_CALLS"
		reads=$INTPOLL_SYS/class/mdio_bus/8000f00.mdio/statistics/reads_0
		[ "$n" -gt "$INTPOLL_ETHTOOL_BUMP" ] || echo $(($(cat "$reads") + 1)) > "$reads"
		[ "$n" != "$INTPOLL_ETHTOOL_FAIL" ] || exit 1
		name=int_polls_skipped
		[ "$INTPOLL_ETHTOOL_RENAME" = 0 ] || [ "$n" -lt "$INTPOLL_ETHTOOL_RENAME" ] || name=int_polls_other
		printf "PHY statistics:\n     int_poll_state: 1\n     %s: 14040\n" "$name"
	EOF
	chmod +x "$d/bin/ethtool"
	env INTPOLL_SYS="$d/sys" INTPOLL_CALLS="$d/calls" INTPOLL_ETHTOOL_FAIL="$2" INTPOLL_ETHTOOL_RENAME="$3" \
		INTPOLL_ETHTOOL_BUMP="$4" PATH="$d/bin:${BUSYBOX:+$T/bb:}$PATH" ${BUSYBOX:+$T/bb/}sh "$HERE/bench-intpoll-sample.sh" eth0 0 \
		> "$d/out.csv" || return
	[ "$(sed -n 1p "$d/out.csv")" = epoch,8000f00.mdio/reads_0,int_poll_state,int_polls_skipped ] &&
		sed -n 2p "$d/out.csv" | grep -qx "[0-9]*,$((2160 + $4)),1,14040" && [ "$(wc -l < "$d/out.csv")" -eq 2 ]
}
expect 0 "bench-intpoll-sample.sh: a header and one sample, on a fake sysfs and ethtool" intpoll_sample 1 0 0 0
expect 1 "bench-intpoll-sample.sh: no MDIO bus statistics" intpoll_sample 0 0 0 0
expect 1 "bench-intpoll-sample.sh: ethtool --phy-statistics failing at the first sample" intpoll_sample 1 2 0 0
expect 1 "bench-intpoll-sample.sh: a counter renamed after the header" intpoll_sample 1 0 2 0
# a poll during ethtool at the header's call and the sample's first two: the sample taken a third time, its reads
# those after the last poll; one at every call: exit 1 after 5 tries
expect 0 "bench-intpoll-sample.sh: a poll during ethtool twice: the sample taken again" intpoll_sample 1 0 0 3
expect 1 "bench-intpoll-sample.sh: a poll during ethtool 5 times running" intpoll_sample 1 0 0 99
# a 60-minute run whose ethtool fails at the third sample: the sampler exits 1, and the summary rejects the two
# samples it wrote (exit 2), not a PASS; date and sleep faked, a minute a sample
intpoll_cut() {
	d=$T/intpoll-cut
	mkdir -p "$d/bin" "$d/sys/class/mdio_bus/8000f00.mdio/statistics"
	echo 2160 > "$d/sys/class/mdio_bus/8000f00.mdio/statistics/reads_0"
	echo 0 > "$d/calls"
	echo 0 > "$d/minutes"
	cat > "$d/bin/ethtool" <<-'EOF'
		#!/bin/sh
		n=$(($(cat "$INTPOLL_CALLS") + 1))
		echo "$n" > "$INTPOLL_CALLS"
		[ "$n" -lt 4 ] || exit 1
		echo "PHY statistics:"
		for c in mdio_invalid_bmcr_seen mdio_invalid_bmcr_repaired link_down_debounced link_down_vetoed_rx \
			mdio_check_reads mdio_check_bit_late mdio_check_bit_early mdio_check_no_answer mdio_check_other \
			mdio_read_ns_min mdio_read_ns_max mdio_wedge_resets int_poll_state int_polls_skipped int_polls_event \
			int_polls_safety int_polls_unconfirmed int_missed_changes int_full_runs int_arm_failures \
			int_isr_invalid int_mode_mismatch; do
			echo "     $c: 1"
		done
	EOF
	cat > "$d/bin/date" <<-'EOF'
		#!/bin/sh
		m=$(cat "$INTPOLL_MINUTES")
		echo $((m + 1)) > "$INTPOLL_MINUTES"
		echo $((1797900000 + 60 * m))
	EOF
	printf '#!/bin/sh\n' > "$d/bin/sleep"
	chmod +x "$d/bin/ethtool" "$d/bin/date" "$d/bin/sleep"
	env INTPOLL_SYS="$d/sys" INTPOLL_CALLS="$d/calls" INTPOLL_MINUTES="$d/minutes" \
		PATH="$d/bin:${BUSYBOX:+$T/bb:}$PATH" ${BUSYBOX:+$T/bb/}sh "$HERE/bench-intpoll-sample.sh" eth0 60 \
		> "$d/out.csv"
	[ $? -eq 1 ] && [ "$(wc -l < "$d/out.csv")" -eq 3 ] || return 1
	$PY "$HERE/bench-intpoll-summary.py" "$d/out.csv"
	[ $? -eq 2 ]
}
expect 0 "bench-intpoll-sample.sh cut at the third sample of 60 minutes: exit 1; its record not whole for the summary" \
	intpoll_cut
expect 0 "avb-shaper.sh's PHY step (link modes, flow control off), ethtool faked" sh "$HERE/test-shaper-phy.sh"
expect 0 "test-strict-psil.sh: the B5 arm checked, the flood steered, the capture on the peer's disk, tools faked" sh "$HERE/test-strict-psil-host.sh"
expect 0 "grade-psil.py: B5 graded per AAF stream and CRF on a four-AAF-plus-CRF fixture" $PY "$HERE/test-grade-psil.py"
expect 0 "avb-link.sh check: no flow control, no EEE, ethtool and milan-phyreg faked" sh "$HERE/test-link-check.sh"
expect 0 "avb-gptp.sh start: at boot back once flexptpd has made its status block; a restart waits its second; each PHY's own latency, the DP83867's commands unchanged" $SHB "$HERE/test-gptp-start.sh"
expect 0 "avb-phy.sh: the Ethernet PHY by name; a wrong setting and an unknown PHY refused" $SHB "$HERE/test-phy-name.sh"
expect 0 "milan-bridge.sh start: milan-mediad as soon as milan-ctrld's datapath block is there; failures as before" $SHB "$HERE/test-bridge-start.sh"
expect 0 "parallel PB2 init and admission barrier" $SHB "$HERE/test-rc-parallel.sh"
expect 0 "early AVB startup, port failure and fallback" $SHB "$HERE/test-avb-early.sh"
expect 0 "S95avb restart: the queues before the PHY attach, the RX steering while it trains, admission last; every failure closes the port; restart-media, the media service alone" $SHB "$HERE/test-avb-restart-min.sh"
expect 0 "avb-tracing, the audio tracing's switch: what it writes, restarts and refuses; avb.env hands it on" $SHB "$HERE/test-avb-tracing.sh"
expect 0 "resume-port under a burst of reopens: superseded events leave quietly, the stack is never stopped" $SHB "$HERE/test-avb-resume-burst.sh"
expect 0 "S06usb_gadgets: the AVB gadget once, before udev; S99usb_gadgets keeps its stop" $SHB "$HERE/test-usb-gadgets-early.sh"
expect 0 "avb-irq.sh's usbnet step, on sysfs and procfs trees of their own" sh "$HERE/test-irq-usbnet.sh"
expect 0 "avb-irq.sh's usbprio step, on a procfs tree of its own" sh "$HERE/test-irq-usbprio.sh"
expect 0 "the USB IN pipeline: 4, 6 or 8 IN requests, AVB_USB_IN_FLIGHT_NS and the fallbacks the same time, the SK copy unchanged" sh "$HERE/test-usb-in-budget.sh"
expect 0 "avb-irq.sh's mmcprio step, on a procfs tree of its own" sh "$HERE/test-irq-mmcprio.sh"
expect 0 "avb-irq.sh's napi, napi-verify and check steps, on procfs and sysfs trees of their own" sh "$HERE/test-irq-napi.sh"
expect 0 "avb-irq.sh and avb-cgroup.sh read a thread that works half of the time: its CPUs and its parent every time (#317)" sh "$HERE/test-proc-status.sh"
expect 0 "S95avb failing closed on an A/B card: not marked good, the deadline's reboot (the evidence saved to /data first), the chooser's other slot" sh "$HERE/test-boot-chain.sh"
expect 0 "the same on the SK-AM62B-P1's card: its chooser, pb2-boot.cmd.in through res/ab/sk-boot.sed" env BOOT_BOARD=sk sh "$HERE/test-boot-chain.sh"
expect 0 "the SK's boot script differs from the PocketBeagle 2's only in its LEDs, device tree and boot tag" sh "$HERE/../../res/ab/test-sk-boot-cmd.sh"
expect 0 "the boot script's device tree: the user's, the fitted Ethernet Cap's by its PHY's ID, or the default, on a model of the MDIO bus" bash "$HERE/../../res/ab/test-cap-choice.sh"
expect 0 "board-detect.sh: the SK's board data from the device tree, nothing on a PocketBeagle 2" sh "$HERE/test-board-detect.sh"
expect 0 "avb-management.sh over avb-irq.sh and avb-cgroup.sh: CPU 0 policy by queue, fail closed" $PY "$HERE/test-management.py"
if unshare -rnm true 2>/dev/null && command -v cc > /dev/null; then
	expect 0 "milan-napi against this host's kernel, on a veth" sh "$HERE/test-milan-napi.sh"
else
	skip "milan-napi on a veth" "no unprivileged user namespaces (unshare -rnm) or no cc"
fi
expect 0 "trace-skip-analyze.py: the longest work before a talker skip, on synthetic traces" $PY "$HERE/test-trace-skip-analyze.py"
if command -v cc > /dev/null; then
	expect 0 "trace-skip.sh and its trigger: the trace frozen at a skip, on a fake tracefs and media block" sh "$HERE/test-trace-skip.sh"
else
	skip "trace-skip on a fake tracefs" "no cc"
fi
expect 0 "avb-cgroup.sh: logins confined to CPU 0, on procfs and cgroup2 trees of their own" sh "$HERE/test-cgroups.sh"
expect 0 "S98telemetry, its supervisor and avb-cgroup.sh telemetry: fail closed, the user, the backoff, on stubs" sh "$HERE/test-telemetry.sh"
if unshare -rn true 2>/dev/null && command -v nft > /dev/null; then
	expect 0 "telemetry.nft: the exporter's port answers over usb0 only, on veths" unshare -rn $PY "$HERE/test-telemetry-nft.py"
else
	skip "telemetry.nft on veths" "no unprivileged user namespaces (unshare -rn) or no nft"
fi
expect 0 "S99bootgood: the AVB port expected from the booted device tree, on fake roots" sh "$HERE/test-bootgood-port.sh"
expect 0 "S99bootgood: the board data's former U-Boot factory values moved on once the slot is good (the SK's bootdelay 2 -> 0), nothing on a PocketBeagle 2" sh "$HERE/test-bootgood-env.sh"
expect 0 "the factory U-Boot environments: bootdelay 0 on both boards, valid CRCs, the bootchooser's start" $PY "$HERE/../../res/sdcard/test-factory-env.py"
# the traffic order: avb-shaper.sh's layout and avb-prio.sh on a veth, frame by
# frame, in a user, network and mount namespace of its own (unshare -rnm)
if unshare -rnm true 2>/dev/null; then
	expect 0 "the traffic order: avb-shaper.sh's layout and avb-prio.sh, frame by frame, on a veth" \
		$BBENV sh "$HERE/test-prio-netns.sh"
else
	skip "the traffic order on a veth" "no unprivileged user namespaces (unshare -rnm)"
fi
# the samples are short: each names its length, so that a failing one fails for its own fault
expect 0 "aaf-analyze pass sample (A3.1/A3.2 criteria)" $PY "$HERE/aaf-analyze.py" "$S/aaf-pass.pcap" --min-seconds 0.04 \
	--stream 020000fffe000012 --expect-rate 8000 --rate-tol-ppm 2000 --expect-step-ns 125000 \
	--expect-format INT_32BIT --expect-channels 8 --expect-nsr 48000 --expect-spf 6 --expect-bit-depth 32 \
	--expect-vid 2 --expect-pcp 3 --max-arrival-dev-us 5 --wav "$T/pass.wav"
expect 1 "aaf-analyze fail sample (gap, tv=0, step)" $PY "$HERE/aaf-analyze.py" "$S/aaf-fail.pcap" --min-seconds 0.04 \
	--expect-step-ns 125000 --wav "$T/fail.wav" --stream 020000fffe000013
expect 1 "aaf-analyze pass sample against the wrong format" $PY "$HERE/aaf-analyze.py" "$S/aaf-pass.pcap" \
	--min-seconds 0.04 --expect-channels 2
expect 1 "aaf-analyze pass sample, 0.05 s, without its length named" $PY "$HERE/aaf-analyze.py" "$S/aaf-pass.pcap"
expect 2 "aaf-analyze usage error" $PY "$HERE/aaf-analyze.py" "$T/missing.pcap"
expect 0 "ramp-check on the payload of the pass capture" $PY "$HERE/ramp-check.py" "$T/pass.wav" --min-seconds 0.04
expect 1 "ramp-check on the payload of the fail capture" $PY "$HERE/ramp-check.py" "$T/fail.wav" --min-seconds 0.04
expect 0 "ramp-check pass sample" $PY "$HERE/ramp-check.py" "$S/ramp-pass.wav" --min-seconds 0.09
expect 1 "ramp-check fail sample" $PY "$HERE/ramp-check.py" "$S/ramp-fail.wav" --min-seconds 0.09
expect 2 "ramp-check usage error" $PY "$HERE/ramp-check.py" "$S/aaf-pass.pcap"
$PY "$HERE/ramp-check.py" "$S/ramp-fail.wav" --min-seconds 0.09 --json > "$T/rf.json" 2>&1
rc=$?
if [ "$rc" -eq 1 ] && $PY -c 'import json,sys; r=json.load(open(sys.argv[1])); e=r["events"][0]
sys.exit(0 if (r["dropped_frames"], e["kind"], e["frame"], e["first_missing_counter"]) == (1, "drop", 1064, 1000) else 1)' "$T/rf.json"
then ok "ramp-check names the planted drop: file frame 1064, counter 1000"; else bad "ramp-check drop position"; cat "$T/rf.json"; fi
# a badly broken recording, as from a starved host: every defect counted, in seconds, not in minutes
$PY "$HERE/ramp-gen.py" "$T/bad.wav" --channels 32 --frames 52000 $(seq -f '--drop-frame %.0f' 100 10 40000) > /dev/null
timeout 20 $PY "$HERE/ramp-check.py" "$T/bad.wav" --json > "$T/bad.json" 2>&1
rc=$?
if [ "$rc" -eq 1 ] && $PY -c 'import json,sys; r=json.load(open(sys.argv[1]))
sys.exit(0 if (r["failures"], r["dropped_frames"], r["events_total"], r["first_discontinuity"]["frame"]) == (["3991 dropped frames"], 3991, 3991, 100) else 1)' "$T/bad.json"
then ok "ramp-check counts 3991 drops in 1 s of 32 channels within 20 s"; else bad "ramp-check on a badly broken recording"; tail -n 5 "$T/bad.json"; fi
rm -f "$T/bad.wav"
# a PASS needs ramp to stand on: recordings of 2 channels, each wrong in one way, for the checkers that promise the
# same verdict; those of numpy are skipped without it
$PY "$HERE/samples/make-coverage.py" "$T/cov"
NUMPY=yes
$PY -c 'import numpy' 2>/dev/null || { NUMPY=no; skip "ramp-fast, ramp-stream and usb-ramp on the same recordings" "no numpy"; }
covered() { # <want rc> <recording> <what is wrong> [option...]
	want=$1; f=$T/cov/$2.wav; wrong=$3; shift 3
	expect "$want" "ramp-check: $wrong" $PY "$HERE/ramp-check.py" "$f" "$@"
	[ "$NUMPY" = no ] || expect "$want" "ramp-fast: $wrong" $PY "$HERE/ramp-fast.py" "$f" "$@"
}
covered 0 good "0.5 s of silence, 1.5 s of ramp, 0.5 s of silence"
covered 1 wrong "every frame wrong, but the last two"
covered 1 silent "nothing but silence"
covered 1 short "0.5 s of ramp at the end"
covered 0 short "0.49 s of ramp, asked for" --min-seconds 0.49
covered 2 good "a length of 0" --min-seconds 0
covered 2 good "a length that is no number" --min-seconds nan
covered 1 sound "one frame before the ramp that is not on it"
covered 1 late "1.5 s of silence before the ramp"
covered 0 late "1.5 s of silence before the ramp, allowed" --max-silence-seconds 1.5
covered 0 edge "1.16 s of silence before the ramp, exactly what is allowed" --max-silence-seconds 1.16
covered 1 edge "1.16 s of silence before the ramp, 1.159 s allowed" --max-silence-seconds 1.159
covered 1 lost "1.5 s of silence after the ramp"
covered 2 partial "a last frame that is not whole"
covered 0 streamed "a streamed WAV, with arecord's size in its header"
covered 2 torn "a streamed WAV with a last frame that is not whole"
covered 0 tagged "another chunk after the audio"
covered 1 outside "1 s of the ramp outside the data chunk"
covered 2 promised "0.5 s less than the header promises"
covered 2 float "samples that are not PCM"
if [ "$NUMPY" = yes ]; then
	streamed() { # <want rc> <recording> <what is wrong> [argument...]
		want=$1; f=$T/cov/$2.raw; wrong=$3; shift 3
		expect "$want" "ramp-stream: $wrong" sh -c 'exec "$@" < "$0"' "$f" $PY "$HERE/ramp-stream.py" check 2 "$@"
	}
	for c in "0 good" "1 wrong" "1 silent" "1 short" "1 sound" "1 late" "1 lost" "1 partial"; do
		streamed "${c% *}" "${c#* }" "${c#* }"
	done
	streamed 0 short "0.49 s of ramp, asked for" 0.49
	streamed 2 silent "a length of 0" 0
	streamed 0 late "1.5 s of silence before the ramp, allowed" --max-silence-seconds 1.5
	streamed 0 edge "1.16 s of silence before the ramp, exactly what is allowed" --max-silence-seconds 1.16
	# the USB loop knows what was played: 1.5 s, and the silence round it is its own. In "endless" more comes back
	for c in "0 good" "1 wrong" "1 silent" "1 short" "1 sound" "0 late" "0 lost" "1 partial" "1 endless" "1 tailless" \
		"1 stopped"; do
		expect "${c% *}" "usb-ramp's checker: ${c#* }" \
			$PY "$HERE/samples/make-coverage.py" --usb-ramp "$T/cov/${c#* }.raw" 1.5
	done
	expect 1 "usb-ramp's checker: the first second lost" \
		$PY "$HERE/samples/make-coverage.py" --usb-ramp "$T/cov/headless.raw" 2.5
fi
# the capture tools count the audio in the packets, not the time between them
captured() { # <want rc> <capture> <what is wrong> [option...]
	want=$1; f=$T/cov/$2.pcap; wrong=$3; shift 3
	expect "$want" "aaf-analyze: $wrong" $PY "$HERE/aaf-analyze.py" "$f" "$@"
	expect "$want" "latency-peer: $wrong" $PY "$HERE/latency-peer.py" "$f" "$@"
}
captured 0 second "1 s of audio, the last packet 1 us early"
captured 1 under "one packet less than 1 s, the last one late"
captured 1 few "two packets 0.5 s apart"
captured 1 untimed "two packets 1 s apart, one without a time"
captured 1 headers "1 s of packets cut to their headers"
captured 1 second "a stream asked for that is not there" --stream 1 --stream 2
captured 1 two "a second stream without a time" --stream 1 --stream 2 --min-frames 8000
captured 2 torn "a capture that ends inside a packet"
captured 2 second "a length of 0" --min-seconds 0
expect 0 "latency-peer: the headers alone, their number asked for" \
	$PY "$HERE/latency-peer.py" "$T/cov/headers.pcap" --min-frames 8000
# --wav: only a good WAV takes its place. No failure touches what is there, least of all the capture
mkdir "$T/wav"
expect 1 "aaf-analyze: no WAV of packets cut to their headers" \
	$PY "$HERE/aaf-analyze.py" "$T/cov/headers.pcap" --stream 1 --min-frames 8000 --wav "$T/wav/new.wav"
echo old > "$T/wav/old.wav"
expect 1 "aaf-analyze: the same, over an older file" \
	$PY "$HERE/aaf-analyze.py" "$T/cov/headers.pcap" --stream 1 --min-frames 8000 --wav "$T/wav/old.wav"
cp "$T/cov/second.pcap" "$T/wav/a.pcap"
ln "$T/wav/a.pcap" "$T/wav/hard.wav"
ln -s a.pcap "$T/wav/soft.wav"
for f in a.pcap hard.wav soft.wav; do
	expect 2 "aaf-analyze --wav onto the capture itself, as $f" \
		$PY "$HERE/aaf-analyze.py" "$T/wav/a.pcap" --stream 2 --wav "$T/wav/$f"
done
if [ "$(ls "$T/wav" | tr '\n' ' ')" = "a.pcap hard.wav old.wav soft.wav " ] && [ "$(cat "$T/wav/old.wav")" = old ] &&
	cmp -s "$T/cov/second.pcap" "$T/wav/a.pcap"
then ok "aaf-analyze: the capture and the older file whole, nothing left beside them"; else bad "aaf-analyze --wav changed what was there"; ls -l "$T/wav"; fi
expect 0 "aaf-analyze: a good WAV takes the older file's place" \
	$PY "$HERE/aaf-analyze.py" "$T/wav/a.pcap" --stream 1 --wav "$T/wav/old.wav"
expect 0 "ramp-check on it" $PY "$HERE/ramp-check.py" "$T/wav/old.wav"
rm -rf "$T/cov"
$PY "$HERE/ramp-gen.py" "$T/regen.wav" --channels 2 --frames 4800 --lead-silence 64 > /dev/null
if cmp -s "$T/regen.wav" "$S/ramp-pass.wav"; then ok "ramp-gen reproduces ramp-pass.wav byte for byte"; else bad "ramp-gen output differs from ramp-pass.wav"; fi
expect 2 "ramp-gen usage error" $PY "$HERE/ramp-gen.py" "$T/x.wav" --channels 0
expect 2 "ramp-gen: one channel, whose first frame is silence" $PY "$HERE/ramp-gen.py" "$T/x.wav" --channels 1
expect 2 "ramp-gen: 256 channels in 8 bits, no room for a counter" $PY "$HERE/ramp-gen.py" "$T/x.wav" --channels 256 --shift 24
expect 0 "latency-peer pass sample" $PY "$HERE/latency-peer.py" "$S/latency-pass.pcap" --min-seconds 0.04
expect 1 "latency-peer pass sample, 0.05 s, without its length named" $PY "$HERE/latency-peer.py" "$S/latency-pass.pcap"
expect 1 "latency-peer fail sample (one 2.5 ms frame)" $PY "$HERE/latency-peer.py" "$S/latency-fail.pcap" --min-seconds 0.04
expect 2 "latency-peer usage error" $PY "$HERE/latency-peer.py" "$T/missing.pcap"

echo "V1.2 latency-peer.py against known injected latencies"
$PY "$S/make-samples.py" --v12 "$T/v12"
for res in ns us; do
	$PY "$HERE/latency-peer.py" "$T/v12/known-$res.pcap" --min-seconds 0.1 --allow-negative --max-us 1e9 \
		--csv "$T/v12/got-$res.csv" > /dev/null
	rc=$?
	if [ "$rc" -eq 0 ] && $PY -c 'import sys
k = [l.split(",") for l in open(sys.argv[1]).read().split()[1:]]
g = [l.split(",") for l in open(sys.argv[2]).read().split()[1:]]
if len(k) != len(g): print(f"{len(g)} frames reported, {len(k)} injected"); sys.exit(1)
err = [abs(int(b[4]) - int(a[2])) for a, b in zip(k, g)]
seq = all(int(a[1]) == int(b[1]) for a, b in zip(k, g))
print(f"{len(err)} frames, max |error| {max(err)} ns, sequence order {seq}")
sys.exit(0 if max(err) <= 1000 and seq else 1)' "$T/v12/known.csv" "$T/v12/got-$res.csv" > "$T/cmp" 2>&1
	then ok "$res capture: $(cat "$T/cmp")"; else bad "$res capture: $(cat "$T/cmp")"; fi
done
expect 1 "latency-peer fails on the negative latency without --allow-negative" \
	$PY "$HERE/latency-peer.py" "$T/v12/known-ns.pcap" --min-seconds 0.1 --max-us 1e9
expect 0 "latency-peer takes the -5 us frame within a talker's --lead-ns 5000" \
	$PY "$HERE/latency-peer.py" "$T/v12/known-ns.pcap" --min-seconds 0.1 --max-us 1e9 --lead-ns 5000
expect 1 "latency-peer fails on the -5 us frame past a talker's --lead-ns 4999" \
	$PY "$HERE/latency-peer.py" "$T/v12/known-ns.pcap" --min-seconds 0.1 --max-us 1e9 --lead-ns 4999

if [ "$SKIP_V13" = yes ]; then
	skip "V1.3 ramp-check.py on a 10-minute ramp" "--skip-v13"
else
	echo "V1.3 ramp-check.py on a 10-minute 8-channel ramp with three planted defects"
	$PY "$HERE/ramp-gen.py" "$T/r10.wav" --channels 8 --rate 48000 --seconds 600 \
		--drop-frame 5000000 --repeat-frame 12000000 --flip 20000000:5:17 > /dev/null
	$PY "$HERE/ramp-check.py" "$T/r10.wav" --json > "$T/r10.json"
	rc=$?
	if [ "$rc" -eq 1 ] && $PY -c 'import json, sys
r = json.load(open(sys.argv[1]))
ev = {e["kind"]: e for e in r["events"]}
want = [
  ("dropped frames 1", r["dropped_frames"] == 1),
  ("repeated frames 1", r["repeated_frames"] == 1),
  ("bit errors only ch5, 1 bit", r["bit_errors_per_channel"] == [0, 0, 0, 0, 0, 1, 0, 0]),
  ("drop at file frame 5000000, counter 5000000", ev.get("drop", {}).get("frame") == 5000000 and ev["drop"]["first_missing_counter"] == 5000000),
  ("repeat at file frame 12000000, counter 12000000", ev.get("repeat", {}).get("frame") == 12000000 and ev["repeat"]["counter"] == 12000000),
  ("flip at file frame 20000000, counter 20000000, ch 5 bit 17", ev.get("bit-error", {}).get("frame") == 20000000 and ev["bit-error"]["counter"] == 20000000 and ev["bit-error"]["bits"] == [[5, 17]]),
  ("3 events, 600 s checked", r["events_total"] == 3 and r["ramp_seconds_checked"] >= 599.99),
]
for name, good in want: print(("ok " if good else "BAD ") + name)
sys.exit(0 if all(g for _, g in want) else 1)' "$T/r10.json" > "$T/cmp" 2>&1
	then sed 's/^ok /  ok    /' "$T/cmp"; else sed 's/^/        /' "$T/cmp"; bad "V1.3 positions"; fi
	rm -f "$T/r10.wav"
fi

expect 0 "Q8 eight-channel NAPI placement" $PY "$HERE/test-q8-napi.py"

expect 0 "apply-ethcap-kernel.sh stopped by SIGTERM or SIGINT while it writes: every file as it was" \
	$PY "$HERE/test-ethcap-signal.py"

expect 0 "the SK jack's mixer at 0 dB once its card registers, after the codec's defaults (82-sk-jack-mixer.rules)" \
	sh "$HERE/test-sk-jack-mixer.sh"

expect 0 "usb0's control relay refused at S99usb_gadgets: gPTP and the bridge stopped, the slot not marked good" \
	sh "$HERE/test-relay-late.sh"

expect 0 "Q8 wire judge positive and planted loss" $PY "$HERE/test-q8-wire.py"
for s in check-q8-wire.py check-q8-stress.py; do
	expect 1 "$s refuses -O, which would remove its checks" $PY -O "$HERE/$s" "$T/missing"
	if grep -q 'without -O' "$T/out"; then ok "$s says so"; else bad "$s fails for another reason"; fi
done

expect 0 "Q8 aggregate CBS with AAF+CRF, saturated bulk and SSH (desk model)" \
	$PY "$HERE/test-q8-stress.py"

if [ "$FAILS" -eq 0 ]; then echo "SELFTEST: PASS"; exit 0; fi
echo "SELFTEST: FAIL ($FAILS)"
exit 1
