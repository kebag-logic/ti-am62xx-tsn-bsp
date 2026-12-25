#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""margin-gate.py on windows made here: bank lines as milan-mediad -Z writes them (loop_prof.c prof_bank_line).

- the lines as the C code writes them: the C test's bank line (tests/test_loop_prof.c's "the line") read from that test
  and parsed field by field; the end line's format read from src/rtc_poll.c;
- invalid windows refused, each by its own check, not by one that follows it: a handoff missed, a bank across two
  requests, a bank lost, a bank not whole, passes lost between banks, the diagnostics on, no stats, two runs, the subset
  off its count, no end line (the last bank lost, the copy cut short or taken before the stop), two end lines, an end
  line naming another bank or pass, one not signed (an older logger's), edited (its crc32 as it was), of another run
  or without the report's late PDUs, a bank after the end line, a bank line cut short;
- each bank's sections: the C test's line read whole in a run; a total of 30.00 us out of the subset and 30.10 in; the
  tail's subset missing, twice, short of the total's passes over 30 us or over them, a bin over its ring bin; each max
  off its top bin; the total, the ring or the table missing or twice; its records, drops or late PDUs missing; a bin
  or a count twice; the six pairs of a reviewer's, FIX's tail missing, twice or short in bank 2, refused by the gate
  and the freeze;
- the gate's input: exactly 6 pairs, never 5 or 7, no file twice by its path or its bytes, no pair twice, a pair a
  whole number;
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
  refused; FIX_overlap, the arms' own FIX: missing refused, off its anchor invalid, at 4.9 against the disjoint 5.2
  what the arm recovers and (b) needed; the combined arm named as a FIX or BASE refused; a size twice (as "07", or the
  same member twice), a size not whole, without one of its numbers or with one more, NaN, a pair twice, one pair ten
  times, FIX copied as FIX_overlap: refused; the t quantile for any count, against the table and at 31 degrees of
  freedom; 32 pairs inconclusive on their own interval, not 1.96's;
- the records (the listener's late PDUs): the C test's rebind record and bank line read, signed as rtc_poll.c signs
  them; refused: a record not signed, edited (its crc32 as it was), of another run, in the other ring, lost, twice or
  out of its order, after the end line, with no late PDU, its late PDUs off their inputs', a kept pass slow or a slow
  one not; a bank whose records by kind, or late PDUs by input recorded, are not its records', whose late PDUs counted
  are not those recorded and dropped, or with a record dropped; a reviewer's six pairs whose last kept record is lost,
  twice, edited or cut, and another's run with a record deleted, twice, relabelled or cut away at its end, refused by
  the gate and the freeze; against the end line (#179 R3, a reviewer's B1, B2, M1, M2): a record after the last bank's
  last pass; the last kept record deleted with its bank and its late PDUs edited to match, signed again, off the
  rings' totals; the report's late PDUs of two inputs swapped, or one short (a report not at the end), off the records';
  two records of one timed pass, a ring's timed passes out of their order, a record's late PDUs under one input's or
  over its PDUs; the work after the last bank's last pass, the last bank's, read;
- each run given as an argument, as the logger wrote it (milan-linux: make check-prof-log-run): read whole; without
  its end line, without its last bank or cut short in it, its last record lost, one twice or relabelled: refused.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import zlib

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


# a bank line as the logger signs it, the test's own reading of rtc_poll.c bank_signed (its formats checked below)
SIGNED = re.compile(r'(?P<body>(?P<bank>.*); run (?P<run>\S*); bins (?P<bins>\d+)); crc32 (?P<crc>[0-9a-f]{8})')


def run_id(n):
    """run n's id, as the logger writes it: <boot id>/<64 bits in hex>"""
    return f'0123abcd-0000-4000-8000-{n:012x}/{n:016x}'


def signed(line, run, bins):
    """a bank's line signed as the logger signs it (rtc_poll.c bank_signed)"""
    body = f'{line}; run {run}; bins {bins}'
    return f'{body}; crc32 {zlib.crc32(body.encode()):08x}'


def edit_bank(line, f, sign=True):
    """a signed bank line with its bank part edited by f: signed again (as a logger writing that bank would), or
    with its old crc32 (an edit of the file)"""
    m = SIGNED.fullmatch(line)
    if not sign:
        return f'{f(m.group("bank"))}; run {m.group("run")}; bins {m.group("bins")}; crc32 {m.group("crc")}'
    return signed(f(m.group('bank')), m.group('run'), m.group('bins'))


def resign(text):
    """each bank line and end line of text signed again as it now reads, its run and bins as they are"""
    out = []
    for l in text.split('\n'):
        m, e = SIGNED.fullmatch(l), mg.END.fullmatch(l)
        out.append(signed(m.group('bank'), m.group('run'), m.group('bins')) if m else end_signed(e.group('body')) if e
                   else l)
    return '\n'.join(out)


def end_signed(body):
    """an end line signed as the logger signs it (rtc_poll.c end_signed)"""
    return f'{body}; crc32 {zlib.crc32(body.encode()):08x}'


def end_line(seq, pass_end, slow, kept=0, late=None, run=run_id(0), teardown=None):
    """the run's end line: its last graded bank, the teardown's (teardown: (seq, pass_end), by default the next bank
    with no pass), each ring's records, the report's late PDUs by input (none by default), signed"""
    t_seq, t_pass = (seq + 1, pass_end) if teardown is None else teardown
    return end_signed(f'listener 10 s end: #{seq} to pass {pass_end}; teardown #{t_seq} to pass {t_pass}; records slow '
                      f'{slow}, kept {kept}; late by input {by_text([0] * 8 if late is None else late)}; run {run}')


ZERO = [0] * 8


def by_text(v):
    return ','.join(map(str, v))


def tail_of(recs=(0, 0, 0, 0), dropped=(0, 0, 0, 0), counted=ZERO, recorded=ZERO, lost=ZERO):
    """a bank's records by kind, those dropped, its late PDUs by input (loop_prof.c prof_bank_line)"""
    return (f'; records slow {recs[0]}, kept {recs[1]}, rebind {recs[2]}, untimed {recs[3]}; '
            f'dropped slow {dropped[0]}, kept {dropped[1]}, rebind {dropped[2]}, untimed {dropped[3]}; '
            f'late by input counted {by_text(counted)}, recorded {by_text(recorded)}, dropped {by_text(lost)}')


def rec_signed(line, run, ring, n):
    """a record's line signed as the logger signs it (rtc_poll.c rec_write)"""
    body = f'{line}; run {run}; {ring} rec {n}'
    return f'{body}; crc32 {zlib.crc32(body.encode()):08x}'


def rec(kind, pass_, n, run=run_id(0), by=ZERO, late=None, us=None, pdus=None, wby=None, event=1, inputs=(7,),
        writes=None):
    """a record: a slow or kept pass `pass_` of `us` us, or the work outside a pass after pass `pass_` (a rebind:
    number `event`, of `inputs`), its late PDUs by input `by` (late: the PDUs, their sum by default) and its writes by
    input `wby` (by default `by`'s; writes: their sum by default), signed as number n of its ring; pdus: its PDUs, said
    as the listener says them, from the ring and from the packet socket (by default only from the ring, at least 1)"""
    late = sum(by) if late is None else late
    wby = by if wby is None else wby
    writes = sum(wby) if writes is None else writes
    did = (f'; did pdus {max(late, 1)}, late {late}' if pdus is None else f'; did pdus {pdus}, other 0, sock 0, late '
           f'{late}') + f', writes {writes}; late by input {by_text(by)}; writes by input {by_text(wby)}'
    if kind in ('slow', 'kept'):
        us = (61.0 if kind == 'slow' else 3.0) if us is None else us
        head = f'listener {kind} pass {pass_} at gPTP 0.000000000: {us:.1f} us = late 0.0 + ring {us:.1f}'
    elif kind == 'rebind':
        head = f'listener rebind #{event} of inputs {by_text(inputs)} after pass {pass_} at gPTP 1.000000000'
    else:
        head = f'listener {kind} after pass {pass_} at gPTP 1.000000000'
    return rec_signed(head + did, run, 'slow' if kind == 'slow' else 'kept', n)


def bank(seq, groups, slow=60, missed=0, requests=1, pass_end=0, run=run_id(0), tail=None, teardown=False, hz=HZ):
    """a bank's line from groups of passes: (ring ns, total ns, PDUs, count), its records and late PDUs (tail_of's,
    none by default), signed for run; the teardown's, marked so; its counter's rate hz"""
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
    line = (f'listener 10 s {"teardown " if teardown else ""}#{seq}: {n} passes, {n} binned; over {slow} us '
            f'{over[0]}, 100 us {over[1]}, 150 us {over[2]}; handoffs missed {missed}'
            f'{" (the window is invalid)" if missed else ""}; requests {requests}'
            f'{" (no pass between them: the window is longer)" if requests > 1 else ""}; to pass {pass_end}; max '
            f'total {mx(g[1] for g in groups)} ns, ring {mx(g[0] for g in groups)} ns, ring over 30 us '
            f'{mx(g[0] for g in groups if g[1] > 30000)} ns; total us{bins_text(total)}; ring us{bins_text(ring)}; '
            f'ring over 30 us, us{bins_text(subset)}; ring by pdus, ticks at {hz} Hz:{t}')
    return signed(line + (tail_of() if tail is None else tail), run, 2 * n + sum(subset.values()))


def window_text(banks_groups, settings=SETTINGS, slow=60, extra=(), end=True, run=0, down=()):
    """run `run`'s file: its settings line with the run's id, its banks with a slow pass each (its last pass, signed,
    number i), the teardown's after them (down: its groups, none by default), and its end line after it"""
    lines, pass_end = [f'{settings}; run {run_id(run)}'], 0
    for i, g in enumerate(banks_groups):
        pass_end += sum(c[3] for c in g)
        lines.append(bank(i + 1, g, slow=slow, pass_end=pass_end, run=run_id(run), tail=tail_of(recs=(1, 0, 0, 0))))
        lines.append(rec('slow', pass_end, i, run=run_id(run), us=max(61.0, slow + 1.0)))
    graded = pass_end
    pass_end += sum(c[3] for c in down)
    lines.append(bank(len(banks_groups) + 1, list(down), slow=slow, pass_end=pass_end, run=run_id(run), teardown=True))
    if end:
        lines.append(end_line(len(banks_groups), graded, len(banks_groups), run=run_id(run),
                              teardown=(len(banks_groups) + 1, pass_end)))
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
    """the C string literal, its adjacent pieces joined, that starts at text[start] (a quote); PRIu64 as llu, PRIx32
    as x, PRIu32 as u"""
    out, i = '', start
    while True:
        m = re.compile(r'\s*"((?:[^"\\]|\\.)*)"|\s*(PRIu64|PRIx32|PRIu32)').match(text, i)
        if not m:
            return out
        out += m.group(1).encode().decode('unicode_escape') if m.group(1) is not None else \
            {'PRIu64': 'llu', 'PRIx32': 'x', 'PRIu32': 'u'}[m.group(2)]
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
      b['ring'] == {57: 2, 140: 1, 1023: 1} and b['subset'] == {140: 1, 1023: 1} and
      b['total'] == {63: 2, 184: 1, 1023: 1} and b['records'] == {'slow': 1, 'kept': 0, 'rebind': 0, 'untimed': 0} and
      b['dropped'] == dict.fromkeys(('slow', 'kept', 'rebind', 'untimed'), 0) and b['late'] == [ZERO, ZERO, ZERO],
      'the C test\'s line, parsed field by field')
check(C_LINE.endswith(tail_of(recs=(1, 0, 0, 0))), 'the records and late PDUs as the C test writes them, as the test '
      'builds them')
rp_c = open(os.path.join(LINUX, 'src', 'rtc_poll.c'), encoding='utf-8').read()
# a record's line: the C test's rebind record, signed as rtc_poll.c signs it, read
C_REC = c_string(lp, lp.index('"listener rebind #1 of inputs 2 after pass 9 at gPTP'))
rec_fmt = c_string(rp_c, rp_c.index('"; run %s; %s rec %"'))
check(rec_fmt == '; run %s; %s rec %u' and mg.REC_SIGNED.fullmatch(
    'x' + rec_fmt.replace('%s', run_id(1), 1).replace('%s', 'kept', 1).replace('%u', '3') + '; crc32 0a1b2c3d'),
    f'the record\'s signature as rtc_poll.c writes it, read: {rec_fmt!r}')
r_ = mg.record('C', 'listener', run_id(0), 0, rec_signed(C_REC, run_id(0), 'kept', 4))
check(r_['kind'] == 'rebind' and r_['pass'] == 9 and r_['ring'] == 'kept' and r_['n'] == 4 and r_['late'] == 1 and
      r_['by'] == [0, 1, 0, 0, 0, 0, 0, 0] and r_['event'] == 1 and r_['inputs'] == [2] and r_['writes'] == 1 and
      r_['wby'] == [0, 1, 0, 0, 0, 0, 0, 0], f'the C test\'s rebind record, signed, read: {C_REC}')
C_REB2 = c_string(lp, lp.index('"listener rebind #2 of inputs 0,3 after pass 9'))
r_ = mg.record('C', 'listener', run_id(0), 0, rec_signed(C_REB2, run_id(0), 'kept', 5))
check(r_['event'] == 2 and r_['inputs'] == [0, 3] and r_['late'] == 0 and r_['wby'] == ZERO,
      f'the C test\'s rebind with no late PDU, of two inputs, read: {C_REB2}')
C_TD = c_string(lp, lp.index('"listener 10 s teardown #7: 1 passes, '))
check(C_TD == 'listener 10 s teardown #7: 1 passes, ' and mg.BANK.match(
    C_TD + '1 binned; over 60 us 0, 100 us 0, 150 us 0; handoffs missed 0; requests 1; to pass 9; max total 1 ns; '
    'x').group('teardown') == 'teardown ',
      f'the C test\'s teardown bank, its head read: {C_TD}')
sig = [c_string(rp_c, rp_c.index(f)) for f in ('"; run %s; bins %"', '"; crc32 %08"')]
check(sig == ['; run %s; bins %llu', '; crc32 %08x'] and
      SIGNED.fullmatch('x' + sig[0].replace('%s', run_id(1)).replace('%llu', '7') + '; crc32 0a1b2c3d'),
      f'the signature as rtc_poll.c writes it, read: {sig}')
# the end line: its head, the late PDUs by input, the run's id and the signature, as rtc_poll.c end_signed writes them
es = rp_c[rp_c.index('static size_t end_signed('):]
es = es[:es.index('\n}\n')]
end_fmt = [c_string(es, es.index(f)) for f in ('"%s 10 s end: #', '"%s%" PRIu64', '"; late by input "', '"; run %s"',
                                               '"; crc32 %08"')]
end_body = (end_fmt[0].replace('%s', 'listener', 1).replace('%llu', '7', 1).replace('%llu', '1234', 1)
            .replace('%llu', '8', 1).replace('%llu', '1240', 1).replace('%u', '3', 1).replace('%u', '2', 1) +
            ''.join(end_fmt[1].replace('%s', end_fmt[2] if k == 0 else ',').replace('%llu', str(k)) for k in range(8)) +
            end_fmt[3].replace('%s', run_id(1)))
end_ = mg.END.fullmatch(end_body + end_fmt[4].replace('%08x', '0a1b2c3d'))
check(end_fmt[1:] == ['%s%llu', '; late by input ', '; run %s', '; crc32 %08x'] and end_ is not None and
      '%' not in end_body and end_.group('body') == end_body and end_.group('late') == '0,1,2,3,4,5,6,7' and
      (end_.group('seq'), end_.group('pass_end'), end_.group('t_seq'), end_.group('t_pass_end')) ==
      ('7', '1234', '8', '1240') and
      (end_.group('slow'), end_.group('kept'), end_.group('run')) == ('3', '2', run_id(1)),
      f'the end line as rtc_poll.c writes it, parsed: {end_body}')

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
        'listener 10 s teardown #3:', 'listener 10 s teardown #4:').replace(
        'listener 10 s end: #2 to pass 3500; teardown #3 ', 'listener 10 s end: #3 to pass 3500; teardown #4 '),
                    'bank #2 missing (#3 next)'),
    'a bank not whole': (window_text(good).replace('1750 passes, 1750 binned', '1750 passes, 1751 binned', 1),
                         '1750 passes, 1751 binned'),
    'the diagnostics on': (window_text(good, settings=SETTINGS.replace('diagnostics off (AVB_DIAGNOSTICS not 1)',
                                                                       'diagnostics on (AVB_DIAGNOSTICS=1)')),
                           'the diagnostics on'),
    'no stats': (window_text(good, settings=SETTINGS.split('; stats on')[0]), "the listener's stats not on"),
    'two runs': (window_text(good, extra=[SETTINGS]), '2 settings lines'),
    'an end line not signed, an older logger\'s': (window_text(good, end=False, extra=[
        'listener 10 s end: #2 to pass 3500']), 'end line not signed'),
    'the end line of another run': (window_text(good, end=False, extra=[end_line(2, 3500, 2, run=run_id(9))]),
                                    f'the end line of run {run_id(9)}, not the window\'s'),
    'the end line without the report\'s late PDUs': (window_text(good).replace(f'; late by input {by_text(ZERO)}; run ',
                                                                               '; run '), 'without the report\'s late'),
    'no end line: the last bank lost, the copy cut short or taken before the stop': (window_text(good, end=False),
                                                                                    '0 end lines'),
    'two end lines': (window_text(good, extra=[end_line(2, 3500, 2)]), '2 end lines'),
    'an end line naming another bank': (window_text(good).replace('listener 10 s end: #2 to pass 3500',
                                                                  'listener 10 s end: #3 to pass 3500'),
                                        'the end line names #3 to pass 3500, teardown #3 to pass 3500; the last graded '
                                        'bank is #2 to pass 3500'),
    'an end line naming another teardown': (window_text(good).replace('; teardown #3 to pass 3500;',
                                                                      '; teardown #3 to pass 3600;'),
                                            'teardown #3 to pass 3600; the last graded bank is #2 to pass 3500, the '
                                            'teardown #3 to pass 3500'),
    'no teardown bank, the end line naming the last one': (
        '\n'.join(l for l in window_text(good).splitlines() if not l.startswith('listener 10 s teardown')) + '\n',
        '0 teardown banks, 2 graded'),
    'the teardown relabelled graded': (window_text(good).replace('listener 10 s teardown #3:', 'listener 10 s #3:'),
                                       '0 teardown banks, 3 graded'),
    'a graded bank after the teardown': (window_text(good).replace('listener 10 s #2:', 'listener 10 s teardown #2:')
                                         .replace('listener 10 s teardown #3:', 'listener 10 s #3:'),
                                         '1 teardown banks, 2 graded, a bank after the teardown'),
    'two teardowns': (window_text(good).replace('listener 10 s #2:', 'listener 10 s teardown #2:'),
                      '2 teardown banks, 1 graded'),
    'an end line naming another pass': (window_text(good).replace('listener 10 s end: #2 to pass 3500',
                                                                  'listener 10 s end: #2 to pass 3501'),
                                        'the end line names #2 to pass 3501'),
    'a bank after the end line': ('\n'.join(after_end) + '\n', 'and a bank follows it'),
    'a bank line cut short': ('\n'.join(l if not l.startswith('listener 10 s #2:') else l[:80] for l in lines_) + '\n',
                              'does not parse (cut short?)'),
    'passes lost between banks': (window_text(good).replace('; to pass 3500;', '; to pass 3501;', 1).replace(
        'listener 10 s end: #2 to pass 3500', 'listener 10 s end: #2 to pass 3501'), '1750 passes, to pass 3501 after '
                                  'pass 1750: passes lost'),
}
for why, (text, reason) in cases.items():
    path = os.path.join(R.dir, 'bad.log')
    open(path, 'w').write(resign(text))
    check(text != window_text(good), f'{why}: an edit')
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
at30 = window_text(good30, slow=30, settings=SETTINGS.replace('over 60 us', 'over 30 us'))
open(path, 'w').write(resign(at30.replace('over 30 us 5,', 'over 30 us 4,', 1)))
try:
    mg.window(path, 'listener')
    refused = ''
