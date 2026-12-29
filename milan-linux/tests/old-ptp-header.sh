#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# old-ptp-header.sh - the compiler's own <linux/ptp_clock.h>, in two forms: with PTP_SYS_OFFSET_EXTENDED's clock named
# (Linux 6.12 and later) and without (before). Whichever the host has, the other is made from it, so a build is
# tested with both.
# usage: old-ptp-header.sh "<cc>" <directory>    writes <directory>/old and <directory>/new, each for -I
set -eu
cc=${1:?usage: old-ptp-header.sh "<cc>" <directory>}
out=${2:?usage: old-ptp-header.sh "<cc>" <directory>}
mkdir -p "$out/old/linux" "$out/new/linux"
# $cc unquoted: it may hold a wrapper or options
header=$(printf '#include <linux/ptp_clock.h>\n' | $cc -E -x c - | sed -n 's/^# [0-9]* "\(.*\/linux\/ptp_clock\.h\)".*/\1/p' | head -n 1)
[ -f "$header" ] || { echo "old-ptp-header.sh: $cc finds no linux/ptp_clock.h" >&2; exit 1; }

struct='/^struct ptp_sys_offset_extended {/,/^};/'
sed "$struct"'{/__kernel_clockid_t[[:space:]]*clockid;/d; s/rsv\[2\];/rsv[3];/;}' "$header" > "$out/old/linux/ptp_clock.h"
sed "$struct"'{s/^\([[:space:]]*\)unsigned int rsv\[3\];.*/\1__kernel_clockid_t clockid;\n\1unsigned int rsv[2];/;}' "$header" \
	> "$out/new/linux/ptp_clock.h"

# each form is what its name says, or the tests after this one would build the same thing twice
words() { sed -n "$struct"p "$out/$1/linux/ptp_clock.h" | tr -s '[:space:]' ' '; }
case $(words old) in *clockid*) old= ;; *'unsigned int rsv[3];'*) old=1 ;; *) old= ;; esac
case $(words new) in *'__kernel_clockid_t clockid; unsigned int rsv[2];'*) new=1 ;; *) new= ;; esac
[ "$old$new" = 11 ] || { echo "old-ptp-header.sh: $header holds neither form of ptp_sys_offset_extended" >&2; exit 1; }
echo "old-ptp-header.sh: both forms made from $header"
