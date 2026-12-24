#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""margin-gate.py on windows made here: bank lines as milan-mediad -Z writes them (loop_prof.c prof_bank_line).

- the line as the C test has it (tests/test_loop_prof.c's "the line"), parsed field by field;
- invalid windows refused, each for its reason: a handoff missed, a bank across two requests, a bank lost, a bank
  not whole, the diagnostics on, no stats, two runs, the window at stop not handed over, the subset off its count;
- the rate over 100 us (R2): unequal exposures, equal rates, both zero, zero at BASE against one, a significance
  that cannot change the verdict, an exposure of zero;
- K and the per-PDU step: counts not consecutive, the 199/200 cutoff in one window, equal weights whatever each
  count's passes, the fitted intercept, too little common data, a pass, a fail, an unresolved interval;
- the tail, the max, the all-pass check; the gate end to end;
- M0's K (R4): frozen with the anchors' fit; a replay of exactly K valid; stress sizes reported, never fitted; a size
  of K missing inconclusive; off the anchors by more than 15 % invalid; a frozen K without its fit refused.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, 'margin-gate.py')
spec = importlib.util.spec_from_file_location('margin_gate', TOOL)
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)

failures = 0


def check(cond, what):
    global failures
    print(f'[{"PASS" if cond else "FAIL"}] {what}')
    failures += not cond


HZ = 1000000000                 # 1 ns a tick: the sums in ns
SETTINGS = ('listener loop: passes over 60 us go to /run/avb/loop-slow.log; prefetch on (AVB_LOOP_PREFETCH=1), with 20 '
            'us or more of the spin left; stats on (AVB_LOOP_STATS=1), diagnostics off (AVB_DIAGNOSTICS not 1)')


def bins_text(h):
    out = ''
    for i, c in sorted(h.items()):
        ns = i * 250
        out += f' {ns // 1000}.{ns % 1000 // 10:02d}{"+" if i == 1023 else ""}:{c}'
    return out