except mg.Bad as e:
    refused = str(e)
check('by the ring over 30 us' in refused, f'refused, the subset off its count at 30 us: {refused}')
# the end line edited, its crc32 as it was
open(path, 'w').write(window_text(good).replace('; records slow 2, kept 0;', '; records slow 2, kept 1;'))
try:
    mg.window(path, 'listener')
    refused = ''
except mg.Bad as e:
    refused = str(e)
check('the end line\'s crc32' in refused, f'refused, the end line edited, its crc32 as it was: {refused}')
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
rc, out = cli('gate', R.manifest(e + [('BASE', 1, R.window(gw))]))
check(rc == 3 and 'two windows of BASE in pair 1' in out, f'two windows of BASE in pair 1: refused, rc {rc}')
rc, out = cli('gate', R.manifest(e[:-1] + [('FIX', '6', e[-1][2])]))
check(rc == 3 and 'pair' in out and 'a whole number' in out, f'a pair given as "6": refused, rc {rc}')


# ---- each bank's sections, each once and each against the others -------------------------------------------------
def refusal(text):
    path = os.path.join(R.dir, 'bad.log')
    open(path, 'w').write(text)
    try:
        mg.window(path, 'listener')
        return ''
    except mg.Bad as e:
        return str(e)
    except Exception as e:
        return f'not refused: {type(e).__name__} {e}'


