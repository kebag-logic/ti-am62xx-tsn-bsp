#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The listener margin's gate (#179) and M0's frozen K, from milan-mediad -Z's bank lines (AVB_LOOP_STATS=1).

Usage:
  margin-gate.py gate MANIFEST [--json OUT]           a candidate's gated legs against BASE
  margin-gate.py freeze MANIFEST OUT                  K from the paired anchors, BASE and FIX, frozen with its fit
  margin-gate.py replay FROZEN RESULTS [--json OUT]   M0's replay on the frozen K, and what M0 decides

MANIFEST, JSON: {"loop": "listener", "windows": [{"variant": "BASE", "pair": 1, "log": PATH}, ...]}, no member twice
in an object, each window those three and nothing else, a pair a whole number from 1. Two variants, BASE and one other
(the candidate; FIX for freeze), each in the same pairs, one window each a pair: the gate takes exactly 6 pairs, the
freeze 2 or more. PATH is a window's copy of /run/avb/loop-slow.log, relative to the manifest: one run of milan-mediad,
its settings line first. No file serves twice, by its path, its bytes or its run.

A window is valid only if (R1, R3): its settings line says the loop's stats on and the diagnostics off, and ends with
the run's id (<boot id>/<64 random bits>); its banks ("<loop> 10 s #N: ...") are numbered 1, 2, ... with none missing,
each whole line parsed and signed as the logger signs it: "; run <the run's id>; bins <its bins in all three sets>;
crc32 <the CRC-32 of the line up to there>", the run the window's, the bins those it holds; none missed a handoff or
spans more than one request; each bank has each of its sections once (the total, the ring, the tail's subset, the
passes over 30 us in total, even when it holds none, the table by PDUs, its records and drops by kind, and its late
PDUs by input), no bin or count twice; each bank's passes are all binned, by their total, by their ring and in the
table by PDUs, and are the passes since the bank before ("to pass P"); the subset holds every pass above the total's
30.00 us bin and of that bin's at most all, each of its bins within the ring's, and each set's longest pass lies in its
top bin; the last bank is the teardown's, once ("<loop> 10 s teardown #N: ...", checked as every bank and pooled in
no leg): the passes after the bank the stop request closed, while socket mode was put back; and the run's end line is
there once, after it, naming both: "<loop> 10 s end: #N to pass P; teardown #T to pass Q; records slow S, kept K; late
by input <the report's late PDUs, one count an input>; run <the run's id>; crc32 <...>", signed as a bank is.
Housekeeping takes the last graded bank at the stop request, before any of socket mode is put back, and writes the end
line once both loops have stopped: the teardown's bank, every record, then the report as the listener's thread ended;
and only if every line of the run before it was written, so a lost line, a copy cut short or taken before the stop has
none. Each record (a slow pass; a kept one, not slow with a late PDU; a rebind's drain, "rebind #R of inputs I,J after
pass N", or an untimed pass, "after pass N") is signed as its bank is, "; run <the run's id>; <slow|kept> rec <S>;
crc32 <...>", S its number in its ring from 0 with none missing or twice, slow passes in the slow ring and the rest in
the kept one, each ring's as many as the end line says; a timed pass (slow or kept) in one record only, each ring's
after the one before; a rebind one event, R 1, 2, ... in the run with none missing or twice, its record there whatever
it counted; each lies in the bank whose passes hold it (a timed pass in (from, to], the others after a pass in [from,
to), or the last bank's last pass), before the end line, its late PDUs at least each input's and at most their sum,
and no more than its PDUs (pdus + sock, when it says both), a slow pass over the banks' slow time and a kept one not.
Each delivery is credited to the input written to: a record's writes are those by input, each input's late PDUs at
most its writes, and a rebind's none for the inputs it bound again (its backlog goes to the others). Each bank's
records by kind are those in the file, and it drops none: for each input, the late PDUs the bank counted equal those in
its records plus those in its dropped ones, exactly; and, since a record dropped is refused, the report's at the end
equal those of every record, the teardown's too, exactly. The gate and the freeze refuse an invalid window:
missing or extra input is never a pass.

The legs (DESIGN-151-margin.md section 2), every window pooled exactly from its banks:
- the per-PDU step, gated: K is the PDU counts 1 to 8 with at least 200 passes in every window of both variants.
  In each window the least-squares slope, with an intercept and each k weighted the same, of the mean ring time at k
  against k. Over the pairs, the candidate's slope minus BASE's: its mean and two-sided 95 % Student t interval.
  Passes at a mean of 0.31 us or less; unresolved when the interval holds 0.31. Fewer than 3 counts in K decide
  nothing.
- the rate over 100 us, gated (R2): the passes over 100 us and the passes, pooled by variant. Passes if
  candidate_over100 x BASE_passes <= BASE_over100 x candidate_passes, in integers, both exposures positive. The
  conditional exact test, the rate ratio and its 95 % interval are reported only: they never change the verdict.
- the tail, gated: the ring p99 of the passes over 30 us in total, pooled, within BASE's + 2.5 us. Ambiguous when
  the bins that hold them do not decide it; unresolved when the pairs' differences straddle 2.5 us.
- the ring max, gated: the candidate's exact longest ring below 110 us.
- the all-pass ring p99, a no-regression check within BASE's + 2.5 us, and the ring time 33 passes a million exceed,
  reported.
The zero counters (underruns, placements, jumps, USB misses, late talker frames) are not in these files.

freeze writes K, the anchors' slopes and their difference D, the fit (equal weights, a fitted intercept) and each
anchor's sha256. replay takes M0's paired results (DESIGN-151-margin.md section 4), JSON: {"combined": ARM, "pairs":
[{"BASE": {"run": RUN, "banks": [FIRST, LAST], "sizes": {"k": {"n": N, "sum_ns": S, "sq_ns2": Q}, ...}}, "FIX": {...},
"FIX_overlap": {...}, ARM: {...}, ...}, ...]}, each block with the run it was measured in as its logger names it (<boot
id>/<64 bits in hex>) and the banks it pools, 10 pairs or more, each with the same variants: BASE; FIX twice, as two
separate series: FIX, run disjoint from the arms, the control, and FIX_overlap, run overlapping them as the arms do,
what they recover from; and the candidate arms, ARM the one of F1 + F2 + A' + H together. Refused: a member twice in an
object; a size not written plainly ("07"); a size not exactly its whole n (1 or more), sum_ns and sq_ns2, or with sq_ns2
below sum_ns squared over n; two blocks of one run, in a pair or across them; a block whose replays of K are another's,
whatever its other sizes. In each pair and variant it fits exactly the frozen K the same way (R4); sizes outside K are
stress cases, reported, never fitted; a size of K missing anywhere: inconclusive. The replay is the board's (valid) when
the control is, the mean FIX - BASE difference within 15 % of D and each mean step within 15 % of its anchor's, and
FIX_overlap's mean step lies within 15 % of the anchors' FIX; otherwise invalid, and nothing is decided. FIX_overlap's
mean shift from FIX is reported. Then for each arm, over the pairs, with its two-sided 95 % Student t interval on the
pairs less one degrees of freedom: the residual (the arm's slope minus BASE's) and the fraction of the loss it recovers
in its own block, (FIX_overlap's slope - the arm's) / D. The budget is the fraction that leaves the gate's 0.31 us a
PDU: (D - 0.31) / D. For the combined arm: (b) not needed when the interval's low end reaches the budget, (b) needed
when its high end is below it, inconclusive when the interval spans it.

--json writes the result; an unbounded value (a bin's open end, a ratio over a zero at BASE) is the string
"unbounded".

Exit status: 0 pass, frozen, or M0 decided; 1 fail or an invalid replay; 2 unresolved, ambiguous, too little common
data or inconclusive; 3 an invalid window or bad input.
"""
import hashlib
import json
import math
import os
import re
import sys
import zlib

BIN_NS = 250
BINS = 1024
PDUS = 10                       # 0 to 8, and 9 or more
K_MIN_PASSES = 200
STEP_GATE_US = 0.31
TAIL_GATE_US = 2.5
MAX_GATE_US = 110.0
VALIDATE = 0.15
GATE_PAIRS = 6                  # M2: 6 windows a variant, paired
REPLAY_PAIRS = 10               # M0: at least 10 paired blocks
AT_97_5 = 97500 // BIN_NS       # the total's bin from 97.5 us on
SUBSET_BIN = 30000 // BIN_NS    # the total's bin from 30.00 us on: the subset is the passes over 30 us in total
SERIES = ('BASE', 'FIX', 'FIX_overlap')     # M0's series that are not arms
UNBOUNDED = 'unbounded'

PASS, FAIL, UNRESOLVED, AMBIGUOUS, LITTLE = 'pass', 'fail', 'unresolved', 'ambiguous', 'too little common data'


class Bad(Exception):
    """An invalid window or bad input: nothing is decided."""


BANK = re.compile(r'(?P<loop>\S+) 10 s (?P<teardown>teardown )?#(?P<seq>\d+): (?P<passes>\d+) passes, '
                  r'(?P<binned>\d+) binned; over (?P<slow>\d+) us '
                  r'(?P<o0>\d+), 100 us (?P<o1>\d+), 150 us (?P<o2>\d+); handoffs missed (?P<missed>\d+)(?: \([^)]*\))?; '
                  r'requests (?P<requests>\d+)(?: \([^)]*\))?; to pass (?P<pass_end>\d+); max total (?P<max_total>\d+) ns'
                  r'(?:, (?P<phase>\S+) (?P<max_phase>\d+) ns, (?P=phase) over 30 us (?P<max_subset>\d+) ns)?; (?P<rest>.*)')
# a bank's line as the logger signs it (rtc_poll.c bank_signed): the line, the run's id, the count of its bins in all
# three sets, and the CRC-32 of all that
SIGNED = re.compile(r'(?P<body>(?P<bank>.*); run (?P<run>\S*); bins (?P<bins>\d+)); crc32 (?P<crc>[0-9a-f]{8})')
RUN_ID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[0-9a-f]{16}'     # boot id / 64 random bits
# the run's end line as the logger signs it (rtc_poll.c end_signed), once the loops have stopped: the last graded bank
# and its last pass, the teardown's, each ring's records, the listener's report's late PDUs by input, the run's id, the
# CRC-32 of all that
END = re.compile(r'(?P<body>(?P<loop>\S+) 10 s end: #(?P<seq>\d+) to pass (?P<pass_end>\d+); teardown #(?P<t_seq>\d+) '
                 r'to pass (?P<t_pass_end>\d+); records slow '
                 r'(?P<slow>\d+), kept (?P<kept>\d+)(?:; late by input (?P<late>\d+(?:,\d+)*))?; run (?P<run>\S*)); '
                 r'crc32 (?P<crc>[0-9a-f]{8})')
SETTINGS = re.compile(r'(?P<loop>\S+) loop: passes over \d+ us go to ')
STATS_ON = re.compile(r'; stats on \(AVB_LOOP_STATS=1\), diagnostics (?P<diag>on|off)\b')
SETTINGS_RUN = re.compile(rf'; run (?P<run>{RUN_ID})')
# a record of the stats' rings as the logger signs it (rtc_poll.c rec_write): its line, the run's id, its ring and its
# number there, and the CRC-32 of all that
REC_SIGNED = re.compile(r'(?P<body>(?P<rec>.*); run (?P<run>\S*); (?P<ring>slow|kept) rec (?P<n>\d+)); crc32 '
                        r'(?P<crc>[0-9a-f]{8})')
REC_PASS = re.compile(r'(?P<loop>\S+) (?P<kind>slow|kept) pass (?P<pass>\d+) at gPTP -?\d+\.\d{9}: '
                      r'(?P<us>\d+\.\d) us = late ')
# the work outside a pass: a rebind's backlog, numbered in the run, with the inputs it bound again; an untimed pass
REC_OUT = re.compile(r'(?P<loop>\S+) (?P<kind>rebind|untimed)(?: #(?P<event>\d+) of inputs (?P<inputs>\d+(?:,\d+)*))? '
                     r'after pass (?P<pass>\d+) at gPTP -?\d+\.\d{9}; did ')
DID = re.compile(r'; did (\S+ \d+(?:, \S+ \d+)*)(?=;|$)')
# a record's late PDUs by input, then its writes (the deliveries a late PDU is counted at) by input
BY_INPUT = re.compile(r'; late by input (?P<v>\d+(?:,\d+)*); writes by input (?P<w>\d+(?:,\d+)*)$')
REC_HEADS = ('slow pass ', 'kept pass ', 'rebind ', 'untimed ')
KINDS = ('slow', 'kept', 'rebind', 'untimed')
RING_OF = {'slow': 'slow', 'kept': 'kept', 'rebind': 'kept', 'untimed': 'kept'}
INPUTS = 8                      # the inputs a listener's late PDUs are counted by (loop_prof.h PROF_IN)


def bins_of(text):
    """' 14.25:2 255.75+:1' -> {bin: count}, each bin once"""
    out = {}
    for tok in text.split():
        m = re.fullmatch(r'(\d+)\.(\d\d)(\+?):(\d+)', tok)
        if not m:
            raise Bad(f'a bin: {tok!r}')
        ns = int(m.group(1)) * 1000 + int(m.group(2)) * 10
        if ns % BIN_NS != 0 or ns // BIN_NS >= BINS or (m.group(3) == '+') != (ns // BIN_NS == BINS - 1):
            raise Bad(f'a bin: {tok!r}')
        if ns // BIN_NS in out:
            raise Bad(f'bin {m.group(1)}.{m.group(2)} twice')
        out[ns // BIN_NS] = int(m.group(4))
    return out


def table_of(text):
    """' 0 n 1 sum 60000 sq 3600000000 9+ n 1 sum ...' -> ({k: (n, sum, sq)}), each count once"""
    tok = text.split()
    if len(tok) % 7:
        raise Bad(f'the table by PDUs: {text!r}')
    out = {}
    for i in range(0, len(tok), 7):
        k, n_, n, s_, s, q_, q = tok[i:i + 7]
        if (n_, s_, q_) != ('n', 'sum', 'sq') or not re.fullmatch(r'\d\+?', k) or (k.endswith('+')) != (k == '9+'):
            raise Bad(f'the table by PDUs: {text!r}')
        if int(k.rstrip('+')) in out:
            raise Bad(f'the table by PDUs: count {k} twice')
        out[int(k.rstrip('+'))] = (int(n), int(s), int(q))
    return out


# a listener bank's sections after its maxima, each there once, the subset's even with no pass in it; then its records
# by kind, those dropped, and its late PDUs by input
SECTIONS = (('total', 'total us', 'the total histogram'), ('subset', 'ring over 30 us, us',
                                                          'the tail histogram (ring over 30 us)'),
            ('ring', 'ring us', 'the ring histogram'), ('table', 'ring by ', 'the table by PDUs'),
            ('records', 'records ', 'its records by kind'), ('dropped', 'dropped ', 'its records dropped'),
            ('late', 'late by input ', 'its late PDUs by input'))


def kinds_of(text, where):
    """'slow 1, kept 0, rebind 0, untimed 0' -> {kind: count}, each kind once, in that order"""
    m = re.fullmatch(r'slow (\d+), kept (\d+), rebind (\d+), untimed (\d+)', text)
    if not m:
        raise Bad(f'{where}: {text!r}')
    return dict(zip(KINDS, map(int, m.groups())))


def inputs_of(text, where):
    """'1,0,0,0,0,0,0,0' -> [1, 0, ...], INPUTS of them"""
    v = [int(x) for x in text.split(',')] if re.fullmatch(r'\d+(?:,\d+)*', text) else []
    if len(v) != INPUTS:
        raise Bad(f'{where}: {text!r}, not {INPUTS} inputs\' counts')
    return v


def parse_bank(m):
    b = {key: int(m.group(key)) for key in ('seq', 'passes', 'binned', 'slow', 'o0', 'o1', 'o2', 'missed', 'requests',
                                             'pass_end', 'max_total')}
    if m.group('phase') != 'ring':
        raise Bad(f'bank #{b["seq"]}: no ring phase (not the listener\'s line)')
    b['max_phase'], b['max_subset'], b['hz'] = int(m.group('max_phase')), int(m.group('max_subset')), None
    for part in m.group('rest').split('; '):
        key, prefix, name = next((s_ for s_ in SECTIONS if part.startswith(s_[1])), (None, None, None))
        if key is None:
            raise Bad(f'a part of bank #{b["seq"]}: {part!r}')
        if key in b:
            raise Bad(f'bank #{b["seq"]}: {name} twice')
        if key == 'table':
            t = re.fullmatch(r'ring by \S+, ticks at (\d+) Hz:(.*)', part)
            if not t:
                raise Bad(f'the table by PDUs: {part!r}')
            b['hz'], b['table'] = int(t.group(1)), table_of(t.group(2))
        elif key in ('records', 'dropped'):
            b[key] = kinds_of(part[len(prefix):], f'bank #{b["seq"]}: {name}')
        elif key == 'late':
            t = re.fullmatch(r'late by input counted (\S+), recorded (\S+), dropped (\S+)', part)
            if not t:
                raise Bad(f'bank #{b["seq"]}: {name}: {part!r}')
            b[key] = [inputs_of(t.group(i), f'bank #{b["seq"]}: {name}') for i in (1, 2, 3)]
        else:
            b[key] = bins_of(part[len(prefix):])
    for key, _, name in SECTIONS:
        if key not in b:
            raise Bad(f'bank #{b["seq"]}: {name} missing')
    return b


def bin_us(i):
    return f'{i * BIN_NS / 1000:.2f}'


def window(path, loop):
    """A window's file: its pooled counts. Bad when it is not valid (R1, R3)."""
    try:
        lines = open(path, encoding='utf-8').read().splitlines()
    except OSError as e:
        raise Bad(f'{path}: {e.strerror}')
    settings, banks, ends, recs, run = [], [], [], [], None
    for at, line in enumerate(lines):
        s = SETTINGS.match(line)
        if s and s.group('loop') == loop:
            settings.append(STATS_ON.search(line))
            r = SETTINGS_RUN.search(line)
            run = r.group('run') if r and r.end() == len(line) else None
            continue
        if line.startswith(tuple(f'{loop} {h}' for h in REC_HEADS)):
            recs.append((at, line))
            continue
        if not line.startswith(f'{loop} 10 s '):
            continue
        if line.startswith(f'{loop} 10 s end'):
            ends.append((len(banks), at, line))
            continue
        sig = SIGNED.fullmatch(line)
        m = BANK.fullmatch(sig.group('bank')) if sig else None
        if not m:
            raise Bad(f'{path}: a line of the {loop}\'s banks that does not parse (cut short?): {line[:80]!r}')
        crc = zlib.crc32(sig.group('body').encode())
        if crc != int(sig.group('crc'), 16):
            raise Bad(f'{path}: bank #{m.group("seq")}: its crc32 {sig.group("crc")} is not its contents\' '
                      f'({crc:08x}): edited, or not as the logger wrote it')
        banks.append(dict(parse_bank(m), run=sig.group('run'), bins=int(sig.group('bins')),
                          teardown=m.group('teardown') is not None))
    if len(settings) != 1:
        raise Bad(f'{path}: {len(settings)} settings lines of the {loop} (one run a window)')
    if settings[0] is None:
        raise Bad(f'{path}: the {loop}\'s stats not on')
    if settings[0].group('diag') != 'off':
        raise Bad(f'{path}: the diagnostics on (every window runs without them, R1)')
    if run is None:
        raise Bad(f'{path}: the {loop}\'s settings line ends without its run id (an older logger\'s, or none was read)')
    if not banks:
        raise Bad(f'{path}: no bank of the {loop}')
    if len(ends) != 1:
        raise Bad(f'{path}: {len(ends)} end lines of the {loop}: the run not whole (its last bank lost, or the copy cut '
                  f'short or taken before the stop)')
    after, end_at, end_line = ends[0]
    end = end_of(path, loop, run, end_line)
    # the teardown's bank last, once: the passes after the stop's bank, while socket mode was put back, graded in none
    teardowns = [i for i, b in enumerate(banks) if b['teardown']]
    if teardowns != [len(banks) - 1] or len(banks) < 2:
        raise Bad(f'{path}: {len(teardowns)} teardown banks, {len(banks) - len(teardowns)} graded'
                  f'{", a bank after the teardown" if teardowns and teardowns[0] != len(banks) - 1 else ""}: the run '
                  f'not ended as the logger ends it (one graded bank or more, then the teardown\'s)')
    graded, td = banks[:-1], banks[-1]
    if (after != len(banks) or (end['seq'], end['pass_end']) != (graded[-1]['seq'], graded[-1]['pass_end']) or
            (end['t_seq'], end['t_pass_end']) != (td['seq'], td['pass_end'])):
        raise Bad(f'{path}: the end line names #{end["seq"]} to pass {end["pass_end"]}, teardown #{end["t_seq"]} to '
                  f'pass {end["t_pass_end"]}; the last graded bank is #{graded[-1]["seq"]} to pass '
                  f'{graded[-1]["pass_end"]}, the teardown #{td["seq"]} to pass {td["pass_end"]}'
                  f'{" and a bank follows it" if after != len(banks) else ""}')
    w = {'path': path, 'run': run, 'banks': len(graded), 'passes': 0, 'over': [0, 0, 0], 'ring': [0] * BINS,
         'subset': [0] * BINS, 'total': [0] * BINS, 'n': [0] * PDUS, 'ticks': [0] * PDUS, 'sq': [0] * PDUS,
         'max_ring_ns': 0, 'max_total_ns': 0, 'hz': banks[0]['hz'], 'slow_us': banks[0]['slow']}
    pass_was = 0
    for i, b in enumerate(banks):
        where = f'{path}: bank #{b["seq"]}'
        if b['seq'] != i + 1:
            raise Bad(f'{path}: bank #{i + 1} missing (#{b["seq"]} next): a window lost')
        if b['pass_end'] - pass_was != b['passes']:
            raise Bad(f'{where}: {b["passes"]} passes, to pass {b["pass_end"]} after pass {pass_was}: passes lost')
        pass_was = b['pass_end']
        if b['missed'] != 0:
            raise Bad(f'{where}: {b["missed"]} handoffs missed: the window is invalid')
        if b['requests'] != 1:
            raise Bad(f'{where}: it spans {b["requests"]} requests: the window is invalid')
        n_ring, n_total, n_table = sum(b['ring'].values()), sum(b['total'].values()), sum(v[0] for v in b['table'].values())
        if not b['passes'] == b['binned'] == n_total == n_ring == n_table:
            raise Bad(f'{where}: {b["passes"]} passes, {b["binned"]} binned, {n_total} by total, {n_ring} by ring, '
                      f'{n_table} by PDUs: not whole')
        if b['slow'] == 30 and sum(b['subset'].values()) != b['o0']:
            raise Bad(f'{where}: {sum(b["subset"].values())} by the ring over 30 us, {b["o0"]} over 30 us')
        # the subset against the total's bins: every pass above the 30.00 bin is in it, of that bin's passes only those
        # over 30.00 us; each of its bins a part of the ring's; each set's longest in its top bin
        n_sub = sum(b['subset'].values())
        above = sum(c for i_, c in b['total'].items() if i_ > SUBSET_BIN)
        if not above <= n_sub <= above + b['total'].get(SUBSET_BIN, 0):
            raise Bad(f'{where}: {n_sub} by the ring over 30 us, {above} to {above + b["total"].get(SUBSET_BIN, 0)} by '
                      f'their total')
        for i_, c in sorted(b['subset'].items()):
            if c > b['ring'].get(i_, 0):
                raise Bad(f'{where}: over 30 us at {bin_us(i_)} us: {c}, by the ring {b["ring"].get(i_, 0)}')
        for name, h, mx in (('the total', b['total'], b['max_total']), ('the ring', b['ring'], b['max_phase']),
                            ('the ring over 30 us', b['subset'], b['max_subset'])):
            top = max(h, default=None)
            if (mx != 0) if top is None else min(mx // BIN_NS, BINS - 1) != top:
                raise Bad(f'{where}: {name}\'s max {mx} ns, its top bin '
                          f'{"none" if top is None else bin_us(top) + " us"}')
        # its provenance: this run's bank, with all its bins
        if b['run'] != run:
            raise Bad(f'{where}: of run {b["run"] or "none"}, not the window\'s {run}')
        n_bins = sum(b['total'].values()) + sum(b['ring'].values()) + sum(b['subset'].values())
        if b['bins'] != n_bins:
            raise Bad(f'{where}: {b["bins"]} bins said, {n_bins} in its three sets')
        if b['hz'] != w['hz'] or b['slow'] != w['slow_us']:
            raise Bad(f'{where}: the counter\'s rate or the threshold changed within the window')
        if b['teardown']:
            continue            # checked as every bank, its records too (records()), and pooled in no leg
        w['passes'] += b['passes']
        for k, key in enumerate(('o0', 'o1', 'o2')):
            w['over'][k] += b[key]
        for name in ('ring', 'subset', 'total'):
            for i_, c in b[name].items():
                w[name][i_] += c
        for k, (n, s, q) in b['table'].items():
            w['n'][k] += n
            w['ticks'][k] += s
            w['sq'][k] += q
        w['max_ring_ns'] = max(w['max_ring_ns'], b['max_phase'])
        w['max_total_ns'] = max(w['max_total_ns'], b['max_total'])
    records(path, loop, run, banks, recs, end_at, end, w)
    return w


def end_of(path, loop, run, line):
    """The run's end line: {seq, pass_end, rings: {slow, kept}, late}; Bad unless whole, signed as the logger signs it,
    of the window's run, with the report's late PDUs by input."""
    e = END.fullmatch(line)
    if not e:
        raise Bad(f'{path}: the {loop}\'s end line not signed (cut short, or an older logger\'s): {line[:80]!r}')
    crc = zlib.crc32(e.group('body').encode())
    if crc != int(e.group('crc'), 16):
        raise Bad(f'{path}: the end line\'s crc32 {e.group("crc")} is not its contents\' ({crc:08x}): edited, or '
                  f'not as the logger wrote it')
    if e.group('run') != run:
        raise Bad(f'{path}: the end line of run {e.group("run") or "none"}, not the window\'s {run}')
    if e.group('late') is None:
        raise Bad(f'{path}: the end line without the report\'s late PDUs by input (not the listener\'s, or no report)')
    return {'seq': int(e.group('seq')), 'pass_end': int(e.group('pass_end')), 't_seq': int(e.group('t_seq')),
            't_pass_end': int(e.group('t_pass_end')),
            'rings': {'slow': int(e.group('slow')), 'kept': int(e.group('kept'))},
            'late': inputs_of(e.group('late'), f'{path}: the end line\'s late PDUs by input')}


def record(path, loop, run, at, line):
    """A record's line: {kind, pass, ring, n, late, by, writes, wby, event, inputs}; Bad unless whole and signed as the
    logger signs it."""
    where = f'{path}: line {at + 1}'
    sig = REC_SIGNED.fullmatch(line)
    if not sig:
        raise Bad(f'{where}: a record of the {loop}\'s not signed (cut short, or an older logger\'s): {line[:80]!r}')
    crc = zlib.crc32(sig.group('body').encode())
    if crc != int(sig.group('crc'), 16):
        raise Bad(f'{where}: a record\'s crc32 {sig.group("crc")} is not its contents\' ({crc:08x}): edited, or not '
                  f'as the logger wrote it')
    if sig.group('run') != run:
        raise Bad(f'{where}: a record of run {sig.group("run") or "none"}, not the window\'s {run}')
    body = sig.group('rec')
    m = REC_PASS.match(body) or REC_OUT.match(body)
    did, by = DID.search(body), BY_INPUT.search(body)
    if not m or m.group('loop') != loop or not did:
        raise Bad(f'{where}: a record that does not parse: {body[:80]!r}')
    if not by:
        raise Bad(f'{where}: a record without its late PDUs and writes by input (an older logger\'s): {body[-80:]!r}')
    kind = m.group('kind')
    if RING_OF[kind] != sig.group('ring'):
        raise Bad(f'{where}: a {kind} record numbered in the {sig.group("ring")} ring')
    if (kind == 'rebind') != (m.groupdict().get('event') is not None):
        raise Bad(f'{where}: a{"" if kind == "rebind" else "n"} {kind} record '
                  f'{"without" if kind == "rebind" else "with"} a rebind\'s number and inputs')
    names = dict(t.rsplit(' ', 1) for t in did.group(1).split(', '))
    if 'late' not in names or 'writes' not in names:
        raise Bad(f'{where}: a record without its late PDUs or its writes')
    inputs = [int(x) for x in m.group('inputs').split(',')] if kind == 'rebind' else []
    if any(i >= INPUTS for i in inputs) or len(set(inputs)) != len(inputs):
        raise Bad(f'{where}: a rebind of inputs {inputs}: not inputs 0 to {INPUTS - 1}, each once')
    return {'kind': kind, 'pass': int(m.group('pass')), 'ring': sig.group('ring'), 'n': int(sig.group('n')),
            'late': int(names['late']), 'by': inputs_of(by.group('v'), where), 'writes': int(names['writes']),
            'wby': inputs_of(by.group('w'), where), 'event': int(m.group('event')) if kind == 'rebind' else None,
            'inputs': inputs,
            'pdus': int(names['pdus']) + int(names['sock']) if 'pdus' in names and 'sock' in names else None,
            'us': float(m.group('us')) if kind in ('slow', 'kept') else None, 'where': where, 'at': at}


def records(path, loop, run, banks, lines, end_at, end, w):
    """The records against their banks and the report (the listener's late PDUs, #179): each ring's numbered from 0, one
    more each, in the file's order, as many as the end line says; a timed pass in one record only, each ring's after the
    one before; the rebinds numbered from 1, one more each; each input's late PDUs at most its writes, a record's writes
    those by input, a rebind's none for the inputs it bound again; each before the end line, in the bank its pass is in
    (a pass in (from, to], the work outside a pass after its pass N, N in [from, to), the last bank's, the teardown's,
    to included: no bank follows it); per bank its records by kind those it counts, their late PDUs by input those it
    says it recorded; each input's late PDUs counted those recorded and dropped, exactly; and each input's late PDUs in
    the report, at the end, those of every record, exactly. Bad when any is not, or when any record was dropped (its
    passes not known): so the report's are not compared with records dropped, there are none."""
    nxt = {'slow': 0, 'kept': 0}
    timed_was, timed_seen = {'slow': -1, 'kept': -1}, set()
    rebind_next = 1
    bounds = []
    pass_was = 0
    for b in banks:
        bounds.append((pass_was, b['pass_end']))
        pass_was = b['pass_end']
    got = [{'records': dict.fromkeys(KINDS, 0), 'by': [0] * INPUTS} for _ in banks]
    in_recs = [0] * INPUTS
    for at, line in lines:
        rec = record(path, loop, run, at, line)
        if rec['n'] != nxt[rec['ring']]:
            raise Bad(f'{rec["where"]}: {rec["ring"]} record {rec["n"]}, {nxt[rec["ring"]]} next: '
                      f'{"one lost" if rec["n"] > nxt[rec["ring"]] else "one twice or out of its order"}')
        nxt[rec['ring']] += 1
        total = sum(rec['by'])
        if rec['kind'] in ('kept', 'untimed') and total == 0:
            raise Bad(f'{rec["where"]}: a {rec["kind"]} record with no late PDU')
        # a rebind: one event, numbered 1, 2, ... in the run, each in one record (a slow pass and a rebind may have
        # none)
        if rec['kind'] == 'rebind':
            if rec['event'] != rebind_next:
                raise Bad(f'{rec["where"]}: rebind #{rec["event"]}, #{rebind_next} next: '
                          f'{"one lost" if rec["event"] > rebind_next else "one twice or out of its order"}')
            rebind_next += 1
        # a delivery credited to one input, the one written to: a late PDU is counted at a write to its input, once;
        # a rebind's backlog writes none to the inputs it bound again
        if sum(rec['wby']) != rec['writes']:
            raise Bad(f'{rec["where"]}: writes {rec["writes"]}, {rec["wby"]} by input: a pass\'s writes are its '
                      f'inputs\'')
        if any(c > w_ for c, w_ in zip(rec['by'], rec['wby'])):
            raise Bad(f'{rec["where"]}: late PDUs by input {rec["by"]}, writes by input {rec["wby"]}: an input\'s late '
                      f'PDU is counted at a write to it, once')
        if any(rec['by'][i] or rec['wby'][i] for i in rec['inputs']):
            raise Bad(f'{rec["where"]}: a rebind of inputs {rec["inputs"]} with late PDUs {rec["by"]} and writes '
                      f'{rec["wby"]} by input: its backlog goes to the others only')
        if (rec['late'] == 0) != (total == 0) or rec['late'] > total or rec['late'] < max(rec['by']):
            raise Bad(f'{rec["where"]}: late {rec["late"]}, {rec["by"]} by input: a pass\'s late PDUs are each '
                      f'input\'s at least, their sum at most')
        if rec['pdus'] is not None and rec['late'] > rec['pdus']:
            raise Bad(f'{rec["where"]}: late {rec["late"]}, more than its {rec["pdus"]} PDUs')
        if rec['kind'] == 'kept' and rec['us'] > w['slow_us'] or rec['kind'] == 'slow' and rec['us'] < w['slow_us']:
            raise Bad(f'{rec["where"]}: a {rec["kind"]} pass of {rec["us"]} us, over {w["slow_us"]} us slow')
        timed = rec['kind'] in ('slow', 'kept')
        if timed and rec['pass'] in timed_seen:
            raise Bad(f'{rec["where"]}: a second record of pass {rec["pass"]}: a timed pass has one')
        if timed and rec['pass'] <= timed_was[rec['ring']]:
            raise Bad(f'{rec["where"]}: pass {rec["pass"]} after pass {timed_was[rec["ring"]]} in the {rec["ring"]} '
                      f'ring: out of its order')
        if timed:
            timed_seen.add(rec['pass'])
            timed_was[rec['ring']] = rec['pass']
        last = len(bounds) - 1
        i = next((i for i, (lo, hi) in enumerate(bounds)
                  if (lo < rec['pass'] <= hi if timed else lo <= rec['pass'] < hi or i == last and rec['pass'] == hi)),
                 None)
        if rec['at'] > end_at:
            raise Bad(f'{rec["where"]}: a record after the end line: the run read as whole without it')
        if i is None:
            raise Bad(f'{rec["where"]}: a {rec["kind"]} record of pass {rec["pass"]}, in no bank: the last ends at '
                      f'pass {bounds[-1][1]}')
        got[i]['records'][rec['kind']] += 1
        got[i]['by'] = [a + c for a, c in zip(got[i]['by'], rec['by'])]
        in_recs = [a + c for a, c in zip(in_recs, rec['by'])]
    late = [0] * INPUTS
    for b, g in zip(banks, got):
        where = f'{path}: bank #{b["seq"]}'
        counted, recorded, dropped = b['late']
        if g['records'] != b['records']:
            fewer = sum(g['records'].values()) <= sum(b['records'].values())
            raise Bad(f'{where}: records {b["records"]} said, {g["records"]} in the file: '
                      f'{"lost, cut away or relabelled" if fewer else "twice"}')
        if g['by'] != recorded:
            raise Bad(f'{where}: late PDUs by input {recorded} said recorded, {g["by"]} in its records')
        if any(c != r_ + d for c, r_, d in zip(counted, recorded, dropped)):
            raise Bad(f'{where}: late PDUs by input counted {counted}, recorded {recorded} and dropped {dropped}: not '
                      f'conserved (one counted where no record closes it)')
        if any(b['dropped'].values()) or any(dropped):
            raise Bad(f'{where}: records dropped {b["dropped"]}, late PDUs by input {dropped}: their passes are not '
                      f'known')
        late = [a + c for a, c in zip(late, counted)]
    if nxt != end['rings']:
        raise Bad(f'{path}: records slow {nxt["slow"]}, kept {nxt["kept"]} in the file, the end line says slow '
                  f'{end["rings"]["slow"]}, kept {end["rings"]["kept"]}: '
                  f'{"lost or cut away" if sum(nxt.values()) < sum(end["rings"].values()) else "added"}')
    if end['late'] != in_recs:
        raise Bad(f'{path}: late PDUs by input {end["late"]} in the report at the end, {in_recs} in the records: not '
                  f'those it counted')
    w['late'] = late


def whole(x):
    return isinstance(x, int) and not isinstance(x, bool)


def strict_json(path):
    """path's JSON; refused with a member twice in an object, or NaN or Infinity"""
    def members(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise Bad(f'{path}: "{k}" twice in an object')
            out[k] = v
        return out

    def constant(c):
        raise Bad(f'{path}: {c} is not a number')
    try:
        return json.load(open(path, encoding='utf-8'), object_pairs_hook=members, parse_constant=constant)
    except (OSError, ValueError) as e:
        raise Bad(f'{path}: {e}')


def load(manifest):
    m = strict_json(manifest)
    if not isinstance(m, dict) or not set(m) <= {'loop', 'windows'} or not isinstance(m.get('windows'), list):
        raise Bad(f'{manifest}: not {{"loop": LOOP, "windows": [...]}}')
    loop = m.get('loop', 'listener')
    here = os.path.dirname(os.path.abspath(manifest))
    by, seen = {}, {}
    for e in m['windows']:
        if not isinstance(e, dict) or set(e) != {'variant', 'pair', 'log'}:
            raise Bad(f'{manifest}: a window not {{"variant", "pair", "log"}}: {e}')
        if not whole(e['pair']) or e['pair'] < 1 or not isinstance(e['variant'], str) or not isinstance(e['log'], str):
            raise Bad(f'{manifest}: pair {e["pair"]!r} of {e["variant"]!r}: a pair is a whole number from 1, a variant '
                      f'and a log text')
        key = (e['variant'], e['pair'])
        if key in by:
            raise Bad(f'{manifest}: two windows of {e["variant"]} in pair {e["pair"]}')
        path = os.path.join(here, e['log'])
        by[key] = window(path, loop)
        by[key]['sha256'] = hashlib.sha256(open(path, 'rb').read()).hexdigest()
        for what, how in ((os.path.realpath(path), 'path'), (by[key]['sha256'], 'bytes'),
                          ('run ' + by[key]['run'], 'run id')):
            if what in seen:
                raise Bad(f'{manifest}: {e["log"]} is the window of {seen[what]} again (by its {how}): one run a '
                          f'window')
            seen[what] = f'{e["variant"]} in pair {e["pair"]}'
    variants = sorted({v for v, _ in by})
    if len(variants) != 2 or 'BASE' not in variants:
        raise Bad(f'{manifest}: variants {variants}: BASE and one other')
    cand = [v for v in variants if v != 'BASE'][0]
    pairs = sorted({p for _, p in by})
    for p in pairs:
        if ('BASE', p) not in by or (cand, p) not in by:
            raise Bad(f'{manifest}: pair {p} without both variants')
    if len(pairs) < 2:
        raise Bad(f'{manifest}: {len(pairs)} pair: an interval needs 2 or more')
    hz = {w['hz'] for w in by.values()}
    if len(hz) != 1:
        raise Bad(f'{manifest}: the counter\'s rate differs between windows: {sorted(hz)}')
    return cand, pairs, by


# ---- the per-PDU step ------------------------------------------------------------------------------------------------

def common_k(ws):
    """the PDU counts 1 to 8 with at least K_MIN_PASSES passes in every window"""
    return [k for k in range(1, PDUS - 1) if all(w['n'][k] >= K_MIN_PASSES for w in ws)]


def ols_slope(xs, ys):
    """the least-squares slope with an intercept, each point weighted the same; and the intercept"""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return slope, my - slope * mx


def mean_us(n, ticks, hz):
    return ticks / n * 1e6 / hz


def sd_us(n, ticks, sq, hz):
    if n < 2:
        return 0.0
    var = (sq - ticks * ticks / n) / (n - 1)
    return math.sqrt(max(var, 0.0)) * 1e6 / hz


def window_slope(w, K):
    return ols_slope(K, [mean_us(w['n'][k], w['ticks'][k], w['hz']) for k in K])


def betainc(a, b, x):
    """the regularized incomplete beta function I_x(a, b), by its continued fraction (modified Lentz)"""
    if x <= 0.0 or x >= 1.0:
        return 0.0 if x <= 0.0 else 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - betainc(b, a, 1.0 - x)
    front = math.exp(a * math.log(x) + b * math.log1p(-x) - math.lgamma(a) - math.lgamma(b) + math.lgamma(a + b)) / a
    tiny = 1e-300
    f, c, d = 1.0, 1.0, 0.0
    for i in range(1000):
        m = i // 2
        if i == 0:
            num = 1.0
        elif i % 2 == 0:
            num = m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m))
        else:
            num = -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1.0 + num * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + num / c
        c = c if abs(c) > tiny else tiny
        f *= c * d
        if abs(1.0 - c * d) < 1e-15:
            return front * (f - 1.0)
    raise ArithmeticError(f'I_{x}({a}, {b}) did not converge')


def t95(df):
    """the two-sided 95 % quantile of Student's t with df degrees of freedom: P(|T| > t) = 0.05, by bisection"""
    lo, hi = 0.0, 1000.0
    for _ in range(200):
        mid = (lo + hi) / 2
        # P(|T| > mid) = I_{df / (df + mid^2)}(df / 2, 1 / 2), falling as mid rises
        lo, hi = (mid, hi) if betainc(df / 2, 0.5, df / (df + mid * mid)) > 0.05 else (lo, mid)
    return (lo + hi) / 2


def t_interval(d):
    """the mean of d and its two-sided 95 % t interval, on len(d) - 1 degrees of freedom"""
    n = len(d)
    mean = sum(d) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in d) / (n - 1))
    t = t95(n - 1)
    return mean, mean - t * sd / math.sqrt(n), mean + t * sd / math.sqrt(n)


def step_leg(cand, pairs, by):
    K = common_k(list(by.values()))
    leg = {'leg': 'per-PDU step', 'gated': True, 'K': K}
    if len(K) < 3:
        leg['verdict'] = LITTLE
        return leg
    d = []
    for p in pairs:
        sb, _ = window_slope(by[('BASE', p)], K)
        sc, _ = window_slope(by[(cand, p)], K)
        d.append(sc - sb)
    mean, lo, hi = t_interval(d)
    leg.update(pair_differences_us=d, mean_us=mean, interval_us=[lo, hi])
    leg['verdict'] = UNRESOLVED if lo <= STEP_GATE_US <= hi else PASS if mean <= STEP_GATE_US else FAIL
    leg['means_us'] = {v: {k: [mean_us(sum(by[(v, p)]['n'][k] for p in pairs), sum(by[(v, p)]['ticks'][k] for p in pairs),
                                       by[(v, pairs[0])]['hz']),
                               sd_us(sum(by[(v, p)]['n'][k] for p in pairs), sum(by[(v, p)]['ticks'][k] for p in pairs),
                                     sum(by[(v, p)]['sq'][k] for p in pairs), by[(v, pairs[0])]['hz'])]
                           for k in K} for v in ('BASE', cand)}
    return leg


# ---- the rate over 100 us (R2) ---------------------------------------------------------------------------------------

def log_binom(n, k, p):
    if p <= 0.0:
        return 0.0 if k == 0 else -math.inf
    if p >= 1.0:
        return 0.0 if k == n else -math.inf
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * math.log(p) + (n - k) * math.log1p(-p)


def binom_cdf(n, k, p):
    return sum(math.exp(log_binom(n, i, p)) for i in range(0, k + 1))


def clopper_pearson(k, n):
    """the exact 95 % interval of a binomial proportion, by bisection"""
    def solve(f, want):
        # f falls as p rises
        lo, hi = 0.0, 1.0
        for _ in range(100):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) > want else (lo, mid)
        return (lo + hi) / 2
    # P(X >= k) = 2.5 % at the lower end, P(X <= k) = 2.5 % at the upper
    low = 0.0 if k == 0 else solve(lambda p: binom_cdf(n, k - 1, p), 0.975)
    high = 1.0 if k == n else solve(lambda p: binom_cdf(n, k, p), 0.025)
    return low, high


