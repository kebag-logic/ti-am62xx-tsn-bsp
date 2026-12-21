#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""With 0051, mdio-bitbang's delays on the AM62x's manual-mode MDIO hold at the pins, at the same speed.

Usage: test-mdio-manual-timing.py <patched linux tree> WORKDIR

On the AM62x, davinci_mdio runs in manual mode (erratum i2329): mdio-bitbang toggles MDC, MDIO and its output
enable through the MANUAL_IF register and spaces the changes with ndelay() (IEEE 802.3 22.2.2.11, 22.3.4). A writel()
is posted, so the CPU can run a delay while the write is still on its way. 0051 reads the register back after each
write, from a copy kept in the driver, so each delay starts once the write has reached the module.

dp83867-style checks on the tree's own code, compiled on the host (mdio-manual-timing-harness.c) against a model of
the bus (posted writes that arrive in order, late by up to a congestion figure; reads that arrive after earlier
writes) and of a clause 22 PHY:

- With 0051, at every congestion and PHY output delay: every MDC high and low time at the pins is at least
  mdio-bitbang's 250 ns, each sample at least its 350 ns after the rising edge, the data set up 250 ns before the
  edge that samples it; every read and write is right.
- Without 0051, under congestion, these intervals shrink at the pins to about one register read, below the delays.
  With the DP83867's output delay (10 ns) every read is still right; with 802.3's slowest PHY (300 ns) some reads
  go wrong, and only through samples taken before the PHY's output for the last rising edge (one bit early, or no
  turnaround: 0xffff and a flush), never after the output for a later one.
- With and without 0051, the pins get exactly the MDC rising edges mdio-bitbang asks for (64 per read that answers):
  posting delays edges but never adds one, so it cannot make a read come back one bit late (the PHY one edge ahead).
- Without congestion a read takes as long with 0051 as without it (within 2 %): MDC runs as fast.
- For the cap's PHY address, no read frame of any register becomes a write (802.3 22.2.4.5: ST 01, OP 01) at the
  PHY when it counts one or two MDC rising edges more or fewer than mdio-bitbang sends, anywhere after the
  preamble.