check(refusal(f'{SETTINGS}; run {run_id(0)}\n{signed(C_LINE, run_id(0), 10)}\n{rec("slow", 4, 0, us=601.5)}\n'
              f'{bank(2, [], pass_end=4, teardown=True, hz=200000000)}\n{end_line(1, 4, 1)}\n') == '',
      'the C test\'s bank line, its slow pass, a teardown and its end line, in a run: read whole')
# the passes with a total of exactly 30 us are in the 30.00 bin and not over 30 us, those of 30.1 us in both
edge = [[(5000, 20000, 0, 100), (20000, 30000, 1, 5), (21000, 30100, 1, 7)]]
check(refusal(window_text(edge)) == '' and mg.window(os.path.join(R.dir, 'bad.log'), 'listener')['subset'][84] == 7,
      'totals of 30.00 and 30.10 us, one bin: 7 over 30 us, read')
two = window_text([[(5000, 20000, 0, 100), (40000, 55000, 1, 980)], [(5000, 20000, 0, 100), (50000, 55000, 1, 20)]])
bank2 = [l for l in two.splitlines() if l.startswith('listener 10 s #2:')][0]
# a reviewer's edits of bank 2's tail histogram, its 20 passes at 50 us of ring: missing, twice, short of them
tail_edits = {'missing': (lambda l: l.replace('; ring over 30 us, us 50.00:20', ''),
                          'the tail histogram (ring over 30 us) missing'),
              'extra': (lambda l: l + '; ring over 30 us, us 40.00:20', 'the tail histogram (ring over 30 us) twice'),
              'lostbin': (lambda l: l.replace('us, us 50.00:20', 'us, us 50.00:1'),
                          '1 by the ring over 30 us, 20 to 20 by their total')}
in2 = lambda f: two.replace(bank2, edit_bank(bank2, f))
edits = {
    'its tail histogram missing': (in2(tail_edits['missing'][0]), tail_edits['missing'][1]),
    'its tail histogram twice': (in2(tail_edits['extra'][0]), tail_edits['extra'][1]),
    'its tail histogram short': (in2(tail_edits['lostbin'][0]), tail_edits['lostbin'][1]),
    'its tail histogram long': (in2(lambda l: l.replace('us, us 50.00:20', 'us, us 40.00:1 50.00:20')),
                                '21 by the ring over 30 us, 20 to 20 by their total'),
    'a tail bin over its ring bin': (in2(lambda l: l.replace('us, us 50.00:20', 'us, us 50.25:20')),
                                     'over 30 us at 50.25 us: 20, by the ring 0'),
    'the tail\'s max off its top bin': (in2(lambda l: l.replace('over 30 us 50000 ns', 'over 30 us 60000 ns')),
                                        'the ring over 30 us\'s max 60000 ns, its top bin 50.00 us'),
    'the ring\'s max off its top bin': (in2(lambda l: l.replace(', ring 50000 ns,', ', ring 49000 ns,')),
                                        'the ring\'s max 49000 ns, its top bin 50.00 us'),
    'the total\'s max off its top bin': (in2(lambda l: l.replace('max total 55000 ns', 'max total 80000 ns')),
                                         'the total\'s max 80000 ns, its top bin 55.00 us'),
    'the total histogram twice': (in2(lambda l: l.replace('; ring us', '; total us 5.00:1; ring us')),
                                  'the total histogram twice'),
    'the ring histogram missing': (in2(lambda l: l.replace(' ring us 5.00:100 50.00:20;', '')),
                                   'the ring histogram missing'),
    'the table twice': (in2(lambda l: l + '; ring by pdus, ticks at 1000000000 Hz: 0 n 1 sum 1 sq 1'),
                        'the table by PDUs twice'),
    'a bin twice': (in2(lambda l: l.replace('ring us 5.00:100', 'ring us 5.00:50 5.00:50')), 'bin 5.00 twice'),
    'a count twice in the table': (in2(lambda l: l.replace(' 1 n 20 ', ' 1 n 10 sum 500000 sq 25000000000 1 n 10 ')),
                                   'count 1 twice'),
    'its records by kind missing': (in2(lambda l: re.sub(r'; records slow [^;]*', '', l)), 'its records by kind missing'),
    'its records dropped missing': (in2(lambda l: re.sub(r'; dropped slow [^;]*', '', l)), 'its records dropped missing'),
    'its late PDUs by input missing': (in2(lambda l: re.sub(r'; late by input [^;]*', '', l)),
                                       'its late PDUs by input missing'),
}
for why, (text, reason) in edits.items():
    got = refusal(text)
    check(text != two and reason in got, f'refused, {why}: {got}')
