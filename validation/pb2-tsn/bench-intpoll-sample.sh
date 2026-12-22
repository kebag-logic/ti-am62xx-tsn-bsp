#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# bench-intpoll-sample.sh IFACE MINUTES - the INT pin's bench record (docs/link-policy.md, "The INT pin"), run ON the
# bridge (BusyBox sh). A CSV header, then one line now and one a minute after, MINUTES + 1 lines: the time (epoch
# seconds), each MDIO bus's reads of the PHY at address 0 (statistics/reads_0), then every counter of
# ethtool --phy-statistics IFACE, in ethtool's order. It reads sysfs and the driver's counters, no PHY register.
# A poll can come between the two: the buses are read before and after ethtool, and a sample in which they differ is
# taken again, 5 tries.
#
# usage: ssh bridge 'sh -s eth0 60' < bench-intpoll-sample.sh > intpoll.csv; then bench-intpoll-summary.py intpoll.csv
# Exit 1, with a message on stderr, if no MDIO bus has statistics, ethtool --phy-statistics fails or gives no counter,
# the counters' names change between two samples, or the buses change during ethtool 5 times running: the record
# stops there.
# Desk test only: INTPOLL_SYS stands in for /sys; ethtool is taken from PATH.
set -eu
[ $# -eq 2 ] && [ "$2" -ge 0 ] 2>/dev/null || { echo "usage: bench-intpoll-sample.sh IFACE MINUTES" >&2; exit 2; }
iface=$1
minutes=$2
fail() { echo "bench-intpoll-sample.sh: $*" >&2; exit 1; }
buses=$(ls "${INTPOLL_SYS:-/sys}"/class/mdio_bus/*/statistics/reads_0 2>/dev/null) || buses=
[ -n "$buses" ] || fail "no MDIO bus statistics (class/mdio_bus/*/statistics/reads_0)"

# counters: names=",name,..." and values=",value,..." for the "  name: value" lines of ethtool
counters() {
	out=$(ethtool --phy-statistics "$iface") || fail "ethtool --phy-statistics $iface failed"
	names=$(printf '%s\n' "$out" | awk -F': *' '$2 ~ /^[0-9]+$/ { sub(/^ +/, "", $1); printf ",%s", $1 }')
	values=$(printf '%s\n' "$out" | awk -F': *' '$2 ~ /^[0-9]+$/ { printf ",%s", $2 }')
	[ -n "$names" ] || fail "ethtool --phy-statistics $iface: no counter"
}

# bus_reads: ",value" for each bus, in order
bus_reads() {
	for r in $buses; do
		printf ',%s' "$(cat "$r")"
	done
}

# snapshot: reads=",value,..." of the buses and the counters, the buses unchanged across ethtool
snapshot() {
	tries=0
	while :; do
		reads=$(bus_reads)
		counters
		[ "$(bus_reads)" != "$reads" ] || return 0
		tries=$((tries + 1))
		[ "$tries" -lt 5 ] || fail "the MDIO reads changed during ethtool 5 times running"
	done
}

counters
header=$names
printf epoch
for r in $buses; do
	bus=${r%/statistics/reads_0}
	printf ',%s/reads_0' "${bus##*/}"
done
echo "$header"
i=0
while :; do
	line=$(date +%s)
	snapshot
	[ "$names" = "$header" ] || fail "the counters changed: $names"
	echo "$line$reads$values"
	[ "$i" -lt "$minutes" ] || break
	i=$((i + 1))
	sleep 60
done
