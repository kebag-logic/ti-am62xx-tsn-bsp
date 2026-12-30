#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The ordered and atomic instructions on each path through one function of an AArch64 disassembly.

A compiler lays a function's blocks out as it likes, so the order in the listing is not the order in which they run:
one version puts a rare branch in the middle, another after the return. This follows the branches instead, from the
function's first instruction to each return, and prints each different sequence once, one path a line.

Usage: asm_paths.py <objdump -d --no-show-raw-insn listing> <function>
"""
import re
import sys

ORDERED = re.compile(r"ldar|ldapr|stlr|lda?xr|stl?xr|cas|swp|ldadd|ldclr|ldset|dmb")
INSN = re.compile(r"\s*([0-9a-f]+):\t(\S+)\s*(.*)")
CONDITIONAL = re.compile(r"b\.|bc\.|cbn?z$|tbn?z$")
LONGEST = 32  # more ordered instructions than any path has: a loop around one


def body(listing, name):
    """The function's instructions, {address: (mnemonic, operands)}; the compiler's one clone of it counts too."""
    head = re.compile(rf"[0-9a-f]+ <{re.escape(name)}(\.[a-z]+\.[0-9]+)?>:$")
    insns, inside = {}, False
    for line in listing:
        if line.rstrip().endswith(">:"):
            inside = bool(head.match(line))
        elif inside and (m := INSN.match(line)):
            insns[int(m[1], 16)] = (m[2], m[3].split("//")[0].strip())
    return insns


def after(insns, addr):
    """The addresses that can run after the one at addr: none after a return."""
    op, args = insns[addr]
    if op == "ret":
        return []
    if op == "br":
        raise ValueError(f"{addr:x}: an indirect branch cannot be followed")
    follow = [] if op == "b" else [addr + 4]
    if op == "b" or CONDITIONAL.match(op):
        follow.append(int(re.search(r"([0-9a-f]+) <", args)[1], 16))
    for a in follow:
        if a not in insns:
            raise ValueError(f"{addr:x}: {op} leaves the function")
    return follow


def paths(insns):
    """The set of the sequences of ordered instructions, a fence with its option (dmb.ishld)."""
    found, seen, todo = set(), set(), [(min(insns), ())]
    while todo:
        state = todo.pop()
        if state in seen:
            continue
        seen.add(state)
        addr, ops = state
        op, args = insns[addr]
        if ORDERED.match(op):
            ops += (f"dmb.{args}" if op == "dmb" else op,)
        if len(ops) > LONGEST:
            raise ValueError(f"{addr:x}: a loop around an ordered instruction")
        follow = after(insns, addr)
        if not follow:
            found.add(ops)
        todo += [(a, ops) for a in follow]
    return found


def main():
    listing, name = sys.argv[1:]
    with open(listing, encoding="utf-8") as f:
        insns = body(f, name)
    if not insns:
        sys.exit(f"asm_paths.py: no function {name} in {listing}")
    try:
        found = paths(insns)
    except ValueError as e:
        sys.exit(f"asm_paths.py: {name}: {e}")
    for ops in sorted(found):
        print(" ".join(ops) or "none")


if __name__ == "__main__":
    main()