check(refusal(two) == '', 'the same run unedited: read')
got = refusal(resign(window_text([[(5000, 20000, 0, 100)]]).replace('ring over 30 us 0 ns', 'ring over 30 us 5000 ns')))
check('the ring over 30 us\'s max 5000 ns, its top bin none' in got, f'refused, a max with no pass in its set: {got}')
# each bank's provenance: as its logger signed it, of the window's run, its bins all there
m2 = SIGNED.fullmatch(bank2)
prov = {
    'a bin edited, the crc32 as it was': (two.replace(bank2, edit_bank(bank2, lambda l: l.replace(
        'ring us 5.00:100', 'ring us 5.00:99'), sign=False)), 'bank #2: its crc32 ' + m2.group('crc') + ' is not its'),
    'a bank not signed': (two.replace(bank2, m2.group('bank')), 'does not parse (cut short?)'),
    'its bins said off': (two.replace(bank2, signed(m2.group('bank'), m2.group('run'), int(m2.group('bins')) + 1)),
                          f'{int(m2.group("bins")) + 1} bins said, {m2.group("bins")} in its three sets'),
    'a bank of another run': (two.replace(bank2, signed(m2.group('bank'), run_id(7), m2.group('bins'))),
                              f'of run {run_id(7)}, not the window\'s {run_id(0)}'),
    'the settings line without the run\'s id': (two.replace(f'; run {run_id(0)}\n', '\n', 1),
                                               'settings line ends without its run id'),
    'a run id not the logger\'s': (two.replace(f'; run {run_id(0)}\n', '; run 1234\n', 1),
                                   'settings line ends without its run id'),
    'the run\'s id not at the settings line\'s end': (two.replace(f'; run {run_id(0)}\n', f'; run {run_id(0)}; x\n', 1),
                                                    'settings line ends without its run id'),
}
for why, (text, reason) in prov.items():
    got = refusal(text)
    check(text != two and reason in got, f'refused, {why}: {got}')
# ---- the records: the listener's late PDUs, each in a record or counted dropped (#179) -------------------------------
# two banks, 100 and 50 passes, then the teardown's with none; bank 1: a kept pass with 2 late PDUs for input 0, a slow
# one with 1, a rebind's backlog with 1 for input 1 (input 7 bound again), an untimed pass with 1 for input 2; bank 2: a
# kept pass with 1 for input 0, a rebind's backlog after pass 100 (bank 2's first) with 1 for input 1; each record's
# writes those late, the rebinds numbered in their order
def by_in(*v):
    return list(v) + [0] * (8 - len(v))


REC1 = [('kept', 10, 0, by_in(2)), ('slow', 20, 0, by_in(1)), ('rebind', 50, 1, by_in(0, 1)),
        ('untimed', 99, 2, by_in(0, 0, 1))]
REC2 = [('kept', 120, 3, by_in(1)), ('rebind', 100, 4, by_in(0, 1))]


def rec_window(run=0, tails=None, recs=(REC1, REC2), post=(), end_late=None, rings=None, down=(), down_passes=0):
    """the two banks' run with their records after each, the teardown's (down_passes, down: its records), the end
    line last, with each ring's records and the late PDUs by input as the records have them; a record (kind, pass,
    number, late by input[, rec()'s other arguments]), a rebind numbered in its order unless it says; tails: each
    bank's tail_of() in place of the one its records make; post: lines before the end line; end_late, rings: the end
    line's late PDUs and (slow, kept) records in place of the records'"""
    lines, pass_end, event = [f'{SETTINGS}; run {run_id(run)}'], 0, 0
    banks_ = ([(5000, 20000, 0, 100)], [(5000, 20000, 0, 50)], [(5000, 20000, 0, down_passes)] if down_passes else [])
    for i, (g, rs) in enumerate(zip(banks_, tuple(recs) + (down,))):
        pass_end += sum(c[3] for c in g)
        kinds = tuple(sum(1 for r in rs if r[0] == k) for k in ('slow', 'kept', 'rebind', 'untimed'))
        late = [sum(r[3][j] for r in rs) for j in range(8)]
        tail = tail_of(recs=kinds, counted=late, recorded=late) if tails is None or i == 2 else tails[i]
        lines.append(bank(i + 1, g, pass_end=pass_end, run=run_id(run), tail=tail, teardown=i == 2))
        for r in rs:
            kw = dict(r[4]) if len(r) > 4 else {}
            if r[0] == 'rebind':
                event += 1
                kw.setdefault('event', event)
            lines.append(rec(r[0], r[1], r[2], run=run_id(run), by=r[3], **kw))
    lines.extend(post)
    every = [r for rs in tuple(recs) + (down,) for r in rs]
    slow = sum(1 for r in every if r[0] == 'slow')
    by = [sum(r[3][j] for r in every) for j in range(8)]
    rings = (slow, len(every) - slow) if rings is None else rings
    lines.append(end_line(2, 150, rings[0], rings[1], by if end_late is None else end_late, run=run_id(run),
                          teardown=(3, pass_end)))
    return '\n'.join(lines) + '\n'


rw = rec_window()
check(refusal(rw) == '' and mg.window(os.path.join(R.dir, 'bad.log'), 'listener')['late'] == by_in(4, 2, 1),
      'a run with its records: read, late PDUs by input 4, 2, 1')
rl = rw.splitlines()
at = {l.split(' at gPTP')[0]: i for i, l in enumerate(rl)}
k120, k10, s20 = at['listener kept pass 120'], at['listener kept pass 10'], at['listener slow pass 20']
last_rec = at['listener rebind #2 of inputs 7 after pass 100']
end_at = len(rl) - 1
resigned = lambda l, f: rec_signed(f(mg.REC_SIGNED.fullmatch(l).group('rec')), mg.REC_SIGNED.fullmatch(l).group('run'),
                                   mg.REC_SIGNED.fullmatch(l).group('ring'), mg.REC_SIGNED.fullmatch(l).group('n'))
