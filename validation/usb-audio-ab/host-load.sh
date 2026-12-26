#!/bin/bash
# SPDX-License-Identifier: MIT
# The host's half of the full load, run-ab.py's one load unit: usb0's TCP both ways, UDP through the bridge's relay
# to the partner, a login to the bridge every 10 s, and AECP reads of its input 1 every 2 s. It ends, and its unit
# with it, as soon as one of the four does. Its settings are the bench file's, in the environment, and:
#   OUT  the run directory, for the logs     SECS  its longest life     CID  the AECP controller's entity ID
set -u
H=$(cd "$(dirname "$0")" && pwd)
cd "$OUT" || exit 2
ip=("$IPERF3" -t "$SECS" -i 1 --timestamps=%s --forceflush)

poll() {                                # NAME PERIOD LIMIT COMMAND...: it ends after LIMIT s without a success
	last=$SECONDS
	while [ $((SECONDS - last)) -le "$3" ]; do
		if "${@:4}" > /dev/null 2>&1; then last=$SECONDS; echo "$(date +%s) ok" >> "poll-$1.log"; fi
		sleep "$2"
	done
}
aecp() {                                # both reads answered whole
	for op in getfmt cnt; do
		sudo -n timeout 10 python3 -I "$H/aecp-ctl.py" --controller "$CID" "$HOST_IF" aecp-poll "$op" "$BRIDGE_EID" in 1 ||
			return 1
	done
}
usb0() {                                # the bridge's server starts with its load: tried until the first interval
	until "${ip[@]}" -c "$BRIDGE_LL%$HOST_IF" --bidir -b "${NCM_MBPS}M" --logfile iperf-ncm.txt ||
		grep -q bits/sec iperf-ncm.txt; do sleep 0.2; done
}

"${ip[@]}" -c "$PARTNER_LL%$HOST_IF" -u -b "${RELAY_MBPS}M" -l 1200 --logfile iperf-relay.txt &
usb0 &
poll ssh 10 25 timeout 30 "$SSH" -n -T "$BRIDGE_SSH" cat /proc/loadavg &
poll aecp 2 10 aecp &
wait -n
