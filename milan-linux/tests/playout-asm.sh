#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The gate's orders as the instructions an ARMv8.3 core runs (#125). There an
# acquire load becomes LDAPR, which an earlier STLR does not order: the busy = 1
# store then the check of the gate (V), and the close then the quiet load, hold
# only as seq_cst, so V and the quiet load must be LDAR. On the A53 both orders
# give LDAR, which is why this builds for +rcpc. Built without inlining, so that
# each step of the gate is its own function. The writers and the gate have no
# exclusive pair and no read-modify-write, and playout_main no exclusive pair.
# A run's frames (#151, #179's A') are its cells and outputs, then one release
# fence (publish_fence: DMB ISHLD and DMB ISHST, or DMB ISH), then its tags,
# relaxed (store_tags): in each writer the fence lies after every store of the
# cells and outputs and before the tags, by the order of the instructions, not
# by a count of DMBs. The take acquires each commit, and skip() stores next and
# then done, with no fence or loop.
# The writers acquire next and done before they copy, and the take releases
# done after each copy: besides each claim's STLR and fence, STLRs remain.
# Skipped where there is no aarch64-linux-gnu-gcc.
# Usage: tests/playout-asm.sh <output directory>   (from milan-linux/)
set -eu
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
od=${AARCH64_OBJDUMP:-aarch64-linux-gnu-objdump}
if ! command -v "$cc" >/dev/null || ! command -v "$od" >/dev/null; then
	echo "check-playout-asm: SKIP, no $cc"
	exit 0
fi
out=${1:?the output directory}
mkdir -p "$out"
"$cc" -std=gnu11 -O2 -march=armv8.3-a+rcpc -fno-inline -Isrc -Iconfig -c src/playout.c -o "$out/playout-rcpc.o"
"$od" -d --no-show-raw-insn "$out/playout-rcpc.o" >"$out/playout-rcpc.dis"

# A function's ordered and atomic instructions, in program order (its body,
# or the compiler's one clone of it, such as commit.isra.0)
ops() {
	awk -v n="$1" '$2 == "<" n ">:" || $2 ~ "^<" n "\\.[a-z]+\\.[0-9]+>:$" { on = 1; next } /^[0-9a-f]+ </ { on = 0 }
		on && $2 ~ /^(ldar|ldapr|stlr|ld[a]?xr|st[l]?xr|cas|swp|ldadd|ldclr|ldset|dmb)/ { printf "%s ", $2 }' \
		"$out/playout-rcpc.dis"
}

fails=0
want() {
	local fn="$1" re="$2" what="$3" got
	got=$(ops "$fn")
	if [[ "$got" =~ $re ]]; then
		echo "[PASS] $fn: $what ($got)"
	else
		echo "[FAIL] $fn: $what; found: ${got:-nothing}"
		fails=$((fails + 1))
	fi
}

