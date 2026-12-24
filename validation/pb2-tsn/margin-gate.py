#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The listener margin's gate (#179) and M0's frozen K, from milan-mediad -Z's bank lines (AVB_LOOP_STATS=1).

Usage:
  margin-gate.py gate MANIFEST [--json OUT]           a candidate's gated legs against BASE
  margin-gate.py freeze MANIFEST OUT                  K from the paired anchors, BASE and FIX, frozen with its fit
  margin-gate.py replay FROZEN RESULTS [--json OUT]   M0's replay against the frozen K

MANIFEST, JSON: {"loop": "listener", "windows": [{"variant": "BASE", "pair": 1, "log": PATH}, ...]}. Two variants,
BASE and one other (the candidate; FIX for freeze), each in the same pairs, one window each a pair. PATH is a window's
copy of /run/avb/loop-slow.log, relative to the manifest: one run of milan-mediad, its settings line first.

A window is valid only if (R1, R3): its settings line says the loop's stats on and the diagnostics off; its banks
("<loop> 10 s #N: ...") are numbered 1, 2, ... with none missing; none missed a handoff or spans more than one
request; each bank's passes are all binned, by their total, by their ring and in the table by PDUs; and the window at
stop was handed over. The gate and the freeze refuse an invalid window.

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

freeze writes K, the anchors' slopes and their difference, the fit (equal weights, a fitted intercept) and each
anchor's sha256. replay takes M0's results, JSON: {"BASE": {"k": {"n": N, "sum_ns": S, "sq_ns2": Q}, ...}, "FIX": ...},
and fits exactly the frozen K the same way (R4). Sizes outside K are stress cases, reported, never fitted. A size of K
missing from either variant: inconclusive. Valid when the FIX - BASE difference lies within 15 % of the anchors' and
each step within 15 % of its anchor's.

Exit status: 0 pass, frozen or valid; 1 fail or invalid; 2 unresolved, ambiguous, too little common data or
inconclusive; 3 an invalid window or bad input.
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
# two-sided 95 % t quantiles, by degrees of freedom
T95 = [None, 12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
       2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]

PASS, FAIL, UNRESOLVED, AMBIGUOUS, LITTLE = 'pass', 'fail', 'unresolved', 'ambiguous', 'too little common data'


class Bad(Exception):
    """An invalid window or bad input: nothing is decided."""


BANK = re.compile(r'(?P<loop>\S+) 10 s #(?P<seq>\d+): (?P<passes>\d+) passes, (?P<binned>\d+) binned; over (?P<slow>\d+) us '
                  r'(?P<o0>\d+), 100 us (?P<o1>\d+), 150 us (?P<o2>\d+); handoffs missed (?P<missed>\d+)(?: \([^)]*\))?; '
                  r'requests (?P<requests>\d+)(?: \([^)]*\))?; to pass (?P<pass_end>\d+); max total (?P<max_total>\d+) ns'
                  r'(?:, (?P<phase>\S+) (?P<max_phase>\d+) ns, (?P=phase) over 30 us (?P<max_subset>\d+) ns)?; (?P<rest>.*)')
