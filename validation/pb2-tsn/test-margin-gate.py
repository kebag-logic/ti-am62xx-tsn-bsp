#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""margin-gate.py on windows made here: bank lines as milan-mediad -Z writes them (loop_prof.c prof_bank_line).

- the lines as the C code writes them: the C test's bank line (tests/test_loop_prof.c's "the line") read from that test
  and parsed field by field; the end line's and the lost stop window's formats read from src/rtc_poll.c;
- invalid windows refused, each by its own check, not by one that follows it: a handoff missed, a bank across two
  requests, a bank lost, a bank not whole, passes lost between banks, the diagnostics on, no stats, two runs, the window
  at stop not handed over, the subset off its count, no end line (the last bank lost, the copy cut short or taken before
  the stop), two end lines, an end line naming another bank, a bank after the end line, a bank line cut short;
- the gate's input: exactly 6 pairs, never 5 or 7, no file twice by its path or its bytes;
- the rate over 100 us (R2): unequal exposures, equal rates, both zero, zero at BASE against one, a significance that
  cannot change the verdict, an exposure of zero, integers where floats compare equal; the passes at 97.5 us or more
  reported, from 97.5 us and not 97.25;
- K and the per-PDU step: counts not consecutive, the 199/200 cutoff in one window, equal weights whatever each count's
  passes, the fitted intercept, too little common data, a pass, a fail, an unresolved interval;
- the tail by each pair's bounds: within, over, inside the bins, a definite straddle, a pair whose bins straddle the
  gate, no pass over 30 us, a pair with none; the max, the all-pass check; the gate end to end, its JSON strict;
