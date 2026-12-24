#!/usr/bin/env python3
"""The common trees load in order and apply their logic once (common/README.md).

A stand-in Buildroot includes the real common/kl-common and common/kl-common-end around a stand-in SoC tree, in
the order Buildroot's Makefile does, and prints what they set. The SoC tree's last recipes are a CMake package
named flexptp-gptp and an autotools package, as in br2-external: a loop over every package that ran before them
would miss them. tools/proof/hooks.py compares the same lists in the real Buildroot, base against candidate.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMON, END = ROOT / 'common/kl-common', ROOT / 'common/kl-common-end'
GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']

# Buildroot's part: its packages, then .br2-external.mk's names and paths, then every tree's external.mk in order.
BUILDROOT = r'''
UPPERCASE = $(shell echo '$(1)' | tr 'a-z-' 'A-Z_')
TOPDIR := $(CURDIR)
SED := sed -i -e
define sep


endef
BR2_REPRODUCIBLE := y
BR2_PER_PACKAGE_DIRECTORIES := y
BR2_PACKAGE_UTIL_LINUX := y
BR2_PACKAGE_UTIL_LINUX_LIBS := y
BR2_PACKAGE_STRESS_NG := y
BR2_PACKAGE_ZLIB := y
STRESS_NG_TARGET_CONFIGURE := stress-ng-configured
# a Buildroot autotools package, a host one and a meson one
PACKAGES := zlib host-zlib rauc
ZLIB_TYPE := target
ZLIB_LIBTOOL_PATCH := YES
HOST_ZLIB_TYPE := host
HOST_ZLIB_LIBTOOL_PATCH := YES
RAUC_TYPE := target
RAUC_CONF_OPTS := -Dnetwork=false
include trees.mk
$(foreach mk,$(BR2_EXTERNAL_MKS),$(eval include $(mk)))
show:
	@echo 'ZLIB_HOOKS=$(ZLIB_POST_CONFIGURE_HOOKS)'
	@echo 'HOST_ZLIB_HOOKS=$(HOST_ZLIB_POST_CONFIGURE_HOOKS)'
	@echo 'FLEXPTP_GPTP_CONF_OPTS=$(FLEXPTP_GPTP_CONF_OPTS)'
	@echo 'SOC_AUTOTOOLS_HOOKS=$(SOC_AUTOTOOLS_POST_CONFIGURE_HOOKS)'
	@echo 'RAUC_CONF_OPTS=$(RAUC_CONF_OPTS)'
	@echo 'HOST_RAUC_CONF_OPTS=$(HOST_RAUC_CONF_OPTS)'
	@echo 'STRESS_NG_DEPENDENCIES=$(STRESS_NG_DEPENDENCIES)'
	@echo 'TARGET_FINALIZE_HOOKS=$(TARGET_FINALIZE_HOOKS)'
	@echo 'SOURCE_DATE_EPOCH=$(SOURCE_DATE_EPOCH)'
	@echo 'KL_BSP_ROOT=$(KL_BSP_ROOT)'
	@echo 'BASH_HOOKS=$(BASH_POST_PATCH_HOOKS)'
# bash's patch step, its directory as Buildroot's: the build directory of the package
bash/.stamp_patched:
	$(foreach hook,$(BASH_POST_PATCH_HOOKS),$(call $(hook))$(sep))
'''
# A stand-in SoC tree: its recipes come last, after both common trees' Buildroot packages.
SOC = r'''
PACKAGES += flexptp-gptp soc-autotools
FLEXPTP_GPTP_TYPE := target
FLEXPTP_GPTP_GENERATOR := Unix Makefiles
FLEXPTP_GPTP_CONF_OPTS := -DMILAN=ON
SOC_AUTOTOOLS_TYPE := target
SOC_AUTOTOOLS_LIBTOOL_PATCH := NO
SOC_AUTOTOOLS_POST_CONFIGURE_HOOKS := SOC_OWN_HOOK
KL_COMMON_FIXES += {fixes}
'''

# The lines of bash 5.2.37's builtins/psize.sh around its probe of the host's pipe.
BASH_PROBE = './psize.aux 2>"$TMPFILE" | sleep 3'
PSIZE = '''$used_mktemp || rm -f "$TMPFILE"

{probe}

if [ -s "$TMPFILE" ]; then
	echo "#define PIPESIZE `cat "$TMPFILE"`"
'''


class Trees:
    """One stand-in build: a Buildroot checkout at its BSP's pin, a BSP root, an SoC tree."""

    def __init__(self, tmp):
        self.t = Path(tmp)
        self.br, self.bsp, self.soc, self.other = (self.t / n for n in ('buildroot', 'bsp', 'soc', 'other'))
        for d in (self.br, self.bsp / 'tools', self.soc, self.other):
            d.mkdir(parents=True)
        # KL_MILAN or another tree: no recipes of its own here
        (self.other / 'external.mk').write_text('')
        (self.br / 'Makefile').write_text(BUILDROOT)
        subprocess.run([*GIT, 'init', '-q', str(self.br)], check=True)
        subprocess.run([*GIT, '-C', str(self.br), 'add', 'Makefile'], check=True)
        subprocess.run([*GIT, '-C', str(self.br), 'commit', '-qm', 'pin'], check=True)
        rev = subprocess.run(['git', '-C', str(self.br), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                             check=True).stdout.strip()
        (self.bsp / 'buildroot.pin').write_text(f'BUILDROOT_REV={rev}\n')
        (self.bsp / 'VERSION').write_text('1.0.0\n')
        # the common version tool dates the build by this commit
        subprocess.run([*GIT, 'init', '-q', str(self.bsp)], check=True)
        subprocess.run([*GIT, '-C', str(self.bsp), 'add', '-A'], check=True)
        subprocess.run([*GIT, '-C', str(self.bsp), 'commit', '-qm', 'bsp'], check=True,
                       env=dict(os.environ, GIT_COMMITTER_DATE='@1234567890 +0000'))

    def run(self, names=('KL_COMMON', 'KL_AM62X', 'KL_COMMON_END'),
            fixes='bash-pipesize rauc-no-pkcs11 stress-ng-libs util-linux-libs', root=None, extra=(), goal='show'):
        paths = {'KL_COMMON': COMMON, 'KL_COMMON_END': END, 'KL_AM62X': self.soc, 'KL_MILAN': self.other,
                 'KL_OTHER': self.other}
        (self.soc / 'external.mk').write_text(SOC.format(fixes=fixes))
        lines = [f'BR2_EXTERNAL_NAMES += {n}\nBR2_EXTERNAL_MKS += {paths[n]}/external.mk\n'
                 f'BR2_EXTERNAL_{n}_PATH = {paths[n]}\n' for n in names]
        (self.br / 'trees.mk').write_text('BR2_EXTERNAL_NAMES :=\nBR2_EXTERNAL_MKS :=\n' + ''.join(lines) +
                                          ''.join(f'BR2_EXTERNAL_MKS += {e}\n' for e in extra))
        root = str(self.bsp) if root is None else root
        run = subprocess.run(['make', '-s', '-C', str(self.br), goal, f'KL_BSP_ROOT={root}'],
                             capture_output=True, text=True)
        values = dict(line.split('=', 1) for line in run.stdout.splitlines() if '=' in line)
        return run, values


class HookTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.trees = Trees(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def applied(self, **kw):
        run, values = self.trees.run(**kw)
        self.assertEqual(run.returncode, 0, run.stderr)
        return values

    def refused(self, message, **kw):
        run, _ = self.trees.run(**kw)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(message, run.stderr)

    def test_the_last_trees_recipes_take_the_hooks(self):
        values = self.applied()
        # flexptp-gptp is a CMake recipe of the SoC tree, loaded after KL_COMMON
        self.assertEqual(values['FLEXPTP_GPTP_CONF_OPTS'], '-DMILAN=ON -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON')
        self.assertEqual(values['SOC_AUTOTOOLS_HOOKS'], 'SOC_OWN_HOOK KL_LIBTOOL_NO_BUILD_RPATH')
        self.assertEqual(values['ZLIB_HOOKS'], 'KL_LIBTOOL_NO_BUILD_RPATH')
        # target packages only
        self.assertEqual(values['HOST_ZLIB_HOOKS'], '')
        self.assertEqual(values['SOURCE_DATE_EPOCH'], '1234567890')

    def test_with_kl_milan_before_the_soc_tree(self):
        values = self.applied(names=('KL_COMMON', 'KL_MILAN', 'KL_AM62X', 'KL_COMMON_END'))
        self.assertEqual(values['FLEXPTP_GPTP_CONF_OPTS'], '-DMILAN=ON -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON')

    def test_the_fixes_are_the_soc_trees_switches(self):
        values = self.applied()
        self.assertEqual(values['RAUC_CONF_OPTS'], '-Dnetwork=false -Dpkcs11_engine=false')
        self.assertEqual(values['HOST_RAUC_CONF_OPTS'], '-Dpkcs11_engine=false')
        self.assertEqual(values['STRESS_NG_DEPENDENCIES'].split(), ['zlib'])
        self.assertEqual(values['TARGET_FINALIZE_HOOKS'], 'KL_UTIL_LINUX_LIBS_FROM_UTIL_LINUX')
        self.assertEqual(values['BASH_HOOKS'], 'KL_BASH_PIPESIZE')
        values = self.applied(fixes='')
        self.assertEqual(values['BASH_HOOKS'], '')
        self.assertEqual(values['RAUC_CONF_OPTS'], '-Dnetwork=false')
        self.assertEqual(values['STRESS_NG_DEPENDENCIES'].split(), [])
        self.assertEqual(values['TARGET_FINALIZE_HOOKS'], '')
        self.refused('unknown fix "rauc-pkcs11"', fixes='rauc-pkcs11')

    def patched_probe(self, probe):
        """Run bash's patch step on a psize.sh whose probe line is PROBE; give the step and the file."""
        script = self.trees.br / 'bash/builtins/psize.sh'
        script.parent.mkdir(parents=True)
        script.write_text(PSIZE.format(probe=probe))
        run, _ = self.trees.run(goal='bash/.stamp_patched')
        return run, script.read_text()

    def test_bash_takes_the_targets_pipe_size(self):
        run, text = self.patched_probe(BASH_PROBE)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(text, PSIZE.format(probe='echo 65536 >"$TMPFILE"'))

    def test_a_new_bash_probe_fails_the_build(self):
        # bash 5.2.37's probe with another wait: the fix would leave the host's answer in place
        run, text = self.patched_probe(BASH_PROBE.replace('sleep 3', 'sleep 5'))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('psize.aux', text)

    def test_no_closing_tree(self):
        self.refused('KL_COMMON loads first and KL_COMMON_END last', names=('KL_COMMON', 'KL_AM62X'))

    def test_a_second_application(self):
        self.refused('applied a second time', extra=(f'{END}/external.mk',))

    def test_the_order(self):
        self.refused('KL_COMMON loads first', names=('KL_AM62X', 'KL_COMMON', 'KL_COMMON_END'))
        self.refused('one SoC tree goes between', names=('KL_COMMON', 'KL_COMMON_END'))
        self.refused('only KL_MILAN may load before the SoC tree',
                     names=('KL_COMMON', 'KL_OTHER', 'KL_AM62X', 'KL_COMMON_END'))

    def test_the_bsp_root(self):
        self.refused('KL_BSP_ROOT is "": build through the BSP', root='')
        self.refused('KL_BSP_ROOT is "bsp"', root='bsp')
        self.refused('holds no VERSION: not a BSP root', root=str(self.trees.t))
        self.assertEqual(self.applied()['KL_BSP_ROOT'], str(self.trees.bsp))

    def test_only_the_pinned_buildroot(self):
        (self.trees.bsp / 'buildroot.pin').write_text('BUILDROOT_REV=0000\n')
        self.refused('not at 0000 as buildroot.pin requires')


class SocTreeTests(unittest.TestCase):
    """The real SoC tree, br2-external: its own recipes and hooks only, and no path out of itself."""

    def files(self):
        tree = ROOT / 'br2-external'
        return [p for p in tree.rglob('*') if p.is_file() and (p.suffix in ('.mk', '.in') or p.name == 'post-build.sh'
                                                               or p.name.endswith('defconfig'))]

    def test_no_loop_over_every_package(self):
        for path in self.files():
            text = path.read_text()
            self.assertNotIn('$(PACKAGES)', text, path)
            self.assertNotIn('KL_LIBTOOL_NO_BUILD_RPATH', text, path)
            self.assertNotIn('CMAKE_BUILD_WITH_INSTALL_RPATH', text, path)

    def test_no_path_out_of_the_tree(self):
        # code, not prose: comments and Kconfig help may say where a file lives
        escape = re.compile(r'\.\./\.\.|_PATH\)/\.\.|\$HERE/\.\./\.\.')
        for path in self.files():
            for number, line in enumerate(path.read_text().splitlines(), 1):
                code = line.split('#', 1)[0]
                self.assertIsNone(escape.search(code), f'{path}:{number}: {line.strip()}')

    def test_it_needs_the_common_tree(self):
        self.assertIn('ifneq ($(KL_COMMON_DEFINED),y)', (ROOT / 'br2-external/external.mk').read_text())

    def test_a_board_script_refuses_no_root(self):
        # the shell reads the message of ${X:?message} for quotes: one apostrophe and the script does not parse
        scripts = [p for p in sorted((ROOT / 'br2-external/board').glob('*/post-build.sh'))
                   if 'KL_BSP_ROOT' in p.read_text()]
        self.assertEqual([p.parent.name for p in scripts], ['bb-pocketbeagle2', 'myir-am62x'])
        for path in scripts:
            with tempfile.TemporaryDirectory() as tmp:
                run = subprocess.run(['sh', str(path), tmp], capture_output=True, text=True,
                                     env={'PATH': '/usr/bin:/bin'})
            self.assertNotEqual(run.returncode, 0, path)
            self.assertIn('no KL_BSP_ROOT', run.stderr, path)


if __name__ == '__main__':
    unittest.main()