crc_kept = lambda l, f: l.replace(mg.REC_SIGNED.fullmatch(l).group('rec'), f(mg.REC_SIGNED.fullmatch(l).group('rec')))
join = lambda ls: '\n'.join(ls) + '\n'
replace_at = lambda i, new: join(rl[:i] + ([new] if new is not None else []) + rl[i + 1:])
late7 = lambda t: t.replace('late 1, writes 1; late by input 0,1,', 'late 7, writes 1; late by input 0,1,')
recs_ = {
    # a reviewer's: the last record lost, twice, edited, cut
    'its last record lost': (replace_at(last_rec, None), "bank #2: records {'slow': 0, 'kept': 1, 'rebind': 1"),
    'its last record twice': (join(rl[:last_rec + 1] + [rl[last_rec]] + rl[last_rec + 1:]),
                              'kept record 4, 5 next: one twice or out of its order'),
    'its last record edited, late 1 to 7, the crc32 as it was': (replace_at(last_rec, crc_kept(rl[last_rec], late7)),
                                                                 "a record's crc32"),
    'its last record cut to 60 characters': (replace_at(last_rec, rl[last_rec][:60]), 'not signed'),
    # another's: a record deleted, twice, relabelled, the run cut away after its banks
    'a record deleted': (replace_at(k10, None), 'kept record 1, 0 next: one lost'),
    'a record twice': (join(rl[:k10 + 1] + [rl[k10]] + rl[k10 + 1:]), 'kept record 0, 1 next: one twice'),
    'a slow pass relabelled kept, the crc32 as it was': (replace_at(s20, crc_kept(rl[s20], lambda t: t.replace(
        'slow pass 20', 'kept pass 20'))), "a record's crc32"),
    'a slow pass relabelled kept, signed again': (replace_at(s20, resigned(rl[s20], lambda t: t.replace(
        'slow pass 20', 'kept pass 20'))), 'a kept record numbered in the slow ring'),
    'its records and end line cut away after its last bank': (join(rl[:k120]), '0 end lines'),
    # against the end line (#179 R3): a reviewer's B1, the last kept record deleted, its bank's counts edited to
    # match and signed again: off the rings' totals
    'the last kept record deleted, its bank edited to match': (rec_window(recs=(REC1, REC2[:1]), rings=(1, 5)),
                                                               'kept 4 in the file, the end line says slow 1, kept 5: '
                                                               'lost or cut away'),
    'a kept record added, its bank edited to match': (rec_window(recs=(REC1, REC2 + [('kept', 130, 5, by_in(0, 0, 1))]),
                                                                 rings=(1, 5), end_late=by_in(4, 2, 1)),
                                                      'kept 6 in the file, the end line says slow 1, kept 5: added'),
    # B2: the report's late PDUs against the records: two inputs swapped (a key mutant, symmetric inputs hide it);
    # one short (the report not at the end, its last publication before the last late PDU)
    'the report\'s inputs 2 and 3 swapped': (rec_window(end_late=by_in(4, 2, 0, 1)),
                                            'late PDUs by input [4, 2, 0, 1, 0, 0, 0, 0] in the report at the end'),
    'the report one late PDU short': (rec_window(end_late=by_in(4, 1, 1)),
                                      '[4, 2, 1, 0, 0, 0, 0, 0] in the records: not those it counted'),
    # M1: one record a timed pass, each ring's in their order
    'two records of one timed pass': (rec_window(recs=([('kept', 10, 0, by_in(2)), ('slow', 20, 0, by_in(1)),
                                                        ('kept', 20, 1, by_in(1)), ('rebind', 50, 2, by_in(0, 1)),
                                                        ('untimed', 99, 3, by_in(0, 0, 1))],
                                                       [('kept', 120, 4, by_in(1)), ('rebind', 100, 5, by_in(0, 1))])),
                                      'a second record of pass 20'),
    'a ring\'s timed passes out of their order': (rec_window(recs=([('kept', 30, 0, by_in(2)),
                                                                     ('kept', 25, 1, by_in(1)),
                                                                     ('slow', 20, 0, by_in(1))],
                                                                    [('kept', 120, 2, by_in(1))])),
                                                  'pass 25 after pass 30 in the kept ring'),
    # M2: a pass's late PDUs at least each input's, at most their sum, and its PDUs
    'late 1, input 0\'s 2': (replace_at(k10, rec('kept', 10, 0, by=by_in(2), late=1)), 'late 1, [2, 0, 0, 0, 0, 0, 0, '
                                                                                       '0] by input'),
    'late 2 of 1 PDU': (replace_at(k10, rec('kept', 10, 0, by=by_in(2), pdus=1)), 'late 2, more than its 1 PDUs'),
    'a record after the last bank\'s last pass': (rec_window(post=[rec('kept', 151, 5, by=by_in(1))]),
                                                  'a kept record of pass 151, in no bank: the last ends at pass 150'),
    'a record of its last bank after the end line': (join(rl[:k120] + rl[k120 + 1:] + [rl[k120]]),
                                                    'kept record 4, 3 next'),
    'its last records after the end line': (join(rl[:k120] + rl[end_at - 1:end_at + 1] + rl[k120:end_at - 1]),
                                           'after the end line'),
    # each record as its logger signed it, of this run, with its late PDUs
    'a record not signed': (replace_at(k10, mg.REC_SIGNED.fullmatch(rl[k10]).group('rec')), 'not signed'),
    'a record of another run': (replace_at(k10, rec('kept', 10, 0, run=run_id(5), by=by_in(2))),
                                f'a record of run {run_id(5)}, not the window\'s'),
    'a kept pass with no late PDU': (replace_at(k10, rec('kept', 10, 0, by=ZERO)), 'a kept record with no late PDU'),
    'a record whose late PDUs are not its inputs\'': (replace_at(k10, rec('kept', 10, 0, by=by_in(1), late=2)),
                                                     'late 2, [1, 0, 0, 0, 0, 0, 0, 0] by input'),
    'a kept pass slow': (replace_at(k10, rec('kept', 10, 0, by=by_in(2), us=61.0)), 'a kept pass of 61.0 us, over 60'),
    'a slow pass not slow': (replace_at(s20, rec('slow', 20, 0, by=by_in(1), us=59.9)), 'a slow pass of 59.9 us'),
    'a late PDU edited, signed again': (replace_at(k10, rec('kept', 10, 0, by=by_in(3))),
                                        'late PDUs by input [3, 1, 1, 0, 0, 0, 0, 0] said recorded, [4, 1, 1,'),
    # each bank's counts its records'
    'a bank\'s kept records said 2': (rec_window(tails=[tail_of(recs=(1, 2, 1, 1), counted=by_in(3, 1, 1),
                                                                recorded=by_in(3, 1, 1)), None]),
                                     "bank #1: records {'slow': 1, 'kept': 2"),
    'a late PDU counted, in no record nor dropped': (rec_window(tails=[tail_of(recs=(1, 1, 1, 1),
                                                                               counted=by_in(4, 1, 1),
                                                                               recorded=by_in(3, 1, 1)), None]),
                                                    'not conserved'),
    'a record dropped': (rec_window(tails=[tail_of(recs=(1, 1, 1, 1), dropped=(0, 1, 0, 0), counted=by_in(4, 1, 1),
                                                   recorded=by_in(3, 1, 1), lost=by_in(1)), None]),
                         'their passes are not known'),
    'a slow record dropped, no late PDU in it': (rec_window(tails=[tail_of(recs=(1, 1, 1, 1), dropped=(1, 0, 0, 0),
                                                                           counted=by_in(3, 1, 1),
                                                                           recorded=by_in(3, 1, 1)), None]),
                                                'their passes are not known'),
}
for why, (text, reason) in recs_.items():
    got = refusal(resign(text))
    check(text != rw and reason in got, f'refused, {why}: {got}')
check(refusal(rec_window(recs=(REC1, REC2[:1]), down=[('rebind', 150, 4, by_in(0, 1))])) == '',
      'the work after the last graded bank\'s last pass: the teardown\'s, read')
check(refusal(rec_window(recs=(REC1 + [('rebind', 100, 3, by_in(0, 1))], [('kept', 120, 4, by_in(1))]))).startswith(
    f'{os.path.join(R.dir, "bad.log")}: bank #1: records'), 'the work after bank 1\'s last pass: not bank 1\'s')
check(refusal(rec_window(recs=(REC1, [('kept', 120, 3, by_in(1, 0, 0, 0, 0, 0, 0, 2))]))) == '',
      'late PDUs of input 7, the last: read')
# the teardown's records (#193 round 3, a reviewer's M1): checked and counted as every bank's, the report's late PDUs
# theirs too; its passes in no leg
check(refusal(rec_window(down=[('slow', 151, 1, by_in(1), {'us': 140.0}), ('kept', 152, 5, by_in(0, 0, 3)),
                               ('untimed', 152, 6, by_in(0, 1))], down_passes=10)) == '' and
      mg.window(os.path.join(R.dir, 'bad.log'), 'listener')['passes'] == 150,
      'the teardown\'s records after the stop\'s bank: read, its passes in no leg')
# a rebind (#193 round 3, a reviewer's M1): one event, its record there whatever it counted, numbered 1, 2, ... in the
# run; a delivery credited to the input written to (that review's M2)
UNT3 = [('untimed', 99, 3, by_in(0, 0, 1))]       # REC1's untimed pass, one more in the kept ring
reb3 = (REC1[:3] + [('rebind', 60, 2, by_in(0, 1))] + UNT3,
        [('kept', 120, 4, by_in(1)), ('rebind', 100, 5, by_in(0, 1))])
rl3 = rec_window(recs=reb3).splitlines()
at3 = {l.split(' at gPTP')[0]: i for i, l in enumerate(rl3)}
r60, r50 = at3['listener rebind #2 of inputs 7 after pass 60'], at3['listener rebind #1 of inputs 7 after pass 50']
copy60 = rec_signed(mg.REC_SIGNED.fullmatch(rl3[r50]).group('rec'), run_id(0), 'kept', 2)
check(refusal('\n'.join(rl3) + '\n') == '' and
      refusal(rec_window(recs=(REC1[:3] + [('rebind', 60, 2, ZERO, {'inputs': (0, 2)})] + UNT3, reb3[1]))) == '',
      'three rebinds, numbered, one with no late PDU, of two inputs: read')
# M2: one PDU late for inputs 0 and 1 in a kept pass, written to both; a rebind of input 1 after it, its backlog's one
# late PDU input 0's, written to input 0 alone
cross = [('kept', 10, 0, by_in(1, 1)), ('rebind', 50, 1, by_in(1), {'inputs': (1,)})]
check(refusal(rec_window(recs=(cross, [('kept', 120, 2, by_in(1))]))) == '', 'a PDU late for two inputs, then a rebind '
      'of input 1 delivering to input 0: read')
