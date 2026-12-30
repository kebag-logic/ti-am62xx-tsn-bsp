#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The DP83867's training at probe and its first attach (0038, 0064), on a model of the registers.

Usage: test-boot-training.py <patched linux tree>

The driver's own dp83867_boot_train, dp83867_read_ctrl1000 and dp83867_phy_reset run against the model.

- With good reads the probe starts training once, with full duplex only and neither PAUSE nor EEE. The first attach
  leaves the PHY alone, each later one resets it.
- A PHY that is not as the probe left it at the first attach is reset.
- One bad read of CTRL1000, at each place and of each kind, never puts a test mode or another role into the register.
  At probe training starts all the same. At the first attach the PHY is reset.
- Each role bit of CTRL1000, and each bit of BMCR that stops training, is looked at on its own.
- The limit: two reads running that are wrong in the same way are taken for the register.
- If no two reads running agree, nothing is written to CTRL1000, the probe does not fail, and the attach resets the PHY.
- Each mutant fails its case, and so does the driver without 0064.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DRIVER = 'drivers/net/phy/dp83867.c'
source = (Path(sys.argv[1]) / DRIVER).read_text()

MODEL = r"""
#include <assert.h>
#include <linux/mdio.h>
#include <linux/mii.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint16_t u16;
#define GENMASK(h, l) (((~0UL) << (l)) & (~0UL >> (8 * sizeof(long) - 1 - (h))))
#define usleep_range(a, b) ((void)0)
#define phydev_info(...) puts("log training")
#define phydev_warn(...) puts("log not trained")
#define EIO 5

struct dp83867_private {
	bool boot_training, int_armed, int_released, int_output;
	u16 boot_ctrl1000;
	void *int_gpio;
	int port_mirroring;
};
struct phy_device { struct dp83867_private *priv; };

static int reg[32], eee;
static int ctrl1000_reads, bad_read[8], bad_word[8], bad_count;

// what a reset leaves: every mode, PAUSE and EEE offered
static void reset_values(void)
{
	memset(reg, 0, sizeof(reg));
	reg[MII_BMCR] = BMCR_ANENABLE | BMCR_SPEED1000 | BMCR_FULLDPLX;
	reg[MII_ADVERTISE] = ADVERTISE_CSMA | ADVERTISE_ALL | ADVERTISE_PAUSE_CAP;
	reg[MII_CTRL1000] = ADVERTISE_1000FULL | ADVERTISE_1000HALF;
	eee = 6;
}

static int phy_read(struct phy_device *p, int r)
{
	if (r == MII_CTRL1000) {
		ctrl1000_reads++;
		for (int i = 0; i < bad_count; i++)
			if (bad_read[i] == ctrl1000_reads)
				return bad_word[i] == -1 ? (reg[r] << 1 | 1) & 0xffff : bad_word[i] == -2 ? reg[r] >> 1 : bad_word[i];
	}
	return reg[r];
}

static int phy_write(struct phy_device *p, int r, int v)
{
	if (r == DP83867_CTRL && v == DP83867_SW_RESET) {
		puts("reset");
		reset_values();
		return 0;
	}
	if (r == MII_CTRL1000)
		printf("ctrl1000 %04x\n", v);
	reg[r] = v;
	return 0;
}

static int phy_modify(struct phy_device *p, int r, int mask, int set)
{
	int old = phy_read(p, r), new = (old & ~mask) | set;

	return old < 0 ? old : new == old ? 0 : phy_write(p, r, new);
}

static int phy_modify_mmd(struct phy_device *p, int d, int r, int mask, int set) { return 0; }
static int phy_read_mmd(struct phy_device *p, int d, int r) { return eee; }
static int phy_write_mmd(struct phy_device *p, int d, int r, int v)
{
	if (d == MDIO_MMD_AN)
		eee = v;
	return 0;
}
static int dp83867_int_output_set(struct phy_device *p, int v) { return 0; }
static int dp83867_int_output_powerup(struct phy_device *p) { return 0; }
static int genphy_restart_aneg(struct phy_device *p) { puts("training"); return 0; }
"""