- M0 (R4, section 4): K frozen with the anchors' fit; a paired replay of exactly K, each arm's residual and recovered
  fraction (over the anchors' D) with their intervals, (b) not needed (just over the budget too), needed, or
  inconclusive across the budget; stress sizes reported, never fitted; a size of K missing inconclusive; a fit that
  leaves a size out, or a difference off the anchors', invalid, and so are both steps off their anchors with their
  difference on it; fewer than 10 pairs, pairs without the same variants, no combined arm, a frozen K without its fit
  refused.
"""
import importlib.util
import json
import os
import re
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


def window_text(banks_groups, settings=SETTINGS, slow=60, extra=(), end=True, run=0):
    """a run's file: its settings line, its banks with a slow pass each (`run` makes each run's own), and its end
    line after the last"""
    lines, pass_end = [settings], 0
    for i, g in enumerate(banks_groups):
        pass_end += sum(c[3] for c in g)
        lines.append(bank(i + 1, g, slow=slow, pass_end=pass_end))
        lines.append(f'listener slow pass {run * 1000000 + pass_end} at gPTP 0.000000000: 61.0 us; did pdus 3')
    if end:
        lines.append(f'listener 10 s end: #{len(banks_groups)} to pass {pass_end}')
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
        open(os.path.join(self.dir, name), 'w').write(window_text(banks_groups, run=self.n, **kw))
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

# ---- the C lines, read from the C code and its test, parsed -----------------------------------------------------------
LINUX = os.path.join(HERE, '..', '..', 'milan-linux')


def c_string(text, start):
    """the C string literal, its adjacent pieces joined, that starts at text[start] (a quote); PRIu64 as llu"""
    out, i = '', start
    while True:
        m = re.compile(r'\s*"((?:[^"\\]|\\.)*)"|\s*(PRIu64)').match(text, i)
        if not m:
            return out
        out += m.group(1).encode().decode('unicode_escape') if m.group(1) is not None else 'llu'
        i = m.end()


lp = open(os.path.join(LINUX, 'tests', 'test_loop_prof.c'), encoding='utf-8').read()
at = lp.index('"listener 10 s #1: 4 passes')
C_LINE = c_string(lp, at)
m_ = mg.BANK.fullmatch(C_LINE)
check(m_ is not None, f'the C test\'s bank line, read from it, parses whole: {C_LINE[:60]}...')
b = mg.parse_bank(m_)
check(b['seq'] == 1 and b['passes'] == 4 and (b['o0'], b['o1'], b['o2']) == (1, 1, 1) and b['missed'] == 0 and
      b['requests'] == 1 and b['pass_end'] == 4 and b['max_phase'] == 300000 and b['hz'] == 200000000 and
      b['table'] == {0: (1, 60000, 3600000000), 3: (2, 5700, 16245000), 9: (1, 7000, 49000000)} and
      b['ring'] == {57: 2, 140: 1, 1023: 1} and b['subset'] == {140: 1, 1023: 1} and b['total'] == {63: 2, 184: 1, 1023: 1},
      'the C test\'s line, parsed field by field')
rp_c = open(os.path.join(LINUX, 'src', 'rtc_poll.c'), encoding='utf-8').read()
for what, rx, sample in (('the end line', mg.END, ('"%s 10 s end: #', 'listener', 7, 1234)),
                         ('the stop window lost', mg.STOP_LOST, ('"%s 10 s #%" PRIu64 ": the window', 'listener', 7, None))):
    fmt = c_string(rp_c, rp_c.index(sample[0]))
    line = fmt.replace('%s', sample[1], 1).replace('%llu', str(sample[2]), 1).replace('%llu', str(sample[3]), 1)
    check((rx.fullmatch(line) if sample[3] is not None else rx.match(line)) is not None and '%' not in line,
          f'{what} as rtc_poll.c writes it, parsed: {line}')

# ---- invalid windows ---------------------------------------------------------------------------------------------------
good = [linear(10, 2.6, [1, 2, 3])] * 2
lines_ = window_text(good).splitlines()
after_end = lines_[:3] + lines_[-1:] + lines_[3:-1]     # the end line, naming the last bank, before it
# each case refused for its own reason, not by a check that follows
cases = {
    'a handoff missed': (window_text(good).replace('handoffs missed 0;', 'handoffs missed 1 (the window is invalid);', 1),
                         '1 handoffs missed: the window is invalid'),
    'a bank across two requests': (window_text(good).replace('; requests 1;', '; requests 2 (no pass between them: the '
                                                              'window is longer);', 1), 'it spans 2 requests'),
    'a bank lost': (window_text(good).replace('listener 10 s #2:', 'listener 10 s #3:').replace(
        'listener 10 s end: #2 ', 'listener 10 s end: #3 '), 'bank #2 missing (#3 next)'),
    'a bank not whole': (window_text(good).replace('1750 passes, 1750 binned', '1750 passes, 1751 binned', 1),
                         '1750 passes, 1751 binned'),
    'the diagnostics on': (window_text(good, settings=SETTINGS.replace('diagnostics off (AVB_DIAGNOSTICS not 1)',
                                                                       'diagnostics on (AVB_DIAGNOSTICS=1)')),
                           'the diagnostics on'),
    'no stats': (window_text(good, settings=SETTINGS.split('; stats on')[0]), "the listener's stats not on"),
    'two runs': (window_text(good, extra=[SETTINGS]), '2 settings lines'),
    'the window at stop not handed over': (window_text(good, end=False, extra=[
        'listener 10 s #3: the window at stop not handed over (no pass in 20 ms): it is lost']),
        'bank #3, the window at stop, not handed over'),
    'no end line: the last bank lost, the copy cut short or taken before the stop': (window_text(good, end=False),
                                                                                    '0 end lines'),
    'two end lines': (window_text(good, extra=['listener 10 s end: #2 to pass 3500']), '2 end lines'),
    'an end line naming another bank': (window_text(good).replace('listener 10 s end: #2 to pass 3500',
                                                                  'listener 10 s end: #3 to pass 3500'),
                                        'the end line names #3 to pass 3500, the last bank is #2 to pass 3500'),
    'an end line naming another pass': (window_text(good).replace('listener 10 s end: #2 to pass 3500',
                                                                  'listener 10 s end: #2 to pass 3501'),
                                        'the end line names #2 to pass 3501'),
    'a bank after the end line': ('\n'.join(after_end) + '\n', 'and a bank follows it'),
    'a bank line cut short': ('\n'.join(l if not l.startswith('listener 10 s #2:') else l[:80] for l in lines_) + '\n',
                              'does not parse (cut short?)'),
    'passes lost between banks': (window_text(good).replace('; to pass 3500;', '; to pass 3501;').replace(
        'listener 10 s end: #2 to pass 3500', 'listener 10 s end: #2 to pass 3501'), '1750 passes, to pass 3501 after '
                                  'pass 1750: passes lost'),
}
for why, (text, reason) in cases.items():
    path = os.path.join(R.dir, 'bad.log')
    open(path, 'w').write(text)
    try:
        mg.window(path, 'listener')
        refused = ''
    except mg.Bad as e:
        refused = str(e)
    except Exception as e:      # a check missing lets the window on to fail elsewhere
        refused = f'not refused: {type(e).__name__} {e}'
    check(reason in refused, f'refused, {why}: {refused}')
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
check(mg.window(os.path.join(R.dir, R.window(good)), 'listener')['passes'] == 3500, 'a whole run: read')
gw = [linear(10, 2.6, [1, 2, 3], other=[(30000, 60000, 1, 20)])] * 2
m = R.pairs([gw] * 6, [gw] * 6)
rc, out = cli('gate', m)
check(rc == 0, f'the same banks both sides, 6 pairs: rc {rc}')
# exactly 6 pairs, each its own run
for n in (5, 7):
    rc, out = cli('gate', R.pairs([gw] * n, [gw] * n))
    check(rc == 3 and f'{n} pairs: the gate is pooled over exactly 6' in out, f'{n} pairs: refused, rc {rc}')
e = [(v, p, R.window(gw)) for p in range(1, 7) for v in ('BASE', 'FIX')]
rc, out = cli('gate', R.manifest(e[:-1] + [('FIX', 6, e[-3][2])]))
check(rc == 3 and 'again (by its path)' in out, f'6 pairs, one file in two: refused, rc {rc} {out.strip()[-80:]}')
twin = os.path.join(R.dir, 'twin.log')
open(twin, 'w').write(open(os.path.join(R.dir, e[-3][2])).read())
rc, out = cli('gate', R.manifest(e[:-1] + [('FIX', 6, 'twin.log')]))
check(rc == 3 and 'again (by its bytes)' in out, f'6 pairs, one run copied under another name: refused, rc {rc}')
rc, out = cli('gate', R.manifest(e))
check(rc == 0, f'6 independent pairs: rc {rc}')
bad = R.manifest([('BASE', 1, 'bad.log'), ('FIX', 1, R.window(good))] +
                 [(v, p, R.window(good)) for p in range(2, 7) for v in ('BASE', 'FIX')])
rc, out = cli('gate', bad)
check(rc == 3 and 'nothing decided' in out, f'the gate refuses an invalid window: rc {rc}, {out.strip()[-90:]}')


# ---- the rate over 100 us (R2) -------------------------------------------------------------------------------------------
def rate(base, cand, total=None):
    """base, cand: (over 100 us, passes) a pair, two pairs; total: each variant's total bins {bin: passes}, pair 1"""
    by = {}
    for v, (o, n) in (('BASE', base), ('CAND', cand)):
        for p in (1, 2):
            t = [0] * mg.BINS
            for i, c in ((total or {}).get(v, {}) if p == 1 else {}).items():
                t[i] = c
            by[(v, p)] = {'over': [o[p - 1], o[p - 1], 0], 'passes': n[p - 1], 'total': t}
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
# reported: the passes from 97.5 us on in total, the bin from 97.25 out, the open last bin in
r = rate(((0, 0), (250000, 250000)), ((0, 0), (250000, 250000)), total={'BASE': {389: 5, 390: 1}, 'CAND': {1023: 2}})
check(r['report_at_97_5_us_or_more'] == {'BASE': 1, 'CAND': 2}, f'passes at 97.5 us or more, 97.25 out: '
      f'{r["report_at_97_5_us_or_more"]}')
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
m = R.pairs([[linear(10, 2.6, [1, 2])]] * 6, [[linear(10, 2.6, [1, 2])]] * 6)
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
check(r['verdict'] == 'unresolved' and r['pair_differences_us'] == [[0.75, 1.25], [3.75, 4.25]],
      f'pairs straddling 2.5 us, by their bounds: {r["verdict"]} {r["pair_differences_us"]}')