STOP_LOST = re.compile(r'(?P<loop>\S+) 10 s #(?P<seq>\d+): the window at stop not handed over')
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
    settings, banks = [], []
    for line in lines:
        s = SETTINGS.match(line)
        if s and s.group('loop') == loop:
            settings.append(STATS_ON.search(line))
            continue
        m = BANK.fullmatch(line)
        if m and m.group('loop') == loop:
            banks.append(parse_bank(m))
            continue
        lost = STOP_LOST.match(line)
        if lost and lost.group('loop') == loop:
            raise Bad(f'{path}: bank #{lost.group("seq")}, the window at stop, not handed over')
    if len(settings) != 1:
        raise Bad(f'{path}: {len(settings)} settings lines of the {loop} (one run a window)')
    if settings[0] is None:
        raise Bad(f'{path}: the {loop}\'s stats not on')
    if settings[0].group('diag') != 'off':
        raise Bad(f'{path}: the diagnostics on (every window runs without them, R1)')
    if not banks:
        raise Bad(f'{path}: no bank of the {loop}')
    w = {'path': path, 'banks': len(banks), 'passes': 0, 'over': [0, 0, 0], 'ring': [0] * BINS, 'subset': [0] * BINS,
         'total': [0] * BINS, 'n': [0] * PDUS, 'ticks': [0] * PDUS, 'sq': [0] * PDUS, 'max_ring_ns': 0,
         'max_total_ns': 0, 'hz': banks[0]['hz'], 'slow_us': banks[0]['slow']}
    for i, b in enumerate(banks):
        where = f'{path}: bank #{b["seq"]}'
        if b['seq'] != i + 1:
            raise Bad(f'{path}: bank #{i + 1} missing (#{b["seq"]} next): a window lost')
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
    by = {}
    for e in m.get('windows', []):
        if not {'variant', 'pair', 'log'} <= set(e):
            raise Bad(f'{manifest}: a window without variant, pair or log: {e}')
        key = (e['variant'], e['pair'])
        if key in by:
            raise Bad(f'{manifest}: two windows of {e["variant"]} in pair {e["pair"]}')
        path = os.path.join(here, e['log'])
        by[key] = window(path, loop)
        by[key]['sha256'] = hashlib.sha256(open(path, 'rb').read()).hexdigest()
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
    """the candidate's quantile at most BASE's + gate, from the bins that hold each; no pass on either side: none
    to compare, on one side only: not decided"""
    if cb is None and bb is None:
        return PASS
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
    d = []
    for p in pairs:
        x = quantile_bin(by[(cand, p)]['subset'], 99, 100)
        y = quantile_bin(by[('BASE', p)]['subset'], 99, 100)
        if x is not None and y is not None:
            d.append(x[0] - y[0])
    leg['pair_differences_us'] = d
    if v != AMBIGUOUS and d and min(d) <= TAIL_GATE_US < max(d):
        v = UNRESOLVED
    leg['verdict'] = v
    return leg


def max_leg(cand, pairs, by):
    ring = max(by[(cand, p)]['max_ring_ns'] for p in pairs) / 1000
    work = max(by[(cand, p)]['max_total_ns'] for p in pairs) / 1000
    return {'leg': 'ring max', 'gated': True, 'candidate_max_ring_us': ring, 'candidate_max_total_us': work,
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
    out = {'K': K, 'stress': {}}
    slope = {}
    for v in ('BASE', 'FIX'):
        sizes = {int(k): s for k, s in rs.get(v, {}).items()}
        missing = [k for k in K if k not in sizes or sizes[k].get('n', 0) < 1]
        if missing:
            out.update(verdict='inconclusive', why=f'K not replayable: {v} has no replay of size {missing}')
            return out
        ys = [sizes[k]['sum_ns'] / sizes[k]['n'] / 1000 for k in K]
        slope[v] = ols_slope(K, ys)[0]
        out['stress'][v] = {k: s['sum_ns'] / s['n'] / 1000 for k, s in sorted(sizes.items()) if k not in K and s.get('n')}
    diff = slope['FIX'] - slope['BASE']
    out.update(slope_us=slope, difference_us=diff, anchors_slope_us=fz['slope_us'],
               anchors_difference_us=fz['difference_us'])
    ok = all(abs(slope[v] - fz['slope_us'][v]) <= VALIDATE * abs(fz['slope_us'][v]) for v in ('BASE', 'FIX')) and \
        abs(diff - fz['difference_us']) <= VALIDATE * abs(fz['difference_us'])
    out['verdict'] = 'valid' if ok else 'invalid'
    return out


def code(verdict):
    return {PASS: 0, 'frozen': 0, 'valid': 0, FAIL: 1, 'invalid': 1}.get(verdict, 2)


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
            json.dump(r, open(args[2], 'w'), indent=1)
            r['verdict'] = 'frozen'
            print(f'K {K} frozen to {args[2]}: BASE {r["slope_us"]["BASE"]:.4f} us a PDU, FIX '
                  f'{r["slope_us"]["FIX"]:.4f}, difference {r["difference_us"]:.4f}')
        elif len(args) == 3 and args[0] == 'replay':
            r = replay(args[1], args[2])
            print(f'replay of K {r["K"]}: {r["verdict"]}' + (f' ({r["why"]})' if 'why' in r else ''))
        else:
            print(__doc__.split('\n\n')[1], file=sys.stderr)
            return 3
    except Bad as e:
        print(f'margin-gate: {e}: nothing decided', file=sys.stderr)
        return 3
    if out:
        json.dump(r, open(out, 'w'), indent=1, default=str)
    return code(r['verdict'])


if __name__ == '__main__':
    sys.exit(main(sys.argv))
