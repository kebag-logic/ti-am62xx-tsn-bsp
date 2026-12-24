#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The listener margin's gate (#179) and M0's frozen K, from milan-mediad -Z's bank lines (AVB_LOOP_STATS=1).

Usage:
  margin-gate.py gate MANIFEST [--json OUT]           a candidate's gated legs against BASE
  margin-gate.py freeze MANIFEST OUT                  K from the paired anchors, BASE and FIX, frozen with its fit
  margin-gate.py replay FROZEN RESULTS [--json OUT]   M0's replay on the frozen K, and what M0 decides

MANIFEST, JSON: {"loop": "listener", "windows": [{"variant": "BASE", "pair": 1, "log": PATH}, ...]}. Two variants,
BASE and one other (the candidate; FIX for freeze), each in the same pairs, one window each a pair: the gate takes
exactly 6 pairs. PATH is a window's copy of /run/avb/loop-slow.log, relative to the manifest: one run of milan-mediad,
its settings line first. No file serves twice, by its path or by its bytes.

A window is valid only if (R1, R3): its settings line says the loop's stats on and the diagnostics off; its banks
("<loop> 10 s #N: ...") are numbered 1, 2, ... with none missing, each whole line parsed; none missed a handoff or
spans more than one request; each bank's passes are all binned, by their total, by their ring and in the table by
PDUs, and are the passes since the bank before ("to pass P"); and the run's end line ("<loop> 10 s end: #N to pass
P") is there once, after its last bank, naming it. Housekeeping writes that line only once the stop's bank is in the
file, so a lost last bank, a copy cut short or taken before the stop has none. The gate and the freeze refuse an
invalid window: missing or extra input is never a pass.

The legs (DESIGN-151-margin.md section 2), every window pooled exactly from its banks:
- the per-PDU step, gated: K is the PDU counts 1 to 8 with at least 200 passes in every window of both variants.
  In each window the least-squares slope, with an intercept and each k weighted the same, of the mean ring time at k
  against k. Over the pairs, the candidate's slope minus BASE's: its mean and two-sided 95 % t interval. Passes at a
  mean of 0.31 us or less; unresolved when the interval holds 0.31. Fewer than 3 counts in K decide nothing.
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
[{"BASE": {"k": {"n": N, "sum_ns": S, "sq_ns2": Q}, ...}, "FIX": {...}, ARM: {...}, ...}, ...]}, 10 pairs or more,
each with the same variants: BASE, FIX and the candidate arms, ARM the one of F1 + F2 + A' + H together. In each pair
and variant it fits exactly the frozen K the same way (R4); sizes outside K are stress cases, reported, never fitted;
a size of K missing anywhere: inconclusive. The replay is the board's (valid) when the mean FIX - BASE difference lies
within 15 % of D and each mean step within 15 % of its anchor's; otherwise invalid, and nothing is decided. Then for
each arm, over the pairs, with its two-sided 95 % t interval: the residual (the arm's slope minus BASE's) and the
fraction of the loss it recovers, (FIX's slope - the arm's) / D. The budget is the fraction that leaves the gate's
0.31 us a PDU: (D - 0.31) / D. For the combined arm: (b) not needed when the interval's low end reaches the budget,
(b) needed when its high end is below it, inconclusive when the interval spans it.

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
# two-sided 95 % t quantiles, by degrees of freedom
T95 = [None, 12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
       2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]
UNBOUNDED = 'unbounded'

PASS, FAIL, UNRESOLVED, AMBIGUOUS, LITTLE = 'pass', 'fail', 'unresolved', 'ambiguous', 'too little common data'


class Bad(Exception):
    """An invalid window or bad input: nothing is decided."""