def tail6(cand6):
    """6 pairs, 1000 passes at 40 us of ring over 30 us at BASE and at 5 candidates; the sixth candidate's groups"""
    w = [(40000, 60000, 1, 1000), (5000, 20000, 0, 100)]
    m = R.pairs([[w]] * 6, [[w]] * 5 + [[cand6 + [(5000, 20000, 0, 100)]]])
    cand, ps, by = mg.load(m)
    return mg.tail_leg(cand, ps, by)


r = tail6([(40000, 60000, 1, 980), (42700, 60000, 1, 20)])
check(r['verdict'] == 'unresolved' and r['candidate_bin_us'] == (40.0, 40.25) and
      r['pair_differences_us'][5] == [2.25, 2.75],
      f'the pooled p99 40 both sides, a pair at +2.70: its bins straddle 2.5 us, unresolved: {r["verdict"]} '
      f'{r["pair_differences_us"][5]}')
r = tail6([(40000, 60000, 1, 1000)])
check(r['verdict'] == 'pass', f'the same, every pair at 0: {r["verdict"]}')
quiet = [(20000, 25000, 1, 1000), (5000, 20000, 0, 100)]
m = R.pairs([[quiet]] * 2, [[quiet]] * 2)
cand, ps, by = mg.load(m)
r = mg.tail_leg(cand, ps, by)
check(r['verdict'] == 'unresolved' and r['BASE_bin_us'] is None and r['pair_differences_us'] == [None, None],
      f'no pass over 30 us on either side: no quantile, not decided: {r["verdict"]}')