def bank(seq, groups, slow=60, missed=0, requests=1, pass_end=0):
    """a bank's line from groups of passes: (ring ns, total ns, PDUs, count)"""
    n = sum(g[3] for g in groups)
    over = [sum(c for _, t, _, c in groups if t > th) for th in (slow * 1000, 100000, 150000)]
    total, ring, subset, table = {}, {}, {}, {}
    for r, t, k, c in groups:
        total[min(t // 250, 1023)] = total.get(min(t // 250, 1023), 0) + c
        ring[min(r // 250, 1023)] = ring.get(min(r // 250, 1023), 0) + c
        if t > 30000:
            subset[min(r // 250, 1023)] = subset.get(min(r // 250, 1023), 0) + c
        kk = min(k, 9)
        a = table.get(kk, [0, 0, 0])
        table[kk] = [a[0] + c, a[1] + c * r, a[2] + c * r * r]
    mx = lambda vs: max(vs, default=0)
    t = ''.join(f' {k}{"+" if k == 9 else ""} n {v[0]} sum {v[1]} sq {v[2]}' for k, v in sorted(table.items()))
    return (f'listener 10 s #{seq}: {n} passes, {n} binned; over {slow} us {over[0]}, 100 us {over[1]}, 150 us {over[2]}; '
            f'handoffs missed {missed}{" (the window is invalid)" if missed else ""}; requests {requests}'
            f'{" (no pass between them: the window is longer)" if requests > 1 else ""}; to pass {pass_end}; max total '
            f'{mx(g[1] for g in groups)} ns, ring {mx(g[0] for g in groups)} ns, ring over 30 us '
            f'{mx(g[0] for g in groups if g[1] > 30000)} ns; total us{bins_text(total)}; ring us{bins_text(ring)}; ring '
            f'over 30 us, us{bins_text(subset)}; ring by pdus, ticks at {HZ} Hz:{t}')


def window_text(banks_groups, settings=SETTINGS, slow=60, extra=()):
    lines = [settings]
    for i, g in enumerate(banks_groups):
        lines.append(bank(i + 1, g, slow=slow))
        lines.append(f'listener slow pass {1000 + i} at gPTP 0.000000000: 61.0 us; did pdus 3')
    lines.extend(extra)
    return '\n'.join(lines) + '\n'


def linear(intercept_us, step_us, sizes, n=250, other=None):
    """groups whose mean ring at k is intercept + step k, n passes each size; other: extra groups"""
    g = [(int((intercept_us + step_us * k) * 1000), 25000, k, n) for k in sizes]
    g.append((5000, 20000, 0, 1000))
    return g + (other or [])


class Run:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix='margin-gate.', dir=os.environ.get('TMPDIR'))
        self.n = 0

    def window(self, banks_groups, **kw):
        self.n += 1
        name = f'w{self.n}.log'
        open(os.path.join(self.dir, name), 'w').write(window_text(banks_groups, **kw))
        return name

    def manifest(self, entries):
        self.n += 1
        path = os.path.join(self.dir, f'm{self.n}.json')
        json.dump({'loop': 'listener', 'windows': [{'variant': v, 'pair': p, 'log': l} for v, p, l in entries]},
                  open(path, 'w'))
        return path

    def pairs(self, base, cand, name='FIX'):
        """a manifest of pairs: base and cand are lists of each pair's banks"""
        e = []
        for i, (b, c) in enumerate(zip(base, cand)):
            e.append(('BASE', i + 1, self.window(b)))
            e.append((name, i + 1, self.window(c)))
        return self.manifest(e)


def cli(*args):
    p = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


R = Run()

# ---- the C line, parsed ------------------------------------------------------------------------------------------------
C_LINE = ('listener 10 s #1: 4 passes, 4 binned; over 60 us 1, 100 us 1, 150 us 1; handoffs missed 0; requests 1; to pass '
          '4; max total 601500 ns, ring 300000 ns, ring over 30 us 300000 ns; total us 15.75:2 46.00:1 255.75+:1; ring us '
          '14.25:2 35.00:1 255.75+:1; ring over 30 us, us 35.00:1 255.75+:1; ring by pdus, ticks at 200000000 Hz: 0 n 1 '
          'sum 60000 sq 3600000000 3 n 2 sum 5700 sq 16245000 9+ n 1 sum 7000 sq 49000000')
b = mg.parse_bank(mg.BANK.fullmatch(C_LINE))
check(b['seq'] == 1 and b['passes'] == 4 and (b['o0'], b['o1'], b['o2']) == (1, 1, 1) and b['missed'] == 0 and
      b['requests'] == 1 and b['pass_end'] == 4 and b['max_phase'] == 300000 and b['hz'] == 200000000 and
      b['table'] == {0: (1, 60000, 3600000000), 3: (2, 5700, 16245000), 9: (1, 7000, 49000000)} and
      b['ring'] == {57: 2, 140: 1, 1023: 1} and b['subset'] == {140: 1, 1023: 1} and b['total'] == {63: 2, 184: 1, 1023: 1},
      'the C test\'s line, parsed field by field')

# ---- invalid windows ---------------------------------------------------------------------------------------------------
good = [linear(10, 2.6, [1, 2, 3])] * 2
cases = {
    'a handoff missed': window_text(good).replace('handoffs missed 0;', 'handoffs missed 1 (the window is invalid);', 1),
    'a bank across two requests': window_text(good).replace('; requests 1;', '; requests 2 (no pass between them: the '
                                                             'window is longer);', 1),
    'a bank lost': window_text(good).replace('listener 10 s #2:', 'listener 10 s #3:'),
    'a bank not whole': window_text(good).replace('1750 passes, 1750 binned', '1751 passes, 1751 binned', 1),
    'the diagnostics on': window_text(good, settings=SETTINGS.replace('diagnostics off (AVB_DIAGNOSTICS not 1)',
                                                                      'diagnostics on (AVB_DIAGNOSTICS=1)')),
    'no stats': window_text(good, settings=SETTINGS.split('; stats on')[0]),
    'two runs': window_text(good, extra=[SETTINGS]),
    'the window at stop not handed over': window_text(good, extra=['listener 10 s #3: the window at stop not handed '
                                                                   'over (no pass in 20 ms): it is lost']),
}
for why, text in cases.items():
    path = os.path.join(R.dir, 'bad.log')
    open(path, 'w').write(text)
    try:
        mg.window(path, 'listener')
        refused = ''
    except mg.Bad as e:
        refused = str(e)
    check(refused != '', f'refused, {why}: {refused}')
# the subset against its count, at a threshold of 30 us
path = os.path.join(R.dir, 'bad.log')
good30 = [linear(10, 2.6, [1, 2, 3], other=[(20000, 40000, 1, 5)])]
open(path, 'w').write(window_text(good30, slow=30, settings=SETTINGS.replace('over 60 us', 'over 30 us')).replace(
    'over 30 us 5,', 'over 30 us 4,', 1))
try:
    mg.window(path, 'listener')
    refused = ''
except mg.Bad as e:
    refused = str(e)
check('by the ring over 30 us' in refused, f'refused, the subset off its count at 30 us: {refused}')
m = R.pairs([good, good], [good, good])
rc, out = cli('gate', m)
check(rc == 0, f'the same windows both sides: rc {rc}')
bad = R.manifest([('BASE', 1, 'bad.log'), ('FIX', 1, R.window(good)), ('BASE', 2, R.window(good)),
                  ('FIX', 2, R.window(good))])
rc, out = cli('gate', bad)
check(rc == 3 and 'nothing decided' in out, f'the gate refuses an invalid window: rc {rc}, {out.strip()[-90:]}')


# ---- the rate over 100 us (R2) -------------------------------------------------------------------------------------------
def rate(base, cand):
    """base, cand: (over 100 us, passes) a pair, two pairs"""
    by = {}
    for v, (o, n) in (('BASE', base), ('CAND', cand)):
        for p in (1, 2):
            by[(v, p)] = {'over': [o[p - 1], o[p - 1], 0], 'passes': n[p - 1]}
    return mg.rate_leg('CAND', [1, 2], by)


r = rate(((7, 0), (300000, 300000)), ((4, 6), (450000, 450000)))
check(r['verdict'] == 'pass', f'unequal exposures, 10 in 900000 against 7 in 600000: {r["verdict"]}')
r = rate(((5, 0), (250000, 250000)), ((2, 3), (250000, 250000)))
check(r['verdict'] == 'pass', f'equal: 5 in 500000 each: {r["verdict"]}')
r = rate(((0, 0), (250000, 250000)), ((0, 0), (250000, 250000)))
check(r['verdict'] == 'pass' and 'report_only_p' not in r, f'both zero: {r["verdict"]}')
r = rate(((0, 0), (250000, 250000)), ((1, 0), (250000, 250000)))
check(r['verdict'] == 'fail' and r['report_only_ratio'] == float('inf'), f'zero at BASE, one at the candidate: '
      f'{r["verdict"]}')
r = rate(((7, 0), (300000, 300000)), ((8, 0), (300000, 300000)))
check(r['verdict'] == 'fail' and r['report_only_p'] > 0.5 and r['report_only_ratio_interval'][0] < 1.0,
      f'8 against 7: fails whatever its p ({r["report_only_p"]:.3f}) and interval')
try:
    rate(((0, 0), (0, 0)), ((0, 0), (250000, 250000)))
    refused = False
except mg.Bad:
    refused = True
check(refused, 'an exposure of zero: nothing decided')
# the rule exact in integers, at a scale where the two rates as floats compare equal
nb, nc = 10148866858725372, 6627831417943100
check(32 / nc <= 49 / nb and 32 * nb > 49 * nc, 'the case: as floats the rates compare equal, in integers they do not')
r = rate(((49, 0), (nb // 2, nb - nb // 2)), ((32, 0), (nc // 2, nc - nc // 2)))
check(r['verdict'] == 'fail', f'the rule in integers: 32 in {nc} against 49 in {nb} fails')

# ---- K and the per-PDU step ----------------------------------------------------------------------------------------------
# K from counts not consecutive: 1, 3, 5, 7 everywhere, 2 at 199 in one window and 200 elsewhere, 4 at exactly 200
base_w = lambda n2: [linear(10, 2.6, [1, 3, 5, 7]) + [(int((10 + 2.6 * 2) * 1000), 25000, 2, n2),
                                                       (int((10 + 2.6 * 4) * 1000), 25000, 4, 200)]]
m = R.pairs([base_w(200), base_w(199), base_w(200)], [base_w(200), base_w(200), base_w(200)])
cand, pairs, by = mg.load(m)
check(mg.common_k(list(by.values())) == [1, 3, 4, 5, 7], f'K: {mg.common_k(list(by.values()))}, 2 out for its 199')
m = R.pairs([base_w(200)] * 3, [base_w(200), base_w(200), base_w(199)])
cand, pairs, by = mg.load(m)
k = mg.step_leg(cand, pairs, by)['K']
check(k == [1, 3, 4, 5, 7], f'the step leg\'s K: {k}, 2 out for its 199 at {cand}')
k = mg.freeze(m)[0]['K']
check(k == [1, 3, 4, 5, 7], f'the frozen K: {k}, 2 out for its 199 at {cand}')
# the fit: an intercept fitted, each count weighted the same whatever its passes
s, c = mg.ols_slope([1, 3, 5, 7], [12.0, 20.0, 22.0, 30.0])
check(abs(s - 2.8) < 1e-12 and abs(c - 9.8) < 1e-12, f'the fit with its intercept: slope {s} (through 0 it would be '
      f'{392 / 84:.3f}), intercept {c}')
uneven = [[(12000, 25000, 1, 200), (20000, 25000, 3, 5000), (22000, 25000, 5, 200), (30000, 25000, 7, 5000),
           (5000, 20000, 0, 1000)]]
w = mg.window(os.path.join(R.dir, R.window(uneven)), 'listener')
check(abs(mg.window_slope(w, [1, 3, 5, 7])[0] - 2.8) < 1e-9, 'each count weighted the same, 200 or 5000 passes')
# too little common data
m = R.pairs([[linear(10, 2.6, [1, 2])]] * 2, [[linear(10, 2.6, [1, 2])]] * 2)
rc, out = cli('gate', m)
check(rc == 2 and 'per-PDU step: too little common data' in out, f'2 counts in common: rc {rc}')


def step(cand_steps, base_step=2.6):
    m = R.pairs([[linear(10, base_step, [1, 2, 3, 4])] for _ in cand_steps],
                [[linear(10, s, [1, 2, 3, 4])] for s in cand_steps])
    cand, pairs, by = mg.load(m)
    return mg.step_leg(cand, pairs, by)


r = step([2.8, 2.81, 2.79, 2.8, 2.8, 2.8])
check(r['verdict'] == 'pass' and abs(r['mean_us'] - 0.2) < 0.01, f'0.2 us a PDU more: {r["verdict"]}, '
      f'{r["mean_us"]:.3f}')
r = step([3.0, 3.01, 2.99, 3.0, 3.0, 3.0])
check(r['verdict'] == 'fail', f'0.4 us a PDU more: {r["verdict"]}')
r = step([2.6, 3.2, 2.7, 3.1, 2.8, 3.0])
check(r['verdict'] == 'unresolved' and r['interval_us'][0] < 0.31 < r['interval_us'][1],
      f'pairs spread across 0.31: {r["verdict"]} {r["interval_us"]}')

# ---- the tail, the max, the all-pass check -------------------------------------------------------------------------------
def tail(base_ring_us, cand_ring_us, pairs=2):
    """the passes over 30 us in total: 1000 at 20 us of ring and 20 at the given ring, a pair each"""
    mk = lambda r_us: [[(20000, 40000, 1, 1000), (int(r_us * 1000), 60000, 1, 20), (5000, 20000, 0, 100)]]
    m = R.pairs([mk(base_ring_us)] * pairs, [mk(c) for c in cand_ring_us])
    cand, ps, by = mg.load(m)
    return mg.tail_leg(cand, ps, by)


r = tail(40.0, [41.0, 41.0])
check(r['verdict'] == 'pass', f'the tail 1 us over: {r["verdict"]} {r["candidate_bin_us"]}')
r = tail(40.0, [43.0, 43.0])
check(r['verdict'] == 'fail', f'the tail 3 us over: {r["verdict"]}')
r = tail(40.0, [42.5, 42.5])
check(r['verdict'] == 'ambiguous', f'2.5 us over, inside the bins: {r["verdict"]}')
r = tail(40.0, [41.0, 44.0])
check(r['verdict'] in ('unresolved', 'ambiguous', 'fail') and r['pair_differences_us'] == [1.0, 4.0],
      f'pairs straddling 2.5 us: {r["verdict"]} {r["pair_differences_us"]}')
by = {('C', 1): {'max_ring_ns': 109999, 'max_total_ns': 130000}, ('C', 2): {'max_ring_ns': 1000, 'max_total_ns': 1}}
check(mg.max_leg('C', [1, 2], by)['verdict'] == 'pass', 'the ring max 109.999 us: passes')
by[('C', 2)]['max_ring_ns'] = 110000
check(mg.max_leg('C', [1, 2], by)['verdict'] == 'fail', 'the ring max 110 us: fails')

# the gate end to end: a candidate good on every leg, and one that fails one
win = lambda s: [linear(10, s, [1, 2, 3, 4], other=[(30000, 60000, 1, 20)])]
m = R.pairs([win(2.6)] * 6, [win(2.7)] * 6, name='CAND')
rc, out = cli('gate', m, '--json', os.path.join(R.dir, 'gate.json'))
rep = json.load(open(os.path.join(R.dir, 'gate.json')))
check(rc == 0 and rep['verdict'] == 'pass' and [l['verdict'] for l in rep['legs']][:4] == ['pass'] * 4,
      f'the gate, a candidate good on every leg: rc {rc}')
over = lambda s: [linear(10, s, [1, 2, 3, 4], other=[(30000, 60000, 1, 20), (30000, 120000, 1, 1)])]
m = R.pairs([win(2.6)] * 6, [over(2.6)] * 6, name='CAND')
rc, out = cli('gate', m)
check(rc == 1 and 'rate over 100 us: fail' in out, f'the gate, passes over 100 us at the candidate only: rc {rc}')

# ---- M0's K (R4) -----------------------------------------------------------------------------------------------------
anchors = R.pairs([[linear(10, 2.6, [1, 3, 5, 7])]] * 6, [[linear(10, 5.2, [1, 3, 5, 7])]] * 6)
frozen = os.path.join(R.dir, 'k.json')
rc, out = cli('freeze', anchors, frozen)
fz = json.load(open(frozen)) if rc == 0 else {}
check(rc == 0 and fz['K'] == [1, 3, 5, 7] and fz['weights'] == 'equal' and fz['intercept'] == 'fitted' and
      abs(fz['difference_us'] - 2.6) < 1e-3 and len(fz['anchors']) == 12 and all(len(a['sha256']) == 64
                                                                                 for a in fz['anchors']),
      f'frozen: K {fz.get("K")}, the anchors\' difference {fz.get("difference_us")}')


def results(base, fix):
    path = os.path.join(R.dir, f'r{len(os.listdir(R.dir))}.json')
    to = lambda d: {str(k): {'n': 1000, 'sum_ns': int(v * 1000 * 1000), 'sq_ns2': 0} for k, v in d.items()}
    json.dump({'BASE': to(base), 'FIX': to(fix)}, open(path, 'w'))
    return path


lin = lambda c, s, ks: {k: c + s * k for k in ks}
rc, out = cli('replay', frozen, results(lin(3, 2.5, [1, 3, 5, 7]), lin(3, 5.0, [1, 3, 5, 7])))
check(rc == 0 and 'valid' in out, f'a replay of exactly K, within 15 %: rc {rc} {out.strip()}')
stress = {**lin(3, 5.0, [1, 3, 5, 7]), 2: 500.0, 9: 0.0}
rc, out = cli('replay', frozen, results(lin(3, 2.5, [1, 3, 5, 7]), stress), '--json', os.path.join(R.dir, 'rp.json'))
rp = json.load(open(os.path.join(R.dir, 'rp.json')))
check(rc == 0 and abs(rp['slope_us']['FIX'] - 5.0) < 1e-9 and sorted(map(int, rp['stress']['FIX'])) == [2, 9],
      f'stress sizes 2 and 9 reported, not fitted: FIX {rp["slope_us"]["FIX"]}')
rc, out = cli('replay', frozen, results(lin(3, 2.5, [1, 3, 7, 2]), lin(3, 5.0, [1, 3, 5, 7])))
check(rc == 2 and 'inconclusive' in out and '[5]' in out, f'size 5 of K missing at BASE: rc {rc} {out.strip()}')
rc, out = cli('replay', frozen, results(lin(3, 2.5, [1, 3, 5, 7]), lin(3, 6.0, [1, 3, 5, 7])))
check(rc == 1 and 'invalid' in out, f'FIX\'s step 6.0 against the anchors\' 5.2: rc {rc}')
fz2 = dict(fz, weights='by passes')
json.dump(fz2, open(os.path.join(R.dir, 'k2.json'), 'w'))
rc, out = cli('replay', os.path.join(R.dir, 'k2.json'), results(lin(3, 2.5, [1, 3, 5, 7]), lin(3, 5.0, [1, 3, 5, 7])))
check(rc == 3, f'a frozen K weighted by passes: refused, rc {rc}')
rc, out = cli('freeze', R.pairs([[linear(10, 2.6, [1, 2])]] * 2, [[linear(10, 5.2, [1, 2])]] * 2),
              os.path.join(R.dir, 'k3.json'))
check(rc == 2 and not os.path.exists(os.path.join(R.dir, 'k3.json')), f'K of 2 counts: not frozen, rc {rc}')

subprocess.run(['rm', '-rf', R.dir])
print(f'test-margin-gate: {"OK" if failures == 0 else f"{failures} FAILED"}')
sys.exit(1 if failures else 0)