BANK = re.compile(r'(?P<loop>\S+) 10 s #(?P<seq>\d+): (?P<passes>\d+) passes, (?P<binned>\d+) binned; over (?P<slow>\d+) us '
                  r'(?P<o0>\d+), 100 us (?P<o1>\d+), 150 us (?P<o2>\d+); handoffs missed (?P<missed>\d+)(?: \([^)]*\))?; '
                  r'requests (?P<requests>\d+)(?: \([^)]*\))?; to pass (?P<pass_end>\d+); max total (?P<max_total>\d+) ns'
                  r'(?:, (?P<phase>\S+) (?P<max_phase>\d+) ns, (?P=phase) over 30 us (?P<max_subset>\d+) ns)?; (?P<rest>.*)')
STOP_LOST = re.compile(r'(?P<loop>\S+) 10 s #(?P<seq>\d+): the window at stop not handed over')
END = re.compile(r'(?P<loop>\S+) 10 s end: #(?P<seq>\d+) to pass (?P<pass_end>\d+)')
SETTINGS = re.compile(r'(?P<loop>\S+) loop: passes over \d+ us go to ')
STATS_ON = re.compile(r'; stats on \(AVB_LOOP_STATS=1\), diagnostics (?P<diag>on|off)\b')


def bins_of(text):
    """' 14.25:2 255.75+:1' -> {bin: count}"""
    out = {}
    for tok in text.split():
        m = re.fullmatch(r'(\d+)\.(\d\d)(\+?):(\d+)', tok)
        if not m:
            raise Bad(f'a bin: {tok!r}')
        ns = int(m.group(1)) * 1000 + int(m.group(2)) * 10
        if ns % BIN_NS != 0 or ns // BIN_NS >= BINS or (m.group(3) == '+') != (ns // BIN_NS == BINS - 1):
            raise Bad(f'a bin: {tok!r}')
        out[ns // BIN_NS] = out.get(ns // BIN_NS, 0) + int(m.group(4))
    return out


def table_of(text):
    """' 0 n 1 sum 60000 sq 3600000000 9+ n 1 sum ...' -> ({k: (n, sum, sq)})"""
    tok = text.split()
    if len(tok) % 7:
        raise Bad(f'the table by PDUs: {text!r}')
    out = {}
    for i in range(0, len(tok), 7):
        k, n_, n, s_, s, q_, q = tok[i:i + 7]
        if (n_, s_, q_) != ('n', 'sum', 'sq') or not re.fullmatch(r'\d\+?', k) or (k.endswith('+')) != (k == '9+'):
            raise Bad(f'the table by PDUs: {text!r}')
        out[int(k.rstrip('+'))] = (int(n), int(s), int(q))
    return out


def parse_bank(m):
    b = {key: int(m.group(key)) for key in ('seq', 'passes', 'binned', 'slow', 'o0', 'o1', 'o2', 'missed', 'requests',
                                             'pass_end', 'max_total')}
    phase = m.group('phase')
    b['max_phase'] = int(m.group('max_phase')) if phase else 0
    b['max_subset'] = int(m.group('max_subset')) if phase else 0
    b['total'], b['ring'], b['subset'], b['table'], b['hz'] = {}, {}, {}, {}, None
    for part in m.group('rest').split('; '):
        if part.startswith('total us'):
            b['total'] = bins_of(part[len('total us'):])
        elif phase and part.startswith(f'{phase} over 30 us, us'):
            b['subset'] = bins_of(part[len(f'{phase} over 30 us, us'):])
        elif phase and part.startswith(f'{phase} us'):
            b['ring'] = bins_of(part[len(f'{phase} us'):])
        elif phase and part.startswith(f'{phase} by '):
            t = re.fullmatch(rf'{re.escape(phase)} by \S+, ticks at (\d+) Hz:(.*)', part)
            if not t:
                raise Bad(f'the table by PDUs: {part!r}')
            b['hz'], b['table'] = int(t.group(1)), table_of(t.group(2))
        else:
            raise Bad(f'a part of bank #{b["seq"]}: {part!r}')
    if phase != 'ring' or b['hz'] is None:
        raise Bad(f'bank #{b["seq"]}: no ring phase or no table by PDUs (not the listener\'s line)')
    return b


def window(path, loop):
    """A window's file: its pooled counts. Bad when it is not valid (R1, R3)."""
    try:
        lines = open(path, encoding='utf-8').read().splitlines()
    except OSError as e:
        raise Bad(f'{path}: {e.strerror}')
    settings, banks, ends = [], [], []
    for line in lines:
        s = SETTINGS.match(line)
        if s and s.group('loop') == loop:
            settings.append(STATS_ON.search(line))
            continue
        if not line.startswith(f'{loop} 10 s '):
            continue
        lost = STOP_LOST.match(line)
        if lost and lost.group('loop') == loop:
            raise Bad(f'{path}: bank #{lost.group("seq")}, the window at stop, not handed over')
        e = END.fullmatch(line)
        if e:
            ends.append((len(banks), int(e.group('seq')), int(e.group('pass_end'))))
            continue
        m = BANK.fullmatch(line)
        if not m:
            raise Bad(f'{path}: a line of the {loop}\'s banks that does not parse (cut short?): {line[:80]!r}')
        banks.append(parse_bank(m))
    if len(settings) != 1:
        raise Bad(f'{path}: {len(settings)} settings lines of the {loop} (one run a window)')
    if settings[0] is None:
        raise Bad(f'{path}: the {loop}\'s stats not on')
    if settings[0].group('diag') != 'off':
        raise Bad(f'{path}: the diagnostics on (every window runs without them, R1)')
    if not banks:
        raise Bad(f'{path}: no bank of the {loop}')
    if len(ends) != 1:
        raise Bad(f'{path}: {len(ends)} end lines of the {loop}: the run not whole (its last bank lost, or the copy cut '
                  f'short or taken before the stop)')
    after, end_seq, end_pass = ends[0]
    if after != len(banks) or end_seq != banks[-1]['seq'] or end_pass != banks[-1]['pass_end']:
        raise Bad(f'{path}: the end line names #{end_seq} to pass {end_pass}, the last bank is #{banks[-1]["seq"]} to '
                  f'pass {banks[-1]["pass_end"]}{" and a bank follows it" if after != len(banks) else ""}')
    w = {'path': path, 'banks': len(banks), 'passes': 0, 'over': [0, 0, 0], 'ring': [0] * BINS, 'subset': [0] * BINS,
         'total': [0] * BINS, 'n': [0] * PDUS, 'ticks': [0] * PDUS, 'sq': [0] * PDUS, 'max_ring_ns': 0,
         'max_total_ns': 0, 'hz': banks[0]['hz'], 'slow_us': banks[0]['slow']}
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
        if b['hz'] != w['hz'] or b['slow'] != w['slow_us']:
            raise Bad(f'{where}: the counter\'s rate or the threshold changed within the window')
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
    return w


def load(manifest):
    try:
        m = json.load(open(manifest, encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise Bad(f'{manifest}: {e}')
    loop = m.get('loop', 'listener')
    here = os.path.dirname(os.path.abspath(manifest))
    by, seen = {}, {}
    for e in m.get('windows', []):
        if not {'variant', 'pair', 'log'} <= set(e):
            raise Bad(f'{manifest}: a window without variant, pair or log: {e}')
        key = (e['variant'], e['pair'])
        if key in by:
            raise Bad(f'{manifest}: two windows of {e["variant"]} in pair {e["pair"]}')
        path = os.path.join(here, e['log'])
        by[key] = window(path, loop)
        by[key]['sha256'] = hashlib.sha256(open(path, 'rb').read()).hexdigest()
        for what in (os.path.realpath(path), by[key]['sha256']):
            if what in seen:
                raise Bad(f'{manifest}: {e["log"]} is the window of {seen[what]} again (by its '
                          f'{"path" if what.startswith("/") else "bytes"}): one run a window')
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


def t_interval(d):
    n = len(d)
    mean = sum(d) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in d) / (n - 1))
    t = T95[n - 1] if n - 1 < len(T95) else 1.96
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


def replay(frozen, results):
    try:
        fz = json.load(open(frozen, encoding='utf-8'))
        rs = json.load(open(results, encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise Bad(str(e))
    if fz.get('weights') != 'equal' or fz.get('intercept') != 'fitted' or len(fz.get('K', [])) < 3:
        raise Bad(f'{frozen}: not a frozen K with equal weights and a fitted intercept')
    K = [int(k) for k in fz['K']]
    D = fz['difference_us']
    pairs, arm = rs.get('pairs'), rs.get('combined')
    if not isinstance(pairs, list) or len(pairs) < REPLAY_PAIRS:
        raise Bad(f'{results}: {len(pairs) if isinstance(pairs, list) else "no"} pairs: M0 takes {REPLAY_PAIRS} or more')
    variants = sorted(pairs[0])
    if any(sorted(p) != variants for p in pairs) or not {'BASE', 'FIX', arm} <= set(variants):
        raise Bad(f'{results}: every pair needs the same variants, BASE, FIX and the combined arm {arm!r}')
    arms = [v for v in variants if v not in ('BASE', 'FIX')]
    out = {'K': K, 'pairs': len(pairs), 'combined': arm, 'stress': {}}
    slopes = {v: [] for v in variants}
    for i, p in enumerate(pairs):
        for v in variants:
            sizes = {int(k): s_ for k, s_ in p[v].items()}
            missing = [k for k in K if k not in sizes or sizes[k].get('n', 0) < 1]
            if missing:
                out.update(verdict='inconclusive', why=f'K not replayable: {v} in pair {i + 1} has no replay of size '
                                                       f'{missing}')
                return out
            slopes[v].append(ols_slope(K, [sizes[k]['sum_ns'] / sizes[k]['n'] / 1000 for k in K])[0])
    # each size's mean and spread over the pairs, K's and the stress sizes apart
    for v in variants:
        pooled_ = {}
        for p in pairs:
            for k, s_ in p[v].items():
                a_ = pooled_.setdefault(int(k), [0, 0, 0])
                a_[0], a_[1], a_[2] = a_[0] + s_['n'], a_[1] + s_['sum_ns'], a_[2] + s_.get('sq_ns2', 0)
        out.setdefault('means_us', {})[v] = {k: [mean_us(n, t, 1e9), sd_us(n, t, q, 1e9)]
                                             for k, (n, t, q) in sorted(pooled_.items()) if k in K and n}
        out['stress'][v] = {k: mean_us(n, t, 1e9) for k, (n, t, q) in sorted(pooled_.items()) if k not in K and n}
    mean = lambda xs: sum(xs) / len(xs)
    diff = [f - b for f, b in zip(slopes['FIX'], slopes['BASE'])]
    out.update(slope_us={v: mean(slopes[v]) for v in variants}, difference_us=mean(diff),
               anchors_slope_us=fz['slope_us'], anchors_difference_us=D)
    ok = all(abs(mean(slopes[v]) - fz['slope_us'][v]) <= VALIDATE * abs(fz['slope_us'][v]) for v in ('BASE', 'FIX')) and \
        abs(mean(diff) - D) <= VALIDATE * abs(D)
    if not ok:
        out.update(verdict='invalid', why='the replay is not the board\'s: off the anchors by more than 15 %')
        return out
    if D <= 0:
        out.update(verdict='inconclusive', why=f'the anchors\' difference {D} us a PDU: no loss to recover')
        return out
    budget = (D - STEP_GATE_US) / D
    out['budget_fraction'] = budget
    out['arms'] = {}
    for v in arms:
        r_mean, r_lo, r_hi = t_interval([a_ - b_ for a_, b_ in zip(slopes[v], slopes['BASE'])])
        f_mean, f_lo, f_hi = t_interval([(f - a_) / D for f, a_ in zip(slopes['FIX'], slopes[v])])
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
        out = args[i + 1]
        del args[i:i + 2]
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