check(mg.within(None, None, mg.TAIL_GATE_US) == 'unresolved' and mg.within(None, (40.0, 40.25), mg.TAIL_GATE_US) ==
      'ambiguous', 'a quantile with no pass: not decided, by the pools or by a pair')
r = tail6([])
check(r['verdict'] == 'unresolved' and r['candidate_bin_us'] == (40.0, 40.25) and r['pair_differences_us'][5] is None,
      f'the pools pass, one pair\'s candidate with no pass over 30 us: that pair not decided, unresolved: '
      f'{r["verdict"]} {r["pair_differences_us"]}')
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
rc, out = cli('gate', m, '--json', os.path.join(R.dir, 'over.json'))
check(rc == 1 and 'rate over 100 us: fail' in out, f'the gate, passes over 100 us at the candidate only: rc {rc}')


def strict(text):
    def no(c):
        raise ValueError(f'not JSON: {c}')
    return json.loads(text, parse_constant=no)


try:
    rep_ = strict(open(os.path.join(R.dir, 'over.json')).read())
    rate_ = [l for l in rep_['legs'] if l['leg'] == 'rate over 100 us'][0]
    ok = rate_['report_only_ratio'] == 'unbounded' and rate_['report_at_97_5_us_or_more'] == {'BASE': 0, 'CAND': 6}
except ValueError as e:
    ok, rate_ = False, str(e)
check(ok, f'the JSON strict, the ratio over a zero at BASE "unbounded", the passes at 97.5 us or more reported: '
      f'{str(rate_)[:120]}')

# ---- M0's K (R4) -----------------------------------------------------------------------------------------------------
anchors = R.pairs([[linear(10, 2.6, [1, 3, 5, 7])]] * 6, [[linear(10, 5.2, [1, 3, 5, 7])]] * 6)
frozen = os.path.join(R.dir, 'k.json')
rc, out = cli('freeze', anchors, frozen)
fz = json.load(open(frozen)) if rc == 0 else {}
check(rc == 0 and fz['K'] == [1, 3, 5, 7] and fz['weights'] == 'equal' and fz['intercept'] == 'fitted' and
      abs(fz['difference_us'] - 2.6) < 1e-3 and len(fz['anchors']) == 12 and all(len(a['sha256']) == 64
                                                                                 for a in fz['anchors']),
      f'frozen: K {fz.get("K")}, the anchors\' difference {fz.get("difference_us")}')