want enter '^(ldar|ldapr) stlr ldar stlr $' "L0, busy = 1, V as LDAR, and the refusal's busy = 0"
want leave '^stlr $' "busy = 0, a release"
want gate_quiet '^ldar $' "the quiet load as LDAR"
want gate_close '^stlr $' "the close, a store"
want gate_open '^stlr $' "the open, a store"
got=$(awk '$2 ~ /^<publish_fence(\.[a-z]+\.[0-9]+)?>:$/ { on = 1; next } /^[0-9a-f]+ </ { on = 0 }
	on && NF > 1 && $2 !~ /^(ret|nop)$/ { printf "%s %s ", $2, $3 }' "$out/playout-rcpc.dis")
if [[ "$got" =~ ^(dmb\ ish|dmb\ ishld\ dmb\ ishst)\ $ ]]; then
	echo "[PASS] publish_fence: the run's release fence, and nothing else ($got)"
else
	echo "[FAIL] publish_fence: the run's release fence, and nothing else; found: ${got:-nothing}"
	fails=$((fails + 1))
fi
want store_tags '^$' "the tags, relaxed: no release and no fence"
# A writer's stores (S, not those of its own frame on sp), its copies (M), its
# calls of publish_fence (F) and of store_tags (R), in the order of the
# instructions: a store or a copy, then F, then at once R, and no R before F
fenced() {
	awk -v n="$1" '$2 == "<" n ">:" || $2 ~ "^<" n "\\.[a-z]+\\.[0-9]+>:$" { on = 1; next } /^[0-9a-f]+ </ { on = 0 }
		on && $2 ~ /^st/ && $0 !~ /\[sp/ { printf "S" }
		on && ($2 == "bl" || $2 == "b") && $4 ~ /^<memcpy/ { printf "M" }
		on && ($2 == "bl" || $2 == "b") && $4 ~ /^<publish_fence/ { printf "F" }
		on && ($2 == "bl" || $2 == "b") && $4 ~ /^<store_tags/ { printf "R" }' "$out/playout-rcpc.dis"
}
for fn in store_adjacent store_routed span; do
	got=$(fenced "$fn")
	if [[ "$got" =~ ^[^FR]*[SM][^FR]*FR ]]; then
		echo "[PASS] $fn: the cells and outputs, the fence, then the tags ($got)"
	else
		echo "[FAIL] $fn: the cells and outputs, the fence, then the tags; found: ${got:-nothing}"
		fails=$((fails + 1))
	fi
done
got=$(awk '$2 == "<store_tags>:" { on = 1; next } /^[0-9a-f]+ </ { on = 0 } on && $2 ~ /^st/' "$out/playout-rcpc.dis" | wc -l)
if [ "$got" -gt 0 ]; then
	echo "[PASS] store_tags: stores the tags ($got stores)"
else
	echo "[FAIL] store_tags: stores no tag"
	fails=$((fails + 1))
fi
want take_frame '^(ldar|ldapr) $' "each commit acquired"
want skip '^stlr stlr $' "next, then done, two stores"
want span '^(ldar|ldapr) (ldar|ldapr) ' "next and done acquired before the copy"
want routed '^(ldar|ldapr) (ldar|ldapr) ' "next and done acquired before the copy"
got=$(ops take)
stlr=$(grep -o 'stlr' <<<"$got" | wc -l)
dmb=$(grep -o 'dmb' <<<"$got" | wc -l)
if [ "$stlr" -gt "$dmb" ] && [[ "$got" =~ ^stlr\ dmb\  ]]; then
	echo "[PASS] take: each claim an STLR and a fence, and done an STLR after the copy ($got)"
else
	echo "[FAIL] take: each claim an STLR and a fence, and done an STLR after the copy; found: ${got:-nothing}"
	fails=$((fails + 1))
fi
# The same order in the product's build (-O2 -mcpu=cortex-a53), where the
# helpers are inlined into record and span: each store and copy classed by the
# source line it comes from (the debug lines: -g changes no instruction). C a
# store or copy of the cells and outputs, F the fence's DMBs, T a tag's store.
# In the order of the instructions each writer is one or more runs of C, then
# F, then T: record twice (8 adjacent outputs, and any routes), span once.
"$cc" -std=gnu11 -O2 -mcpu=cortex-a53 -g -Isrc -Iconfig -c src/playout.c -o "$out/playout-a53.o"
"$od" -d -l --no-show-raw-insn "$out/playout-a53.o" >"$out/playout-a53.dis"
line_of() { grep -nF -- "$1" src/playout.c | cut -d: -f1 | tr '\n' ' '; }
cells="$(line_of '->mask = mask;')$(line_of 'memcpy(cell')$(line_of 'memcpy(&p->ring[slot(p, g) * ch + off]')$(line_of 'cell[routes[r].out] = in[routes[r].channel];')"
fence=$(line_of 'atomic_thread_fence(memory_order_release);')
tag=$(line_of 'atomic_store_explicit(&c->tag, g, memory_order_relaxed);')
inlined() {
	awk -v n="$1" -v cells=" $cells" -v fence=" $fence" -v tag=" $tag" '
		/^[0-9a-f]+ <.*>:$/ { on = ($2 == "<" n ">:") }
		/playout\.c:[0-9]+/ { match($0, /playout\.c:[0-9]+/); ln = " " substr($0, RSTART + 10, RLENGTH - 10) " " }
		on && /^ +[0-9a-f]+:/ {
			c = ""
			if ($2 ~ /^st/ && $0 !~ /\[sp/) c = index(tag " ", ln) ? "T" : index(cells " ", ln) ? "C" : ""
			else if ($2 == "bl" && $0 ~ /<memcpy/) c = index(cells " ", ln) ? "C" : ""
			else if ($2 == "dmb") c = index(fence " ", ln) ? "F" : ""
			if (c != "" && c != last) { printf "%s", c; last = c }
		}' "$out/playout-a53.dis"
}
for w in "record:2:both of its paths" "span:1:its one path"; do
	IFS=: read -r fn runs paths <<<"$w"
	got=$(inlined "$fn")
	n=$(grep -o 'CFT' <<<"$got" | wc -l)
	if [[ "$got" =~ ^(CFT)+$ ]] && [ "$n" -eq "$runs" ]; then
		echo "[PASS] $fn, -O2 -mcpu=cortex-a53: the cells and outputs, the fence, then the tags, in $paths ($got)"
	else
		echo "[FAIL] $fn, -O2 -mcpu=cortex-a53: the cells and outputs, the fence, then the tags, in $paths; found: ${got:-nothing}"
		fails=$((fails + 1))
	fi
done
got=$(awk -v fence=" $fence " '/playout\.c:[0-9]+/ { match($0, /playout\.c:[0-9]+/); ln = " " substr($0, RSTART + 10, RLENGTH - 10) " " }
	/^ +[0-9a-f]+:/ && $2 == "dmb" && index(fence, ln) { printf "%s %s ", $2, $3 }' "$out/playout-a53.dis")
if [[ "$got" =~ ^((dmb\ ish|dmb\ ishld\ dmb\ ishst)\ )+$ ]]; then
	echo "[PASS] the fence, -O2 -mcpu=cortex-a53: a release fence each time ($got)"
else
	echo "[FAIL] the fence, -O2 -mcpu=cortex-a53: a release fence each time; found: ${got:-nothing}"
	fails=$((fails + 1))
fi
for fn in span routed store_adjacent store_routed publish_fence store_tags record eligible committed playout_write_span playout_write_record playout_write_row take; do
	want "$fn" '^((ldar|ldapr|stlr|dmb)[a-z]* )*$' "no exclusive pair and no read-modify-write"
done
want playout_main '^(((ldar|ldapr|stlr|dmb|cas|swp|ldadd|ldclr|ldset)[a-z]*) )*$' "no exclusive pair"

if [ "$fails" -ne 0 ]; then
	echo "check-playout-asm: FAIL ($fails)"
	exit 1
fi
echo "check-playout-asm: PASS"