MAIN = r"""
// each argument is a step: probe, attach, eee (something changed it), flip=REG,BITS (the same for a register), bad=NTH,WORD (that read of CTRL1000 from here on;
// WORD -1: one bit late, -2: one bit early, below that an error)
int main(int argc, char **argv)
{
	struct dp83867_private priv = {0};
	struct phy_device phydev = { &priv };
	int nth, word, r, bits;

	reset_values();
	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "probe"))
			printf("probe %d\n", dp83867_boot_train(&phydev));
		else if (!strcmp(argv[i], "attach"))
			printf("attach %d\n", dp83867_phy_reset(&phydev));
		else if (!strcmp(argv[i], "eee"))
			eee = 6;
		else if (sscanf(argv[i], "flip=%i,%i", &r, &bits) == 2)
			reg[r] ^= bits;
		else if (sscanf(argv[i], "bad=%d,%i", &nth, &word) == 2) {
			bad_read[bad_count] = ctrl1000_reads + nth;
			bad_word[bad_count++] = word;
		} else
			abort();
	}
	printf("end %04x %04x %d\n", reg[MII_ADVERTISE], reg[MII_CTRL1000], eee);
	return 0;
}
"""
FUNCTIONS = ('dp83867_read_ctrl1000', 'dp83867_phy_reset', 'dp83867_boot_train')
TRAINED = 'end 0101 0200 0'                      # 100 and 1000 Mb/s full duplex, no PAUSE, no EEE, no role, no test mode
RESET = 'end 05e1 0300 6'
WORDS = ('0xffff', '0', '-1', '-2')              # no answer, all zeros, one bit late, one bit early
READS_AT_PROBE = 2
READ_ERROR = '-5'
# single bits: BMCR reset, autonegotiation on, power-down, isolate; the offer at 100; CTRL1000 test modes, role, offer,
# and two reserved ones, as the whole word must be the one written
CHANGES = {0: ('0x8000', '0x1000', '0x0800', '0x0400'), 4: ('0x0100', '0x0400'),
           9: ('0x8000', '0x4000', '0x2000', '0x1000', '0x0800', '0x0400', '0x0200', '0x0100', '0x0080', '0x0001')}


def extracted(text):
    """The driver's constants and the functions under test."""
    defines = re.findall(r'^#define (?:MII_)?DP83867_\w+[ \t]+(?:.*\\\n)*.*$', text, re.M)
    functions = []
    for name in FUNCTIONS:                       # without 0064 there is no dp83867_read_ctrl1000
        functions += re.findall(rf'^static int {name}\(struct phy_device \*phydev\)\n\{{\n.*?^\}}\n', text, re.M | re.S)
    enum = re.search(r'^enum \{\n\tDP83867_PORT_MIRROING_KEEP,.*?^\};\n', text, re.M | re.S)[0]
    return '\n'.join([*defines, enum]), '\n'.join(functions)


def build(work, name, text):
    constants, functions = extracted(text)
    exe = Path(work) / name
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused', '-Werror', '-x', 'c', '-',
                    '-o', str(exe)], input='#define BIT(n) (1UL << (n))\n' + constants + MODEL + functions + MAIN, text=True, check=True)
    return exe


def run(exe, *steps):
    return subprocess.run([str(exe), *steps], text=True, capture_output=True, check=True).stdout.splitlines()


def good_reads(exe):
    """Training starts once; the first attach leaves the PHY alone, the second resets it."""
    assert run(exe, 'probe', 'attach') == ['reset', 'ctrl1000 0200', 'training', 'log training', 'probe 0', 'attach 0', TRAINED]
    assert run(exe, 'probe', 'attach', 'attach')[-3:] == ['reset', 'attach 0', RESET]


def changed_before_the_attach(exe):
    """Something changed the PHY since the probe, one bit is enough: the first attach resets it."""
    for step in ('eee', *(f'flip={reg},{bit}' for reg, bits in CHANGES.items() for bit in bits)):
        assert run(exe, 'probe', step, 'attach')[-3:] == ['reset', 'attach 0', RESET], step


def one_bad_read_at_probe(exe):
    """Training starts all the same, and the PHY gets the right word."""
    for nth in range(1, READS_AT_PROBE + 1):
        for word in WORDS:
            lines = run(exe, f'bad={nth},{word}', 'probe', 'attach')
            assert [line for line in lines if line.startswith('ctrl1000')] == ['ctrl1000 0200'], (nth, word, lines)
            assert lines[-1] == TRAINED and lines.count('reset') == 1, (nth, word, lines)


def one_bad_read_at_the_attach(exe):
    """The PHY is not taken as trained: it is reset."""
    for word in WORDS:
        lines = run(exe, 'probe', f'bad=1,{word}', 'attach')
        assert lines[-3:] == ['reset', 'attach 0', RESET], (word, lines)


def another_role_at_the_attach(exe):
    """A word with the right offer and another role or a test mode is not what the probe wrote."""
    for word in ('0xfeff', '0x1a00', '0x8200'):
        assert run(exe, 'probe', f'bad=1,{word}', 'attach')[-3:] == ['reset', 'attach 0', RESET], word