def results(pairs, combined='ALL'):
    """M0's paired results: each pair {variant: {k: mean us}}, 1000 replays a size, no spread within"""
    path = os.path.join(R.dir, f'r{len(os.listdir(R.dir))}.json')
    to = lambda d: {str(k): {'n': 1000, 'sum_ns': round(v * 1000 * 1000), 'sq_ns2': round(1000 * (v * 1000) ** 2)}
                    for k, v in d.items()}
    json.dump({'combined': combined, 'pairs': [{v: to(d) for v, d in p.items()} for p in pairs]}, open(path, 'w'))
    return path


lin = lambda c, s_, ks: {k: c + s_ * k for k in ks}
K4 = [1, 3, 5, 7]
# 10 pairs; the combined arm at 2.75 us a PDU, 2.70 to 2.80 over the pairs: residual 0.15, recovered about 0.94 of
# 2.6, the budget (2.6 - 0.31) / 2.6 = 0.881
spread = [-0.05, 0.05, -0.03, 0.03, 0.0, -0.01, 0.01, 0.02, -0.02, 0.0]
ten = lambda arm, base=2.6, fix=5.2: [{'BASE': lin(3, base, K4), 'FIX': lin(3, fix, K4), 'F1': lin(3, 4.0, K4),
                                       'ALL': lin(3, arm + d, K4)} for d in spread]
rc, out = cli('replay', frozen, results(ten(2.75)), '--json', os.path.join(R.dir, 'rp.json'))
rp = strict(open(os.path.join(R.dir, 'rp.json')).read()) if rc == 0 else {}
a_ = rp.get('arms', {}).get('ALL', {})
check(rc == 0 and rp['verdict'] == '(b) not needed' and abs(rp['budget_fraction'] - 2.29 / 2.6) < 1e-3 and
      abs(a_['residual_us'] - 0.15) < 1e-3 and a_['residual_interval_us'][0] < 0.15 < a_['residual_interval_us'][1] and
      abs(a_['recovered_fraction'] - 2.45 / 2.6) < 1e-3 and a_['recovered_interval'][0] >= rp['budget_fraction'] and
      abs(rp['arms']['F1']['recovered_fraction'] - 1.2 / 2.6) < 1e-3,
      f'M0 decides: the combined arm recovers {a_.get("recovered_interval")} of the loss, the budget '
      f'{rp.get("budget_fraction")}: (b) not needed, rc {rc}')
rc, out = cli('replay', frozen, results(ten(4.0)))
check(rc == 0 and '(b) needed' in out and 'not needed' not in out, f'the combined arm at 4.0: (b) needed, rc {rc}')
wide = [{'BASE': lin(3, 2.6, K4), 'FIX': lin(3, 5.2, K4), 'ALL': lin(3, 2.91 + 3 * d, K4)} for d in spread]
rc, out = cli('replay', frozen, results(wide))
check(rc == 2 and 'inconclusive' in out and 'spans the budget' in out, f'the interval across the budget: rc {rc} '
      f'{out.strip()}')
# a fit that leaves out a size of K: FIX's at 7 3 us longer, its slope 5.65, within 15 % of 5.2, its difference 3.05
# from 2.60 not
odd = [{'BASE': lin(3, 2.6, K4), 'FIX': {**lin(3, 5.2, K4), 7: 3 + 5.2 * 7 + 3}, 'ALL': lin(3, 2.75, K4)}] * 10
rc, out = cli('replay', frozen, results(odd), '--json', os.path.join(R.dir, 'odd.json'))
od = strict(open(os.path.join(R.dir, 'odd.json')).read())
check(rc == 1 and od['verdict'] == 'invalid' and abs(od['slope_us']['BASE'] - 2.6) < 1e-6 and
      abs(od['slope_us']['FIX'] - 5.65) < 1e-6 and abs(od['difference_us'] - 3.05) < 1e-6 and 'arms' not in od,
      f'FIX 3 us longer at 7: slopes {od["slope_us"]["BASE"]:.3f} and {od["slope_us"]["FIX"]:.3f}, difference '
      f'{od["difference_us"]:.3f}: invalid, nothing decided, rc {rc}')
