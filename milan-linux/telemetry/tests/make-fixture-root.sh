#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# Usage: sh make-fixture-root.sh DIR
# The board tree the exporter's host test reads (milan-telemetryd -r DIR): a
# small /proc, /sys, /run and /etc with fixed values, so test_exporter.py can
# predict every sample. The PIDs match the writers in fixture_blocks.c.
set -eu
[ "$#" -eq 1 ] || { echo "usage: sh make-fixture-root.sh DIR" >&2; exit 2; }
DIR=$1

# put PATH: write stdin to DIR/PATH
put() {
	mkdir -p "$(dirname "$DIR/$1")"
	cat > "$DIR/$1"
}

# value PATH TEXT: a one-line file
value() {
	printf '%s\n' "$2" | put "$1"
}

# thread PID TID NAME UTIME STIME NONVOLUNTARY: one task of a process, with
# the stat line's 52 fields as the kernel writes them (utime and stime are
# fields 14 and 15)
thread() {
	t=proc/$1/task/$2
	value "$t/comm" "$3"
	printf 'Name:\t%s\nvoluntary_ctxt_switches:\t7\nnonvoluntary_ctxt_switches:\t%s\n' "$3" "$6" | put "$t/status"
	tail="0 0 20 0 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
	value "$t/stat" "$2 ($3) S $1 0 0 0 -1 4194560 0 0 0 0 $4 $5 $tail"
}

# process PID NAME RESIDENT_PAGES: the process files; its threads follow
process() {
	value "proc/$1/comm" "$2"
	value "proc/$1/stat" "$1 ($2) S 1 $1 $1 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 0 0 0"
	value "proc/$1/statm" "2000 $3 300 40 0 600 0"
}

put proc/stat <<'X'
cpu  4006 46 8006 120006 166 206 246 286 0 0
cpu0 1000 10 2000 30000 40 50 60 70 0 0
cpu1 1001 11 2001 30001 41 51 61 71 0 0
cpu2 1002 12 2002 30002 42 52 62 72 0 0
cpu3 1003 13 2003 30003 43 53 63 73 0 0
intr 12345 0 0
ctxt 99999
btime 1700000000
processes 500
procs_running 1
procs_blocked 0
X

put proc/meminfo <<'X'
MemTotal:         446464 kB
MemFree:          200000 kB
MemAvailable:     300000 kB
Buffers:            1000 kB
Cached:            50000 kB
SwapCached:            7 kB
Shmem:              1000 kB
Slab:              20000 kB
HugePages_Total:       4
HugePages_Free:        3
Hugepagesize:       2048 kB
X

# the rows the exporter classes (cpsw, usb twice, mmc twice) and rows it skips
put proc/interrupts <<'X'
           CPU0       CPU1       CPU2       CPU3
 11:        100          0          0          0 GICv3 27 Level arch_timer
200:       1000          1          2          3 INTA 12 Edge 8000000.ethernet
201:         10         20         30         40 GICv3 129 Level dwc3
202:          5          6          7          8 GICv3 165 Level mmc1
203:          9          9          9          9 GICv3 166 Level mmc0
204:          1          1          1          1 GICv3 167 Level xhci-hcd:usb1
IPI0:         50         60         70         80 Rescheduling interrupts
Err:          0
X

value proc/sys/kernel/osrelease 6.12.0-fixture

process 4242 milan-mediad 500
thread 4242 4242 milan-mediad 300 40 1
thread 4242 4250 milan-talker 5000 100 11
thread 4242 4251 milan-listener 6000 200 22
thread 4242 4252 milan-playout 700 30 3
thread 4242 4255 milan-rx 80 8 0
thread 4242 4256 milan-rx 90 9 0
# a name with a quote and a backslash: it must reach the page sanitised
thread 4242 4257 'bad name"\' 1 1 0
process 4243 milan-ctrld 400
thread 4243 4243 milan-ctrld 400 50 2
thread 4243 4260 milan-identify 10 1 0
process 4244 flexptpd 300
thread 4244 4244 flexptpd 900 90 4
# not a Milan daemon: never on the page
process 4300 sshd 100
thread 4300 4300 sshd 5 5 0

value sys/class/thermal/thermal_zone0/type main0_thermal
value sys/class/thermal/thermal_zone0/temp 45123
value sys/class/thermal/thermal_zone1/type main1_thermal
value sys/class/thermal/thermal_zone1/temp 47000
value sys/class/thermal/cooling_device0/type thermal-cpufreq-0
value sys/class/thermal/cooling_device0/cur_state 0
value sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq 1250000
value sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq 1250000

value sys/fs/cgroup/sessions/memory.current 1048576
value sys/fs/cgroup/system/memory.current 2097152
value sys/fs/cgroup/bulk/memory.current 0
value sys/fs/cgroup/telemetry/memory.current 3145728
# events GROUP HIGH OOM_KILL
events() {
	printf 'low 0\nhigh %s\nmax 9\noom 8\noom_kill %s\noom_group_kill 0\nsock_throttled 0\n' "$2" "$3" |
		put "sys/fs/cgroup/$1/memory.events"
}
events sessions 11 1
events system 0 0
events bulk 22 2
events telemetry 33 0

value sys/block/mmcblk1/stat "       1        2        3        4        5        6      777        8        9       10       11"

# net DEV RXB TXB RXP TXP RXD TXD RXE TXE UP DOWN
net() {
	d=sys/class/net/$1
	value "$d/statistics/rx_bytes" "$2"
	value "$d/statistics/tx_bytes" "$3"
	value "$d/statistics/rx_packets" "$4"
	value "$d/statistics/tx_packets" "$5"
	value "$d/statistics/rx_dropped" "$6"
	value "$d/statistics/tx_dropped" "$7"
	value "$d/statistics/rx_errors" "$8"
	value "$d/statistics/tx_errors" "$9"
	shift 9
	value "$d/carrier_up_count" "$1"
	value "$d/carrier_down_count" "$2"
}
net eth0 1000 2000 10 20 1 2 3 4 5 4
value sys/class/net/eth0/carrier 1
value sys/class/net/eth0/speed 100
net usb0 3000 4000 30 40 5 6 7 8 2 1
value sys/kernel/config/usb_gadget/g/functions/ncm.usb0/bulk_mbps 50

put run/rcS.events <<'X'
1.50 begin ordinary S02provision
1.75 end=0 ordinary S02provision
2.00 begin ./S51cgroups start
2.40 end=0 ./S51cgroups start
3.00 begin ordinary S95avb
5.25 end=0 ordinary S95avb
6.00 begin ordinary S99bootgood
X
value run/board pocketbeagle2

put etc/os-release <<'X'
NAME=Buildroot
VERSION_ID="4.1.0"
VERSION="4.1.0-fixture"
BUILD_ID="4.1.0-fixture"
X
mkdir -p "$DIR/data/etc/avb"