def two_equal_wrong_reads(exe):
    """The limit: 0x0300 read one bit late twice running is written back as 0x0601, a preference for master."""
    lines = run(exe, 'bad=1,-1', 'bad=2,-1', 'probe', 'attach')
    assert 'ctrl1000 0601' in lines and lines[-1] == 'end 0101 0601 0', lines


def no_two_reads_agree(exe):
    """CTRL1000 is not written, the probe does not fail, and the attach resets the PHY. The same word twice, with another
    between, is no agreement."""
    for words in (['0xffff'] * 4, ['0xffff', '0x300', '0xffff', '0x601'], ['-1', '0x300', '-1', '0x300'],
                  ['0x1b00', '0x300', '0x1b00', '0x300'], ['0x8300'] * 4, [READ_ERROR] * 4):
        lines = run(exe, *(f'bad={n},{word}' for n, word in enumerate(words, 1)), 'probe', 'attach')
        assert lines == ['reset', 'log not trained', 'probe 0', 'reset', 'attach 0', RESET], (words, lines)


CASES = (good_reads, changed_before_the_attach, one_bad_read_at_probe, one_bad_read_at_the_attach, another_role_at_the_attach,
         two_equal_wrong_reads, no_two_reads_agree)
AGREE = 'gig >= 0 && gig == last &&\n\t\t    !(gig & DP83867_CTRL1000_TEST_MODE)'
MUTANTS = (
    ('one read is enough', AGREE, 'gig >= 0 && !(gig & DP83867_CTRL1000_TEST_MODE)', one_bad_read_at_probe),
    ('two equal reads need not be running', '\t\tlast = gig;\n', '\t\tif (!i)\n\t\t\tlast = gig;\n', no_two_reads_agree),
    ('a test mode read twice is written', AGREE, 'gig >= 0 && gig == last', no_two_reads_agree),
    ('bit 15 is no test mode', 'GENMASK(15, 13)', 'GENMASK(14, 13)', no_two_reads_agree),
    ('an error is a value', AGREE, 'gig == last &&\n\t\t    !(gig & 0)', no_two_reads_agree),
    ('two reads only', 'DP83867_CTRL1000_READS\t\t4', 'DP83867_CTRL1000_READS\t\t2', one_bad_read_at_probe),
    ('an unread CTRL1000 fails the probe', 'when the port opens\\n");\n\t\treturn 0;', 'when the port opens\\n");\n\t\treturn gig;',
     no_two_reads_agree),
    ('the attach does not look at CTRL1000', ' && gig == dp->boot_ctrl1000 &&', ' &&', one_bad_read_at_the_attach),
    ('the attach looks at the offer only', 'gig == dp->boot_ctrl1000', '(gig & 0x300) == 0x200', another_role_at_the_attach),
    ('the attach looks at the high byte only', 'gig == dp->boot_ctrl1000', '(gig >> 8) == (dp->boot_ctrl1000 >> 8)',
     changed_before_the_attach),
    *((f'the attach does not look at CTRL1000 bit {bit}', 'gig == dp->boot_ctrl1000', f'(gig & ~BIT({bit})) == (dp->boot_ctrl1000 & ~BIT({bit}))',
       changed_before_the_attach) for bit in (15, 14, 13, 12, 11, 10, 9, 8)),
    *((f'the attach does not look at {bit}', 'bmcr & (BMCR_RESET | BMCR_PDOWN | BMCR_ISOLATE | BMCR_ANENABLE)',
       f'bmcr & ~{bit} & (BMCR_RESET | BMCR_PDOWN | BMCR_ISOLATE | BMCR_ANENABLE)', changed_before_the_attach)
      for bit in ('BMCR_RESET', 'BMCR_PDOWN', 'BMCR_ISOLATE')),
    ('the half duplex offer stays', '(gig & ~ADVERTISE_1000HALF)', '(gig)', good_reads),
    ('trained for each attach', '\t\tdp->boot_training = false;\n', '', good_reads),
)

with tempfile.TemporaryDirectory() as work:
    driver = build(work, 'driver', source)
    for case in CASES:
        case(driver)
        print(f'PASS {" ".join(case.__name__.split("_"))}: {case.__doc__}')
    for number, (what, old, new, case) in enumerate(MUTANTS):
        assert source.count(old) == 1, what
        try:
            case(build(work, f'mutant-{number}', source.replace(old, new)))
        except AssertionError:
            continue
        sys.exit(f'FAIL the mutant "{what}" passes {case.__name__}')
    print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