stress = [dict(p, FIX={**p['FIX'], 2: 500.0, 9: 0.0}) for p in ten(2.75)]
rc, out = cli('replay', frozen, results(stress), '--json', os.path.join(R.dir, 'st.json'))
st = strict(open(os.path.join(R.dir, 'st.json')).read())
check(rc == 0 and abs(st['slope_us']['FIX'] - 5.2) < 1e-6 and sorted(map(int, st['stress']['FIX'])) == [2, 9],
      f'stress sizes 2 and 9 reported, not fitted: FIX {st["slope_us"]["FIX"]}')
gap = ten(2.75)
gap[4] = dict(gap[4], BASE=lin(3, 2.6, [1, 3, 7, 2]))
rc, out = cli('replay', frozen, results(gap))
check(rc == 2 and 'inconclusive' in out and 'pair 5' in out and '[5]' in out,
      f'size 5 of K missing at BASE in one pair: rc {rc} {out.strip()}')
# just over the budget: the combined arm at 2.85, recovered 0.904 of 2.6, its interval's low end 0.896 over 0.881
rc, out = cli('replay', frozen, results(ten(2.85)), '--json', os.path.join(R.dir, 'edge.json'))
eg = strict(open(os.path.join(R.dir, 'edge.json')).read()) if rc == 0 else {}
lo_ = eg.get('arms', {}).get('ALL', {}).get('recovered_interval', [0])[0]
check(rc == 0 and eg['verdict'] == '(b) not needed' and eg['budget_fraction'] <= lo_ < eg['budget_fraction'] + 0.02,
      f'the low end {lo_:.4f} just over the budget {eg.get("budget_fraction", 0):.4f}: (b) not needed, rc {rc}')
# the fraction over the anchors' D, not the replay's own difference: FIX at 5.0, its difference 2.4 within 15 % of 2.6
rc, out = cli('replay', frozen, results(ten(2.75, fix=5.0)), '--json', os.path.join(R.dir, 'd.json'))
dd = strict(open(os.path.join(R.dir, 'd.json')).read()) if rc in (0, 2) else {}
check(rc in (0, 2) and abs(dd['difference_us'] - 2.4) < 1e-6 and
      abs(dd['arms']['ALL']['recovered_fraction'] - 2.25 / 2.6) < 1e-6,
      f'FIX 5.0: recovered {dd.get("arms", {}).get("ALL", {}).get("recovered_fraction")}, (5.0 - 2.75) / 2.6, rc {rc}')
# both steps off their anchors by 0.9, their difference still 2.6: invalid
rc, out = cli('replay', frozen, results(ten(2.75, base=3.5, fix=6.1)))
check(rc == 1 and 'invalid' in out, f'BASE 3.5 and FIX 6.1 against 2.6 and 5.2, the difference 2.6: rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75, fix=6.0)))
check(rc == 1 and 'invalid' in out, f'FIX\'s step 6.0 against the anchors\' 5.2: rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75)[:9]))
check(rc == 3 and '9 pairs: M0 takes 10 or more' in out, f'9 pairs: refused, rc {rc}')
uneven_ = ten(2.75)
del uneven_[3]['F1']
rc, out = cli('replay', frozen, results(uneven_))
check(rc == 3 and 'the same variants' in out, f'a pair without one arm: refused, rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75), combined='F1+F2'))
check(rc == 3 and 'the combined arm' in out, f'no combined arm: refused, rc {rc}')
fz2 = dict(fz, weights='by passes')
json.dump(fz2, open(os.path.join(R.dir, 'k2.json'), 'w'))
rc, out = cli('replay', os.path.join(R.dir, 'k2.json'), results(ten(2.75)))
check(rc == 3, f'a frozen K weighted by passes: refused, rc {rc}')
rc, out = cli('freeze', R.pairs([[linear(10, 2.6, [1, 2])]] * 2, [[linear(10, 5.2, [1, 2])]] * 2),
              os.path.join(R.dir, 'k3.json'))
check(rc == 2 and not os.path.exists(os.path.join(R.dir, 'k3.json')), f'K of 2 counts: not frozen, rc {rc}')

subprocess.run(['rm', '-rf', R.dir])
print(f'test-margin-gate: {"OK" if failures == 0 else f"{failures} FAILED"}')
sys.exit(1 if failures else 0)