r50_, u99_ = at['listener rebind #1 of inputs 7 after pass 50'], at['listener untimed after pass 99']
rebinds_ = {
    'a rebind\'s record copied over the next, signed again (its bank, totals and rings as they were)': (
        join(rl3[:r60] + [copy60] + rl3[r60 + 1:]), 'rebind #1, #2 next: one twice or out of its order'),
    'a rebind lost, the rings and its bank as without it': (
        rec_window(recs=(REC1[:3] + [('rebind', 60, 2, ZERO, {'event': 3})] + UNT3,
                         [('kept', 120, 4, by_in(1)), ('rebind', 100, 5, by_in(0, 1), {'event': 4})])),
        'rebind #3, #2 next: one lost'),
    'a rebind without its number': (replace_at(r50_, resigned(rl[r50_], lambda t: t.replace(' #1 of inputs 7 after',
                                                                                         ' after'))),
                                    'a rebind record without a rebind\'s number and inputs'),
    'an untimed pass with a rebind\'s number': (replace_at(u99_, resigned(rl[u99_], lambda t: t.replace(
        'untimed after', 'untimed #3 of inputs 1 after'))), 'an untimed record with a rebind\'s number'),
    'a rebind of input 8': (rec_window(recs=(REC1[:2] + [('rebind', 50, 1, by_in(0, 1), {'inputs': (8,)})] + REC1[3:],
                                              REC2)), 'a rebind of inputs [8]: not inputs 0 to 7'),
    'the late PDUs of a kept pass and a rebind swapped (a reviewer\'s M2: the totals kept)': (
        rec_window(recs=([('kept', 10, 0, by_in(1), {'wby': by_in(1, 1)}),
                          ('rebind', 50, 1, by_in(1, 1), {'inputs': (1,), 'wby': by_in(1)})],
                         [('kept', 120, 2, by_in(1))])),
        'late PDUs by input [1, 1, 0, 0, 0, 0, 0, 0], writes by input [1, 0, 0, 0, 0, 0, 0, 0]: an input\'s late PDU '
        'is counted at a write to it, once'),
    'both swapped, its writes too: a rebind crediting the input it bound again': (
        rec_window(recs=([('kept', 10, 0, by_in(1), {'wby': by_in(1)}),
                          ('rebind', 50, 1, by_in(1, 1), {'inputs': (1,), 'wby': by_in(1, 1)})],
                         [('kept', 120, 2, by_in(1))])),
        'a rebind of inputs [1] with late PDUs [1, 1, 0, 0, 0, 0, 0, 0] and writes [1, 1, 0, 0, 0, 0, 0, 0] by input'),
    'a rebind writing to the input it bound again, none late': (
        rec_window(recs=([('kept', 10, 0, by_in(1)), ('rebind', 50, 1, ZERO, {'inputs': (1,), 'wby': by_in(0, 1)})],
                         [('kept', 120, 2, by_in(1))])),
        'a rebind of inputs [1] with late PDUs [0, 0, 0, 0, 0, 0, 0, 0] and writes [0, 1, 0, 0, 0, 0, 0, 0] by input'),
    'two late PDUs of one input at one write': (replace_at(k10, rec('kept', 10, 0, by=by_in(2), wby=by_in(1))),
                                                'late PDUs by input [2, 0, 0, 0, 0, 0, 0, 0], writes by input [1, 0,'),
    'writes not those by input': (replace_at(k10, rec('kept', 10, 0, by=by_in(2), writes=3)),
                                  'writes 3, [2, 0, 0, 0, 0, 0, 0, 0] by input'),
    'a record without its writes by input (an older logger\'s)': (
        replace_at(k10, resigned(rl[k10], lambda t: t.split('; writes by input')[0])),
        'a record without its late PDUs and writes by input (an older logger\'s)'),
    'a teardown record of pass 151 lost (its bank edited)': (
        rec_window(down=[('slow', 151, 1, by_in(1))], down_passes=10, rings=(2, 4)).replace(
            rec('slow', 151, 1, by=by_in(1)) + '\n', ''), "bank #3: records {'slow': 1"),
}
for why, (text, reason) in rebinds_.items():
    got = refusal(resign(text))
    check(reason in got, f'refused, {why}: {got}')


# a reviewer's six pairs, FIX pair 6's bank 2 with a kept pass that had a late PDU: that record lost, twice, edited or
# cut, refused by the gate and the freeze; intact, read
def six_rec(why, edit):
    e6 = []
    for p in range(1, 7):
        for v in ('BASE', 'FIX'):
            R.n += 1
            name = f'w{R.n}.log'
            t_ = window_text(gw, run=R.n)
            if v == 'FIX' and p == 6:
                ls = t_.splitlines()
                b2 = [i for i, l in enumerate(ls) if l.startswith('listener 10 s #2:')][0]
                m = SIGNED.fullmatch(ls[b2])
                pe = int(re.search(r'; to pass (\d+);', m.group('bank')).group(1))
                ls[b2] = signed(m.group('bank').replace(tail_of(recs=(1, 0, 0, 0)), tail_of(
                    recs=(1, 1, 0, 0), counted=by_in(1), recorded=by_in(1))), m.group('run'), m.group('bins'))
                kept = rec('kept', pe - 1, 0, run=run_id(R.n), by=by_in(1))
                ls = ls[:-1] + edit([kept]) + [end_line(2, pe, 2, 1, by_in(1), run=run_id(R.n))]
                t_ = join(ls)
            open(os.path.join(R.dir, name), 'w').write(t_)
            e6.append((v, p, name))
    m6 = R.manifest(e6)
    rc_g, out_g = cli('gate', m6)
    rc_f, out_f = cli('freeze', m6, os.path.join(R.dir, f'k-rec-{why}.json'))
    intact = why == 'intact'
    check((rc_g == 0) if intact else (rc_g, rc_f) == (3, 3) and 'nothing decided' in out_g,
          f'six pairs, FIX pair 6\'s kept record {why}: gate rc {rc_g}, freeze rc {rc_f}: {out_g.strip()[-90:]}')


six_rec('intact', lambda r: r)
six_rec('lost', lambda r: [])
six_rec('twice', lambda r: r + r)
six_rec('edited, late 1 to 7', lambda r: [crc_kept(r[0], lambda t: t.replace('late 1, writes 1; late by input 1,',
                                                                             'late 7, writes 1; late by input 1,'))])
six_rec('cut to 60 characters', lambda r: [r[0][:60]])


# two windows of one run, their bytes not the same: refused by its id
for k, g in enumerate((gw, [linear(10, 2.7, [1, 2, 3], other=[(30000, 60000, 1, 20)])] * 2)):
    open(os.path.join(R.dir, f'same-run{k}.log'), 'w').write(window_text(g, run=4242))
rc, out = cli('gate', R.manifest(e[:-2] + [('BASE', 6, 'same-run0.log'), ('FIX', 6, 'same-run1.log')]))
check(rc == 3 and 'again (by its run id)' in out, f'two windows of one run, other bytes: refused, rc {rc} '
      f'{out.strip()[-70:]}')


# six pairs whose FIX bank 2 fails the tail; each edit of that bank, the crc32 as it was, refused by the gate and the
# freeze, never a pass: a reviewer's at 50 us, its tail histogram missing, twice or short; and another's below the
# max, at 30.1 us in total, the 20.00 bin lost or replaced by BASE's 10.00
def six(why, bank1, base2, fix2, edit):
    e6 = []
    for p in range(1, 7):
        e6.append(('BASE', p, R.window([linear(10, 2.6 + 0.01 * p, [1, 3, 5, 7], other=bank1(p)), base2])))
        name = R.window([linear(10, 2.6 + 0.01 * p, [1, 3, 5, 7], other=bank1(p)), fix2])
        if edit is not None:
            path = os.path.join(R.dir, name)
            t_ = open(path).read()
            b2 = [l for l in t_.splitlines() if l.startswith('listener 10 s #2:')][0]
            assert edit(SIGNED.fullmatch(b2).group('bank')) != SIGNED.fullmatch(b2).group('bank'), why
            open(path, 'w').write(t_.replace(b2, edit_bank(b2, edit, sign=False)))
        e6.append(('FIX', p, name))
    m6 = R.manifest(e6)
    rc_g, out_g = cli('gate', m6)
    rc_f, out_f = cli('freeze', m6, os.path.join(R.dir, f'k-{why}.json'))
    want = (1, 0) if edit is None else (3, 3)
    check((rc_g, rc_f) == want and (edit is None or 'is not its contents' in out_g and 'is not its contents' in out_f),
          f'six pairs, FIX\'s bank 2 {why}: gate rc {rc_g}, freeze rc {rc_f}, want {want}: {out_g.strip()[-70:]}')


at50 = lambda p: [(40000, 55000, 1, 980 + p)]
quiet2 = (5000, 20000, 0, 100)
six('at 50 us, intact', at50, [quiet2, (40000, 55000, 1, 20)], [quiet2, (50000, 55000, 1, 20)], None)
for why, (edit, _) in tail_edits.items():
    six(f'at 50 us, {why}', at50, [quiet2, (40000, 55000, 1, 20)], [quiet2, (50000, 55000, 1, 20)], edit)
at10 = lambda p: [(10000, 40000, 1, 980 + p)]
base_b2 = [quiet2, (10000, 30000, 1, 20), (10000, 30100, 1, 20), (40000, 50000, 1, 1)]
fix_b2 = [quiet2, (10000, 30000, 1, 20), (20000, 30100, 1, 20), (40000, 50000, 1, 1)]
six('below the max, intact', at10, base_b2, fix_b2, None)
six('below the max, its 20.00 bin lost', at10, base_b2, fix_b2,
    lambda l: l.replace('ring over 30 us, us 20.00:20 40.00:1', 'ring over 30 us, us 40.00:1'))