Fixtures are retained in WORKDIR.
"""
from pathlib import Path
import itertools
import os
import re
import shutil
import subprocess
import sys

sys.stdout.reconfigure(line_buffering=True)

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
bsp = here.parents[1]
patch = sorted((bsp / 'res/tdm8-pb2/ethcap-patches').glob('0051-*.patch'))
assert len(patch) == 1, f'one 0051 patch expected, found {patch}'
DAVINCI = 'drivers/net/ethernet/ti/davinci_mdio.c'


def body(text, head):
    i = text.index(head)
    return text[i:text.index('\n}\n', i) + 3]


def block(text, head):
    i = text.index(head)
    return text[i:text.index('\n};\n', i) + 4]


after = (kernel / DAVINCI).read_text()
before_dir = work / 'without-0051'
shutil.rmtree(before_dir, ignore_errors=True)
(before_dir / Path(DAVINCI).parent).mkdir(parents=True)
shutil.copy(kernel / DAVINCI, before_dir / DAVINCI)
subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(before_dir), '-i', str(patch[0])], check=True)
before = (before_dir / DAVINCI).read_text()
assert 'davinci_set_manualif' in after and 'davinci_set_manualif' not in before, 'the tree has no 0051'
bitbang = (kernel / 'drivers/net/mdio/mdio-bitbang.c').read_text()
delays = dict(re.findall(r'^#define (MDIO_DELAY|MDIO_READ_DELAY) (\d+)$', bitbang, re.M))
assert delays == {'MDIO_DELAY': '250', 'MDIO_READ_DELAY': '350'}, delays
cc = os.environ.get('CC', 'cc')


def run(name, text):
    """The harness on one davinci_mdio.c; its result lines, by (congestion, tco)."""
    vdir = work / name
    vdir.mkdir(exist_ok=True)
    parts = re.findall(r'^#define (?:MDIO_MAN_\w+|MDIO_PIN)\b.*$', text, re.M)
    parts += re.findall(r'^#define MDIO_\w+ .*$', bitbang, re.M)
    for head in ('static void davinci_set_manualif(', 'static void davinci_set_mdc(',
                 'static void davinci_set_mdio_dir(', 'static void  davinci_set_mdio_data(',
                 'static int davinci_get_mdio_data('):
        if head in text:
            parts.append(body(text, head))
    parts.append(block(text, 'static const struct mdiobb_ops davinci_mdiobb_ops = {'))
    for head in ('static void mdiobb_send_bit(', 'static int mdiobb_get_bit(', 'static void mdiobb_send_num(',
                 'static u16 mdiobb_get_num(', 'static void mdiobb_cmd(', 'static int mdiobb_read_common(',
                 'int mdiobb_read_c22(', 'static int mdiobb_write_common(', 'int mdiobb_write_c22('):
        parts.append(body(bitbang, head))
    (vdir / 'mdio-manual-timing-extracted.inc').write_text('\n'.join(parts) + '\n')
    exe = vdir / 'mdio-manual-timing'
    subprocess.run([cc, '-std=gnu11', '-O2', '-Wall', '-Werror', '-Wno-unused-function', f'-DVARIANT="{name}"',
                    '-I', str(vdir), '-o', str(exe), str(here / 'mdio-manual-timing-harness.c')], check=True)
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
    (vdir / 'result.txt').write_text(out)
    keys = ('reads', 'ok', 'right', 'left', 'ffff', 'other', 'writes_ok', 'edges_min', 'edges_max', 'high_min',
            'low_min', 'sample_min', 'setup_min', 'hold_min', 'read_ns', 'readback_warnings', 'host_edges',
            'pin_edges', 'early', 'late')
    rows = {}
    for line in out.splitlines():
        _, _, cong, tco, *vals = line.split('|')
        rows[(int(cong), int(tco))] = dict(zip(keys, map(int, vals)))
    return rows


res = {name: run(name, text) for name, text in (('before', before), ('0051', after))}
print('variant | congestion ns | PHY tco ns | reads ok/right/left/ffff/other | writes ok | edges | MDC high min | '
      'low min | sample after rise min | setup min | hold min | read us | samples early/late')
for name, rows in res.items():
    for (cong, tco), r in sorted(rows.items()):
        print(f'{name:7} | {cong:5} | {tco:3} | {r["ok"]}/{r["right"]}/{r["left"]}/{r["ffff"]}/{r["other"]} | '
              f'{r["writes_ok"]} | {r["edges_min"]}-{r["edges_max"]} | {r["high_min"]} | {r["low_min"]} | '
              f'{r["sample_min"]} | {r["setup_min"]} | {r["hold_min"]} | {r["read_ns"] / 1000:.1f} | '
              f'{r["early"]}/{r["late"]}')

for (cong, tco), r in res['0051'].items():
    assert r['ok'] == r['reads'] == 400 and r['writes_ok'] == 50, (cong, tco, r)
    assert min(r['high_min'], r['low_min'], r['setup_min']) >= 250 and r['sample_min'] >= 350, (cong, tco, r)
    assert r['readback_warnings'] == 0 and r['early'] == 0, (cong, tco, r)
print('PASS mdio: with 0051, at every congestion and PHY output delay, MDC high and low >= 250 ns, the sample >= '
      '350 ns after the rising edge, data set up >= 250 ns at the pins; every read and write right')

shrunk = res['before'][(2000, 10)]
assert shrunk['high_min'] < 250 and shrunk['sample_min'] < 350, shrunk
assert all(r['ok'] == 400 for (_, tco), r in res['before'].items() if tco == 10), res['before']
slow = [r for (cong, tco), r in res['before'].items() if tco == 300 and cong > 0]
assert any(r['ok'] < 400 for r in slow), slow
assert all(r['early'] > 0 for r in slow) and all(r['early'] == 0 for (_, tco), r in res['before'].items()
                                                  if tco == 10), res['before']
print(f'PASS mdio: without 0051, under congestion, MDC high shrinks to {shrunk["high_min"]} ns and the sample to '
      f'{shrunk["sample_min"]} ns after the rising edge at the pins; a 10 ns PHY (DP83867) still reads right, a '
      '300 ns PHY has samples taken before its output and reads wrong values')

for name, rows in res.items():
    for (cong, tco), r in rows.items():
        assert r['host_edges'] == r['pin_edges'] and r['late'] == 0, (name, cong, tco, r)
        assert r['edges_min'] == 64 and (r['edges_max'] == 64 or r['ffff'] > 0), (name, cong, tco, r)
print('PASS mdio: with and without 0051, the pins get exactly the rising edges mdio-bitbang asks for, and no '
      'sample sees the PHY\'s output for a later edge: posting cannot make a read one bit late')

quiet = {name: rows[(0, 10)]['read_ns'] for name, rows in res.items()}
assert abs(quiet['0051'] - quiet['before']) <= 0.02 * quiet['before'], quiet
print(f'PASS mdio: one read takes {quiet["before"] / 1000:.1f} us without 0051, {quiet["0051"] / 1000:.1f} us with '
      f'it (MDC {64e6 / quiet["before"]:.0f} / {64e6 / quiet["0051"]:.0f} kHz on average, '
      'with a 150 ns register read)')

# a read frame as mdio-bitbang sends it, with one or two edges slipped at the PHY: never a write
assert 'for (i = 0; i < 32; i++)\n\t\tmdiobb_send_bit(ctrl, 1);' in bitbang, 'mdio-bitbang no longer sends 32 preamble ones'
dts = (bsp / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts').read_text()
phy_addr = int(re.search(r'ethernet-phy@([0-9a-f]+)', dts).group(1), 16)


def frame(reg):
    return [1] * 32 + [0, 1, 1, 0] + [(phy_addr >> i) & 1 for i in range(4, -1, -1)] + \
        [(reg >> i) & 1 for i in range(4, -1, -1)]


def at_phy(cells, slips):
    cells = list(cells)
    for at, kind in sorted(slips, reverse=True):
        if kind == 'extra':
            cells.insert(at, cells[at])
        else:
            del cells[at]
    return cells + [1] * 40   # the released bus


def is_write(cells):
    i = cells.index(0)
    return cells[i:i + 4] == [0, 1, 0, 1]


writes, frames = [], 0
for reg in range(32):
    cells = frame(reg)
    spots = [(at, kind) for at in range(32, len(cells)) for kind in ('extra', 'missed')]
    for slips in [[a] for a in spots] + [[a, b] for a, b in itertools.combinations(spots, 2) if a[0] != b[0]]:
        frames += 1
        if is_write(at_phy(cells, slips)):
            writes.append((reg, slips))
assert frames > 10000 and not writes, writes[:5]
print(f'PASS mdio: PHY address {phy_addr}: none of {frames} read frames with one or two slipped MDC edges after the '
      'preamble decodes as a write')