def rate_leg(cand, pairs, by):
    cb = sum(by[('BASE', p)]['over'][1] for p in pairs)
    nb = sum(by[('BASE', p)]['passes'] for p in pairs)
    cc = sum(by[(cand, p)]['over'][1] for p in pairs)
    nc = sum(by[(cand, p)]['passes'] for p in pairs)
    leg = {'leg': 'rate over 100 us', 'gated': True, 'BASE': [cb, nb], cand: [cc, nc],
           'pairs': [[by[('BASE', p)]['over'][1], by[(cand, p)]['over'][1]] for p in pairs]}
    if nb <= 0 or nc <= 0:
        raise Bad(f'the rate over 100 us: an exposure of {nb} and {nc} passes (both must be positive)')
    leg['verdict'] = PASS if cc * nb <= cb * nc else FAIL
    # reported beside it: the passes at 97.5 us or more in total, late plus work, from the total's bins
    leg['report_at_97_5_us_or_more'] = {v: sum(sum(by[(v, p)]['total'][AT_97_5:]) for p in pairs)
                                        for v in ('BASE', cand)}
    # reported only: the conditional exact test, given cb + cc events, and the rate ratio's interval
    m, p0 = cb + cc, nc / (nb + nc)
    if m > 0:
        obs = log_binom(m, cc, p0)
        leg['report_only_p'] = min(1.0, sum(math.exp(log_binom(m, i, p0)) for i in range(m + 1)
                                            if log_binom(m, i, p0) <= obs + 1e-9))
        lo, hi = clopper_pearson(cc, m)
        conv = lambda pi: math.inf if pi >= 1.0 else pi / (1.0 - pi) * nb / nc
        leg['report_only_ratio'] = math.inf if cb == 0 else (cc / nc) / (cb / nb)
        leg['report_only_ratio_interval'] = [conv(lo), conv(hi)]
    return leg


