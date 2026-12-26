#!/bin/bash
# SPDX-License-Identifier: MIT
# The host's half of the full load, run-ab.py's one load unit: usb0's TCP both ways, and UDP through the bridge's relay
# to the partner. No client starts once stop.txt is there. When one of the two ends, load-ended says so, which stops
# the run, and the other goes on until the boards are saved. Its settings are the bench file's, in the environment, and
# OUT, the run directory, for the logs; SECS, its longest life.
set -u
cd "$OUT" || exit 2
ip=("$IPERF3" -t "$SECS" -i 1 --timestamps=%s --forceflush)

usb0() {                                # the bridge's server starts with its load: tried until the first interval
	until [ -e stop.txt ] || "${ip[@]}" -c "$BRIDGE_LL%$HOST_IF" --bidir -b "${NCM_MBPS}M" --logfile iperf-ncm.txt ||
		grep -qs bits/sec iperf-ncm.txt; do sleep 0.2; done
	echo "usb0's iperf3 ended" >> load-ended
}
relay() {
	[ -e stop.txt ] || "${ip[@]}" -c "$PARTNER_LL%$HOST_IF" -u -b "${RELAY_MBPS}M" -l 1200 --logfile iperf-relay.txt
	echo "the relay's iperf3 ended" >> load-ended
}

relay &
usb0 &
wait