six('below the max, its 20.00 bin replaced by BASE\'s 10.00', at10, base_b2, fix_b2,
    lambda l: l.replace('ring over 30 us, us 20.00:20 40.00:1', 'ring over 30 us, us 10.00:20 40.00:1'))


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


def results(pairs, combined='ALL', distinct=True, edit=None, one_run=False):
    """M0's paired results: each pair {variant: {k: mean us}}, 1000 replays a size, no spread within, each block of
    its own run, banks 1 to 6 (one_run: each pair's blocks of the first pair's runs); distinct: each pair's sums 1 ns
    apart from the pair before's (each slope as given); edit: the JSON's text, changed by it"""
    path = os.path.join(R.dir, f'r{len(os.listdir(R.dir))}.json')
    one = lambda t: {'n': 1000, 'sum_ns': t, 'sq_ns2': -(-t * t // 1000)}
    to = lambda d, at, run: {'run': run_id(run), 'banks': [1, 6],
                             'sizes': {str(k): one(round((v + at) * 1000 * 1000)) for k, v in d.items()}}
    text = json.dumps({'combined': combined, 'pairs': [{v: to(d, 1e-6 * i if distinct else 0,
                                                              10000 + 100 * (0 if one_run else i) + j)
                                                        for j, (v, d) in enumerate(p.items())}
                                                       for i, p in enumerate(pairs)]})
    open(path, 'w').write(edit(text) if edit else text)
    return path


lin = lambda c, s_, ks: {k: c + s_ * k for k in ks}
K4 = [1, 3, 5, 7]
# 10 pairs; the combined arm at 2.75 us a PDU, 2.70 to 2.80 over the pairs: residual 0.15, recovered about 0.94 of
# 2.6, the budget (2.6 - 0.31) / 2.6 = 0.881
spread = [-0.05, 0.05, -0.03, 0.03, 0.0, -0.01, 0.01, 0.02, -0.02, 0.0]
ten = lambda arm, base=2.6, fix=5.2, overlap=None: [{'BASE': lin(3, base, K4), 'FIX': lin(3, fix, K4),
                                                     'FIX_overlap': lin(3.01, fix if overlap is None else overlap, K4),
                                                     'F1': lin(3.02, 4.0, K4), 'ALL': lin(3, arm + d, K4)}
                                                    for d in spread]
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
wide = [{'BASE': lin(3, 2.6, K4), 'FIX': lin(3, 5.2, K4), 'FIX_overlap': lin(3.01, 5.2, K4),
         'ALL': lin(3, 2.91 + 3 * d, K4)} for d in spread]
rc, out = cli('replay', frozen, results(wide))
check(rc == 2 and 'inconclusive' in out and 'spans the budget' in out, f'the interval across the budget: rc {rc} '
      f'{out.strip()}')
# a fit that leaves out a size of K: FIX's at 7 3 us longer, its slope 5.65, within 15 % of 5.2, its difference 3.05
# from 2.60 not
odd = [{'BASE': lin(3, 2.6, K4), 'FIX': {**lin(3, 5.2, K4), 7: 3 + 5.2 * 7 + 3}, 'FIX_overlap': lin(3.01, 5.2, K4),
        'ALL': lin(3, 2.75, K4)}] * 10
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
# both steps off their anchors by 0.9, their difference still 2.6, FIX_overlap on its anchor: invalid
rc, out = cli('replay', frozen, results(ten(2.75, base=3.5, fix=6.1, overlap=5.2)))
check(rc == 1 and 'invalid' in out and 'the control' in out, f'BASE 3.5 and FIX 6.1 against 2.6 and 5.2, the '
      f'difference 2.6: rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75, fix=6.0, overlap=5.2)))
check(rc == 1 and 'invalid' in out and 'the control' in out, f'FIX\'s step 6.0 against the anchors\' 5.2: rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75)[:9]))
check(rc == 3 and '9 pairs: M0 takes 10 or more' in out, f'9 pairs: refused, rc {rc}')
uneven_ = ten(2.75)
del uneven_[3]['F1']
rc, out = cli('replay', frozen, results(uneven_))
check(rc == 3 and 'the same variants' in out, f'a pair without one arm: refused, rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75), combined='F1+F2'))
check(rc == 3 and 'the combined arm' in out, f'no combined arm: refused, rc {rc}')
# two FIX series, each its own: FIX, disjoint from the arms, the control with BASE; FIX_overlap, overlapping them as the
# arms do, what they recover from
no_ov = [{v: d for v, d in p.items() if v != 'FIX_overlap'} for p in ten(2.75)]
rc, out = cli('replay', frozen, results(no_ov))
check(rc == 3 and 'FIX_overlap' in out, f'no overlapping FIX: refused, rc {rc} {out.strip()[-80:]}')
rc, out = cli('replay', frozen, results(ten(2.75, overlap=6.1)), '--json', os.path.join(R.dir, 'ov61.json'))
ov = strict(open(os.path.join(R.dir, 'ov61.json')).read()) if rc == 1 else {}
check(rc == 1 and ov['verdict'] == 'invalid' and 'FIX_overlap' in ov['why'] and 'arms' not in ov and
      abs(ov['overlap_shift_us'] - 0.9) < 1e-6, f'FIX_overlap at 6.1, the disjoint FIX at 5.2: invalid, rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75, overlap=4.9)), '--json', os.path.join(R.dir, 'ov49.json'))
ov = strict(open(os.path.join(R.dir, 'ov49.json')).read()) if rc == 0 else {}
check(rc == 0 and ov['verdict'] == '(b) needed' and abs(ov['overlap_shift_us'] + 0.3) < 1e-6 and
      sorted(ov['arms']) == ['ALL', 'F1'] and
      abs(ov['arms']['ALL']['recovered_fraction'] - 2.15 / 2.6) < 1e-6,
      f'FIX_overlap at 4.9: the arm recovers (4.9 - 2.75) / 2.6 = 0.827 of the loss, (b) needed, rc {rc} '
      f'{ov.get("arms", {}).get("ALL", {}).get("recovered_interval")}')
for combined in ('FIX', 'FIX_overlap', 'BASE'):
    rc, out = cli('replay', frozen, results(ten(2.75), combined=combined))
    check(rc == 3 and 'the combined arm' in out, f'the combined arm named {combined}: refused, rc {rc}')


# each size once, each whole; each pair its own block
def add07(text):
    """each FIX block's size 7 again as "07", unchanged by the 3 us that makes the replay invalid"""
    r = json.loads(text)
    for i, p in enumerate(r['pairs']):
        v = 3 + 5.2 * 7 + 1e-6 * i
        p['FIX']['sizes']['07'] = {'n': 1000, 'sum_ns': round(v * 1e6), 'sq_ns2': -(-round(v * 1e6) ** 2 // 1000)}
    return json.dumps(r)


def edited(f):
    def edit(text):
        r = json.loads(text)
        f(r)
        return json.dumps(r)
    return edit


rc, out = cli('replay', frozen, results(odd, edit=add07))
check(rc == 3 and '"07"' in out, f'size 7 again as "07" in each FIX block: refused, rc {rc} {out.strip()[-80:]}')
rc, out = cli('replay', frozen, results(odd, edit=lambda t: add07(t).replace('"07"', '"7"')))
check(rc == 3 and '"7" twice' in out, f'size 7 twice in each FIX block: refused, rc {rc} {out.strip()[-80:]}')
for why, f, reason in (
        ('a size without sq_ns2', lambda r: r['pairs'][0]['BASE']['sizes']['1'].pop('sq_ns2'), 'n, sum_ns and sq_ns2'),
        ('a size without sum_ns', lambda r: r['pairs'][3]['ALL']['sizes']['5'].pop('sum_ns'), 'n, sum_ns and sq_ns2'),
        ('a size with a field more', lambda r: r['pairs'][0]['FIX']['sizes']['3'].update(x=1), 'n, sum_ns and sq_ns2'),
        ('a size\'s n not whole', lambda r: r['pairs'][0]['FIX']['sizes']['3'].update(n=1000.0), 'whole numbers'),
        ('a size of no replay', lambda r: r['pairs'][0]['FIX']['sizes']['3'].update(n=0, sum_ns=0, sq_ns2=0),
         'whole numbers'),
        ('a size\'s sq_ns2 below sum_ns squared over n', lambda r: r['pairs'][0]['FIX']['sizes']['3'].update(sq_ns2=0),
         'below'),
        ('a pair twice among ten', lambda r: r['pairs'].__setitem__(9, r['pairs'][0]),
         'ALL in pair 10, banks 1 to 6, is of run'),
        ('a pair not an object', lambda r: r['pairs'].__setitem__(9, []), 'pair 10'),
        ('a block without its run', lambda r: r['pairs'][2]['FIX'].pop('run'), 'not {"run", "banks", "sizes"}'),
        ('a block\'s run not a logger\'s id', lambda r: r['pairs'][2]['FIX'].update(run='run 7'), 'the run \'run 7\''),
        ('a block\'s banks backwards', lambda r: r['pairs'][2]['FIX'].update(banks=[6, 1]), 'the banks [6, 1]'),
        ('two blocks of one run, other banks', lambda r: r['pairs'][4]['ALL'].update(run=r['pairs'][1]['F1']['run'],
                                                                                   banks=[7, 9]),
         'ALL in pair 5, banks 7 to 9, is of run')):
    rc, out = cli('replay', frozen, results(ten(2.75), edit=edited(f)))
    check(rc == 3 and reason in out, f'{why}: refused, rc {rc} {out.strip()[-90:]}')
nan = lambda t: re.sub(r'"sq_ns2": \d+', '"sq_ns2": NaN', t, count=1)
rc, out = cli('replay', frozen, results(ten(2.75), edit=nan))
check(rc == 3 and 'NaN' in out, f'a size\'s sq_ns2 NaN: refused, rc {rc}')
rc, out = cli('replay', frozen, results([ten(2.80)[0]] * 10, distinct=False, one_run=True))
check(rc == 3 and 'ALL in pair 2, banks 1 to 6, is of run' in out, f'one pair ten times: refused, rc {rc}')
# a reviewer's: one pair ten times, each block named another run and given another stress size 9: the same on K
stressed = [{v: {**d, 9: 50.0 + i} for v, d in ten(2.80)[0].items()} for i in range(10)]
rc, out = cli('replay', frozen, results(stressed, distinct=False))
check(rc == 3 and 'ALL in pair 2 is ALL in pair 1 again on K' in out, f'one pair ten times, its stress size 9 other '
      f'each time: refused, rc {rc} {out.strip()[-80:]}')
copied = [dict(p, FIX_overlap=p['FIX']) for p in ten(2.75)]
rc, out = cli('replay', frozen, results(copied))
check(rc == 3 and 'FIX_overlap in pair 1 is FIX in pair 1 again on K' in out, f'FIX copied as FIX_overlap: refused, '
      f'rc {rc}')
copied9 = [dict(p, FIX_overlap={**p['FIX'], 9: 70.0}) for p in ten(2.75)]
rc, out = cli('replay', frozen, results(copied9))
check(rc == 3 and 'FIX_overlap in pair 1 is FIX in pair 1 again on K' in out,
      f'FIX copied as FIX_overlap with a size 9 more: refused, rc {rc}')
rc, out = cli('replay', frozen, results(ten(2.75)), '--json')
check(rc == 3, f'--json without its file: refused, rc {rc}')

# the t interval's width from the pairs' own count: 32 pairs, the combined arm at 2.53 and 3.09 in turn, its recovered
# fraction 0.919 +- 2.0395 x 0.0193 (31 degrees of freedom, not 1.96): across the budget 0.8808
T_REF = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
         2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]
t95 = getattr(mg, 't95', lambda df: mg.T95[df] if df < len(mg.T95) else 1.96)     # the table's, before
t_off = max(abs(t95(df) - t_) for df, t_ in enumerate(T_REF, 1))
check(t_off < 6e-4 and abs(t95(31) - 2.039513) < 1e-6 and abs(t95(120) - 1.979930) < 1e-6 and
      abs(t95(10 ** 6) - 1.959966) < 1e-5,
      f'the two-sided 95 % t quantile: the table\'s df 1 to 30 within {t_off:.5f}, df 31 {t95(31):.6f}, 120 '
      f'{t95(120):.6f}')
large = [{'BASE': lin(3, 2.6, K4), 'FIX': lin(3, 5.2, K4), 'FIX_overlap': lin(3.01, 5.2, K4),
          'ALL': lin(3, 2.53 if i % 2 == 0 else 3.09, K4)} for i in range(32)]
rc, out = cli('replay', frozen, results(large), '--json', os.path.join(R.dir, 'lg.json'))
lg = strict(open(os.path.join(R.dir, 'lg.json')).read()) if rc == 2 else {}
iv = lg.get('arms', {}).get('ALL', {}).get('recovered_interval', [0, 0])
check(rc == 2 and lg['verdict'] == 'inconclusive' and abs(iv[0] - 0.879782) < 2e-6 and abs(iv[1] - 0.958679) < 2e-6,
      f'32 pairs: recovered {iv}, the budget {lg.get("budget_fraction")}: inconclusive, rc {rc}')

fz2 = dict(fz, weights='by passes')
json.dump(fz2, open(os.path.join(R.dir, 'k2.json'), 'w'))
rc, out = cli('replay', os.path.join(R.dir, 'k2.json'), results(ten(2.75)))
check(rc == 3, f'a frozen K weighted by passes: refused, rc {rc}')
rc, out = cli('freeze', R.pairs([[linear(10, 2.6, [1, 2])]] * 2, [[linear(10, 5.2, [1, 2])]] * 2),
              os.path.join(R.dir, 'k3.json'))
check(rc == 2 and not os.path.exists(os.path.join(R.dir, 'k3.json')), f'K of 2 counts: not frozen, rc {rc}')

# ---- whole runs from the logger itself, each given (milan-linux: make check-prof-log-run) ----------------------------
for run_ in sys.argv[1:]:
    lines_ = open(run_, encoding='utf-8').read().splitlines()
    banks_at = [i for i, l in enumerate(lines_) if re.match(r'listener 10 s #\d+: \d+ passes', l)]
    ends_at = [i for i, l in enumerate(lines_) if mg.END.fullmatch(l) and l.startswith('listener ')]
    whole_ = refusal('\n'.join(lines_) + '\n')
    check(whole_ == '' and len(banks_at) >= 2 and len(ends_at) == 1,
          f'{run_}, a run as the logger wrote it: read whole, {len(banks_at)} banks: {whole_}')
    last = banks_at[-1] if banks_at else -1
    recs_at = [i for i, l in enumerate(lines_) if mg.REC_SIGNED.fullmatch(l)]
    slow_at = next(i for i, l in enumerate(lines_) if l.startswith('listener slow pass '))
    check(len(recs_at) > 3 and all(any(f'listener {k} ' in lines_[i] for i in recs_at) for k in mg.KINDS),
          f'{run_}: {len(recs_at)} records, of each kind')
    # the stop's bank the last graded, the teardown's after it: its passes in no leg, its records read
    down_at = [i for i, l in enumerate(lines_) if l.startswith('listener 10 s teardown #')]
    graded_ = sum(int(re.match(r'listener 10 s #\d+: (\d+) passes', lines_[i]).group(1)) for i in banks_at)
    w_ = mg.window(run_, 'listener') if whole_ == '' else {}
    check(len(down_at) == 1 and down_at[0] > last and w_.get('passes') == graded_ and
          ' 0 passes, ' not in lines_[down_at[0]],
          f'{run_}: its teardown\'s bank after the last graded, with passes, none of them pooled: {w_.get("passes")} '
          f'passes of {graded_} graded')
    for why, kept, reason in (('without its end line', [l for i, l in enumerate(lines_) if i not in ends_at],
                               '0 end lines'),
                              ('without its last bank', [l for i, l in enumerate(lines_) if i != last],
                               'the end line names #'),
                              ('cut short in its last bank', lines_[:last] + [lines_[last][:100]] if banks_at else [],
                               'does not parse (cut short?)'),
                              ('its last record lost', [l for i, l in enumerate(lines_) if i != recs_at[-1]],
                               'records '),
                              ('a record twice', lines_[:recs_at[0] + 1] + lines_[recs_at[0]:], 'one twice'),
                              ('a record relabelled', [l.replace(' slow pass ', ' kept pass ', 1) if i == slow_at else l
                                                       for i, l in enumerate(lines_)], "a record's crc32"),
                              ('cut away before its end line', lines_[:ends_at[0]] if ends_at else [],
                               '0 end lines'),
                              ('without its teardown\'s bank', [l for i, l in enumerate(lines_) if i not in down_at],
                               '0 teardown banks'),
                              ('its teardown\'s bank relabelled graded, signed again',
                               resign('\n'.join(lines_).replace('listener 10 s teardown #',
                                                                'listener 10 s #')).split('\n'), '0 teardown banks'),
                              ('its last graded bank relabelled the teardown\'s, signed again',
                               resign('\n'.join(l.replace('listener 10 s #', 'listener 10 s teardown #') if i == last
                                                 else l for i, l in enumerate(lines_))).split('\n'),
                               '2 teardown banks')):
        got = refusal('\n'.join(kept) + '\n')
        check(reason in got, f'{run_} {why}: refused, {got}')

subprocess.run(['rm', '-rf', R.dir])
print(f'test-margin-gate: {"OK" if failures == 0 else f"{failures} FAILED"}')
sys.exit(1 if failures else 0)