# ---- the tail, the max, the all-pass p99 -----------------------------------------------------------------------------

def quantile_bin(h, q_num, q_den):
    """the bin that holds the quantile q_num / q_den (rank ceil(n q)): its bounds in us"""
    n = sum(h)
    if n == 0:
        return None
    rank = max(1, -(-n * q_num // q_den))
    c = 0
    for i, v in enumerate(h):
        c += v
        if c >= rank:
            return (i * BIN_NS / 1000, math.inf if i == BINS - 1 else (i + 1) * BIN_NS / 1000)
    return None


def pooled(by, v, pairs, name):
    h = [0] * BINS
    for p in pairs:
        for i, c in enumerate(by[(v, p)][name]):
            h[i] += c
    return h


def within(cb, bb, gate):
    """the candidate's quantile at most BASE's + gate, from the bins that hold each; no pass on a side: not decided"""
    if cb is None and bb is None:
        return UNRESOLVED
    if cb is None or bb is None:
        return AMBIGUOUS
    if cb[1] - bb[0] <= gate:
        return PASS
    if cb[0] - bb[1] >= gate:
        return FAIL
    return AMBIGUOUS


def tail_leg(cand, pairs, by):
    bb = quantile_bin(pooled(by, 'BASE', pairs, 'subset'), 99, 100)
    cb = quantile_bin(pooled(by, cand, pairs, 'subset'), 99, 100)
    leg = {'leg': 'tail: ring p99 of the passes over 30 us', 'gated': True, 'BASE_bin_us': bb, 'candidate_bin_us': cb}
    v = within(cb, bb, TAIL_GATE_US)
    # each pair's difference by its bins' bounds, as the pooled one: within the gate, over it, or either
    d, sides = [], []
    for p in pairs:
        x = quantile_bin(by[(cand, p)]['subset'], 99, 100)
        y = quantile_bin(by[('BASE', p)]['subset'], 99, 100)
        d.append(None if x is None or y is None else [x[0] - y[1], x[1] - y[0]])
        sides.append(within(x, y, TAIL_GATE_US) if x is not None and y is not None else None)
    leg['pair_differences_us'] = d
    # unresolved when the pairs do not all lie on the pooled verdict's side: they straddle 2.5 us, a pair's bins do not
    # tell its side, or a pair has no quantile
    if v in (PASS, FAIL) and any(sd != v for sd in sides):
        v = UNRESOLVED
    leg['verdict'] = v
    return leg


def max_leg(cand, pairs, by):
    ring = max(by[(cand, p)]['max_ring_ns'] for p in pairs) / 1000
    work = max(by[(cand, p)]['max_total_ns'] for p in pairs) / 1000
    # the total's longest is late plus work: the work alone is not measured apart
    return {'leg': 'ring max', 'gated': True, 'candidate_max_ring_us': ring, 'candidate_max_total_late_and_work_us': work,
            'verdict': PASS if ring < MAX_GATE_US else FAIL}


def all_pass_leg(cand, pairs, by):
    hb, hc = pooled(by, 'BASE', pairs, 'ring'), pooled(by, cand, pairs, 'ring')
    bb, cb = quantile_bin(hb, 99, 100), quantile_bin(hc, 99, 100)
    return {'leg': 'all-pass ring p99 (no regression)', 'gated': False, 'BASE_bin_us': bb, 'candidate_bin_us': cb,
            'verdict': within(cb, bb, TAIL_GATE_US),
            'ring_exceeded_by_33_a_million_us': {'BASE': quantile_bin(hb, 1000000 - 33, 1000000),
                                                 cand: quantile_bin(hc, 1000000 - 33, 1000000)}}


def gate(manifest):
    cand, pairs, by = load(manifest)
    if len(pairs) != GATE_PAIRS:
        raise Bad(f'{manifest}: {len(pairs)} pairs: the gate is pooled over exactly {GATE_PAIRS}')
    legs = [step_leg(cand, pairs, by), rate_leg(cand, pairs, by), tail_leg(cand, pairs, by), max_leg(cand, pairs, by),
            all_pass_leg(cand, pairs, by)]
    gated = [l['verdict'] for l in legs if l['gated']]
    verdict = FAIL if FAIL in gated else PASS if all(v == PASS for v in gated) else UNRESOLVED
    return {'candidate': cand, 'pairs': pairs, 'legs': legs, 'verdict': verdict,
            'not_here': 'the zero counters: underruns, placements, jumps, USB misses, late talker frames'}


# ---- M0's K (R4) -----------------------------------------------------------------------------------------------------

def freeze(manifest):
    cand, pairs, by = load(manifest)
    if cand != 'FIX':
        raise Bad(f'{manifest}: the anchors are BASE and FIX, not {cand}')
    K = common_k(list(by.values()))
    if len(K) < 3:
        return None, K
    slopes = {v: [window_slope(by[(v, p)], K)[0] for p in pairs] for v in ('BASE', 'FIX')}
    return {'K': K, 'weights': 'equal', 'intercept': 'fitted', 'min_passes': K_MIN_PASSES,
            'slope_us': {v: sum(s) / len(s) for v, s in slopes.items()},
            'difference_us': sum(f - b for f, b in zip(slopes['FIX'], slopes['BASE'])) / len(pairs),
            'anchors': [{'variant': v, 'pair': p, 'log': by[(v, p)]['path'], 'sha256': by[(v, p)]['sha256']}
                        for v, p in sorted(by)]}, K


def number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def sizes_of(results, where, block):
    """a block's replays, {"k": {"n": N, "sum_ns": S, "sq_ns2": Q}, ...} -> {k: (n, sum, sq)}: each size once, written
    plainly, each with its three whole numbers and nothing else"""
    if not isinstance(block, dict):
        raise Bad(f'{results}: {where}: not an object of sizes')
    out = {}
    for key, s_ in block.items():
        if not re.fullmatch(r'0|[1-9][0-9]*', key):
            raise Bad(f'{results}: {where}: the size "{key}" (a size is a whole number written plainly: "7", not "07")')
        if not isinstance(s_, dict) or set(s_) != {'n', 'sum_ns', 'sq_ns2'}:
            raise Bad(f'{results}: {where}, size {key}: n, sum_ns and sq_ns2, nothing else: {s_}')
        n, t, q = s_['n'], s_['sum_ns'], s_['sq_ns2']
        if not (whole(n) and whole(t) and whole(q)) or n < 1 or t < 0:
            raise Bad(f'{results}: {where}, size {key}: n, sum_ns and sq_ns2 whole numbers, n 1 or more: {s_}')
        if q * n < t * t:
            raise Bad(f'{results}: {where}, size {key}: sq_ns2 {q} below sum_ns squared over n')
        out[int(key)] = (n, t, q)
    return out


def block_of(results, where, block):
    """a variant's block in a pair, {"run": RUN, "banks": [FIRST, LAST], "sizes": {...}}: the run it was measured in,
    as its logger names it, the banks it pools, and its sizes"""
    if not isinstance(block, dict) or set(block) != {'run', 'banks', 'sizes'}:
        raise Bad(f'{results}: {where}: not {{"run", "banks", "sizes"}}')
    run, banks = block['run'], block['banks']
    if not isinstance(run, str) or not re.fullmatch(RUN_ID, run):
        raise Bad(f'{results}: {where}: the run {run!r}: a run id as the logger writes it, <boot id>/<64 bits in hex>')
    if not isinstance(banks, list) or len(banks) != 2 or not all(whole(x) for x in banks) or \
            not 1 <= banks[0] <= banks[1]:
        raise Bad(f'{results}: {where}: the banks {banks!r}: [FIRST, LAST], 1 <= FIRST <= LAST')
    return run, banks, sizes_of(results, where, block['sizes'])


def replay(frozen, results):
    fz, rs = strict_json(frozen), strict_json(results)
    if not isinstance(fz, dict) or fz.get('weights') != 'equal' or fz.get('intercept') != 'fitted' or \
            not isinstance(fz.get('K'), list) or len(fz['K']) < 3 or not all(whole(k) for k in fz['K']) or \
            len(set(fz['K'])) != len(fz['K']) or not isinstance(fz.get('slope_us'), dict) or \
            not all(number(fz['slope_us'].get(v)) for v in ('BASE', 'FIX')) or not number(fz.get('difference_us')):
        raise Bad(f'{frozen}: not a frozen K with equal weights, a fitted intercept and the anchors\' slopes')
    K, D = fz['K'], fz['difference_us']
    if not isinstance(rs, dict) or set(rs) != {'combined', 'pairs'}:
        raise Bad(f'{results}: not {{"combined": ARM, "pairs": [...]}}')
    pairs, arm = rs['pairs'], rs['combined']
    if not isinstance(arm, str) or arm in SERIES:
        raise Bad(f'{results}: the combined arm {arm!r}: an arm, not {", ".join(SERIES)}')
    if not isinstance(pairs, list) or len(pairs) < REPLAY_PAIRS:
        raise Bad(f'{results}: {len(pairs) if isinstance(pairs, list) else "no"} pairs: M0 takes {REPLAY_PAIRS} or more')
    for i, p in enumerate(pairs):
        if not isinstance(p, dict):
            raise Bad(f'{results}: pair {i + 1}: not an object of variants')
    variants = sorted(pairs[0])
    if any(sorted(p) != variants for p in pairs) or not {*SERIES, arm} <= set(variants):
        raise Bad(f'{results}: every pair needs the same variants: BASE, FIX (disjoint from the arms), FIX_overlap '
                  f'(overlapping them as the arms do) and the combined arm {arm!r}')
    # each block its own run, in a pair and across them: by the run it names (so no two blocks' banks overlap), and by
    # its replays of K, whatever its stress sizes
    data, runs, fitted = [], {}, {}
    for i, p in enumerate(pairs):
        data.append({})
        for v in variants:
            where = f'{v} in pair {i + 1}'
            run, banks, data[i][v] = block_of(results, where, p[v])
            if run in runs:
                raise Bad(f'{results}: {where}, banks {banks[0]} to {banks[1]}, is of run {run} as {runs[run]} is: one '
                          f'run a block')
            runs[run] = f'{where}, banks {banks[0]} to {banks[1]},'
            if all(k in data[i][v] for k in K):
                h = hashlib.sha256(json.dumps([data[i][v][k] for k in K]).encode()).hexdigest()
                if h in fitted:
                    raise Bad(f'{results}: {where} is {fitted[h]} again on K (the same replays of each size of K, '
                              f'whatever its others): each block its own replay')
                fitted[h] = where
    arms = [v for v in variants if v not in SERIES]
    out = {'K': K, 'pairs': len(pairs), 'combined': arm, 'stress': {}}
    slopes = {v: [] for v in variants}
    for i, p in enumerate(data):
        for v in variants:
            missing = [k for k in K if k not in p[v]]
            if missing:
                out.update(verdict='inconclusive', why=f'K not replayable: {v} in pair {i + 1} has no replay of size '
                                                       f'{missing}')
                return out
            slopes[v].append(ols_slope(K, [p[v][k][1] / p[v][k][0] / 1000 for k in K])[0])
    # each size's mean and spread over the pairs, K's and the stress sizes apart
    for v in variants:
        pooled_ = {}
        for p in data:
            for k, (n, t, q) in p[v].items():
                a_ = pooled_.setdefault(k, [0, 0, 0])
                a_[0], a_[1], a_[2] = a_[0] + n, a_[1] + t, a_[2] + q
        out.setdefault('means_us', {})[v] = {k: [mean_us(n, t, 1e9), sd_us(n, t, q, 1e9)]
                                             for k, (n, t, q) in sorted(pooled_.items()) if k in K}
        out['stress'][v] = {k: mean_us(n, t, 1e9) for k, (n, t, q) in sorted(pooled_.items()) if k not in K}
    mean = lambda xs: sum(xs) / len(xs)
    diff = [f - b for f, b in zip(slopes['FIX'], slopes['BASE'])]
    out.update(slope_us={v: mean(slopes[v]) for v in variants}, difference_us=mean(diff),
               overlap_shift_us=mean([o - f for o, f in zip(slopes['FIX_overlap'], slopes['FIX'])]),
               anchors_slope_us=fz['slope_us'], anchors_difference_us=D)
    near = lambda x, anchor: abs(x - anchor) <= VALIDATE * abs(anchor)
    if not (near(mean(slopes['BASE']), fz['slope_us']['BASE']) and near(mean(slopes['FIX']), fz['slope_us']['FIX']) and
            near(mean(diff), D)):
        out.update(verdict='invalid', why='the control, BASE and the disjoint FIX, is not the board\'s: off the '
                                          'anchors by more than 15 %')
        return out
    if not near(mean(slopes['FIX_overlap']), fz['slope_us']['FIX']):
        out.update(verdict='invalid', why=f'FIX_overlap\'s step {mean(slopes["FIX_overlap"]):.3f} us a PDU, off the '
                                          f'anchors\' FIX by more than 15 %: the overlap changes FIX itself')
        return out
    if D <= 0:
        out.update(verdict='inconclusive', why=f'the anchors\' difference {D} us a PDU: no loss to recover')
        return out
    budget = (D - STEP_GATE_US) / D
    out['budget_fraction'] = budget
    out['arms'] = {}
    for v in arms:
        r_mean, r_lo, r_hi = t_interval([a_ - b_ for a_, b_ in zip(slopes[v], slopes['BASE'])])
        # what the arm recovers from FIX as it runs beside the arms, in the same block
        f_mean, f_lo, f_hi = t_interval([(o - a_) / D for o, a_ in zip(slopes['FIX_overlap'], slopes[v])])
        out['arms'][v] = {'residual_us': r_mean, 'residual_interval_us': [r_lo, r_hi], 'recovered_fraction': f_mean,
                          'recovered_interval': [f_lo, f_hi]}
    lo, hi = out['arms'][arm]['recovered_interval']
    if lo >= budget:
        out['verdict'] = '(b) not needed'
    elif hi < budget:
        out['verdict'] = '(b) needed'
    else:
        out.update(verdict='inconclusive', why=f'{arm} recovers {lo:.3f} to {hi:.3f} of the loss: the interval spans the '
                                               f'budget {budget:.3f}')
    return out


def bounded(x):
    """x for JSON: an unbounded value as UNBOUNDED"""
    if isinstance(x, float) and math.isinf(x):
        return UNBOUNDED
    if isinstance(x, dict):
        return {k: bounded(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [bounded(v) for v in x]
    return x


def write_json(r, path):
    json.dump(bounded(r), open(path, 'w'), indent=1, allow_nan=False)


def code(verdict):
    return {PASS: 0, 'frozen': 0, '(b) needed': 0, '(b) not needed': 0, FAIL: 1, 'invalid': 1}.get(verdict, 2)


def main(argv):
    args = argv[1:]
    out = None
    if '--json' in args:
        i = args.index('--json')
        out = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
        if out is None:
            args = []
    try:
        if len(args) == 2 and args[0] == 'gate':
            r = gate(args[1])
            for l in r['legs']:
                print(f'{l["leg"]}{"" if l["gated"] else " (not gated)"}: {l["verdict"]}')
            print(f'{r["candidate"]} against BASE, {len(r["pairs"])} pairs: {r["verdict"]}; not here: {r["not_here"]}')
        elif len(args) == 3 and args[0] == 'freeze':
            r, K = freeze(args[1])
            if r is None:
                print(f'K {K}: {LITTLE}, not frozen')
                return 2
            write_json(r, args[2])
            r['verdict'] = 'frozen'
            print(f'K {K} frozen to {args[2]}: BASE {r["slope_us"]["BASE"]:.4f} us a PDU, FIX '
                  f'{r["slope_us"]["FIX"]:.4f}, difference {r["difference_us"]:.4f}')
        elif len(args) == 3 and args[0] == 'replay':
            r = replay(args[1], args[2])
            print(f'replay of K {r["K"]}, {r["pairs"]} pairs: {r["verdict"]}' + (f' ({r["why"]})' if 'why' in r else ''))
        else:
            print(__doc__.split('\n\n')[1], file=sys.stderr)
            return 3
    except Bad as e:
        print(f'margin-gate: {e}: nothing decided', file=sys.stderr)
        return 3
    if out:
        write_json(r, out)
    return code(r['verdict'])


if __name__ == '__main__':
    sys.exit(main(sys.argv))
