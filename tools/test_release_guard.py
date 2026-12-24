#!/usr/bin/env python3
"""make release (tools/release.sh, tools/release_guard.py), run for real on stand-ins.

A stand-in BSP, Buildroot and kernel, each a git checkout, and stand-in build scripts that log each step and
the environment it sees. A refused release stops before the step it guards. One case per guarantee:
(a) nothing of the caller's environment or command line but the release's inputs; (b) an output folder of its
own; (c) clean checkouts at their pins; (d) packaging takes this run's Buildroot tools.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import release_guard  # noqa: E402

GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']
MAKE = shutil.which('make')
COPIED = ('Makefile', 'VERSION', '.gitignore', 'tools/version.py', 'tools/release.sh', 'tools/release_guard.py',
          'tools/check_image_files.py', 'tools/public_receipt.py', 'tools/check_privacy.py',
          'tools/release_packages.py', 'tools/release-packages.txt', 'tools/check-host-python.sh')

# The kernel and bundle steps: log the step and the environment; config clones the stand-in kernel into an
# empty linux/ (at T/kernel-rev when that exists); build stages its modules, where the package check reads them;
# bundle logs the rauc it would run, and ends the run.
SCRIPT = r'''#!/bin/bash
T=$(cd "$(dirname "$0")/.." && pwd)
echo "$1" >> "$T/log"
env | cut -d= -f1 | sort > "$T/env-$1"
printf %s "${MAKEOVERRIDES-}" > "$T/overrides-$1"
case $1 in
config) [ -n "$(ls -A linux 2>/dev/null)" ] || git clone -q "$T/kernel" linux
	[ ! -e "$T/kernel-rev" ] || git -C linux checkout -q "$(cat "$T/kernel-rev")" ;;
build) mkdir -p "$T/bsp/@STAGE@/lib/modules/7.1.0"
	: > "$T/bsp/@STAGE@/lib/modules/7.1.0/modules.order" ;;
bundle) PATH="$BR_HOST/bin:$PATH" command -v rauc > "$T/bundle-rauc"; exit 3 ;;
esac
'''
# A stand-in Buildroot: the defconfig (with the host Python options make rootfs checks) and the build log; the build logs its environment and puts the
# packaging tools in host/bin, but not those named in T/notools, and links those in T/linktools to T/elsewhere.
# Its root file system is busybox's one file, as its file list says, and T/stray too when that exists.
BUILDROOT = r'''T := $(abspath $(CURDIR)/..)
HOST_PYTHON := BR2_PACKAGE_HOST_PYTHON3 BR2_PACKAGE_HOST_PYTHON3_BZIP2 BR2_PACKAGE_HOST_PYTHON3_XZ
all:
	@echo buildroot >> $(T)/log
	@env | cut -d= -f1 | sort > $(T)/env-buildroot
	@printf %s "$${MAKEOVERRIDES-}" > $(T)/overrides-buildroot
	@mkdir -p $(O)/host/bin
	@for t in rauc mksquashfs unsquashfs mkimage dtc genimage; do \
		if grep -qx $$t $(T)/notools 2>/dev/null; then :; \
		elif grep -qx $$t $(T)/linktools 2>/dev/null; then ln -s $(T)/elsewhere/$$t $(O)/host/bin/$$t; \
		else printf '#!/bin/sh\n' > $(O)/host/bin/$$t; chmod +x $(O)/host/bin/$$t; fi; done
	@mkdir -p $(O)/build $(O)/images $(O)/target/bin
	@printf 'busybox,./bin/busybox\n' > $(O)/build/packages-file-list.txt
	@printf 'busybox\n' > $(O)/target/bin/busybox
	@if [ -e $(T)/stray ]; then mkdir -p $(O)/target/opt && cp $(T)/stray $(O)/target/opt/stray; fi
	@tar -C $(O)/target -czf $(O)/images/rootfs.tar.gz .
%_defconfig:
	@echo defconfig >> $(T)/log
	@mkdir -p $(O)
	@{ echo BR2_PACKAGE_BUSYBOX=y; printf '%s=y\n' $(HOST_PYTHON); cat $(T)/dot-config 2>/dev/null || :; } > $(O)/.config
'''
# the PB2's stage, where the stand-in kernel build puts its modules for the package check
STAGE = subprocess.run(['sh', str(ROOT / 'tools/board-conf.sh'), 'pb2', 'STAGE_DIR'], capture_output=True, text=True,
                       check=True).stdout.strip()
SCRIPT = SCRIPT.replace('@STAGE@', STAGE)
KERNEL_STEPS = ['config', 'dtb', 'build']
LOADER_FILES = ('tiboot3.bin', 'tispl.bin', 'u-boot.img')
CLEAN = KERNEL_STEPS + ['defconfig', 'buildroot', 'bundle']
# What the build steps may see besides the release's inputs: make's and the shell's own, the kernel
# recipe's BOARD, and what release.sh and the rootfs recipe give make on its command line.
STEP_EXTRA = {'MAKEFLAGS', 'MAKELEVEL', 'MFLAGS', 'MAKE_TERMOUT', 'MAKE_TERMERR', 'MAKEOVERRIDES', 'BOARD', 'BR_SRC',
              'BR_OUT', 'BR_HOST', 'BR_JOBS', 'LOADERS', 'O', 'BR2_JLEVEL', 'ROOTTAR'}
# GNU make 4.3 (Ubuntu 24.04's) exports MAKEOVERRIDES to the recipes of a make given variables on its command
# line, as this reference to them, never a value of its own; make 4.4 does not export it. The BSP's Makefile
# clears it for its own recipes (MAKEOVERRIDES :=), so on 4.3 only the Buildroot make's recipe holds it.
MAKE_OVERRIDES = '${-*-command-variables-*-}'


# the status the guard reads (release_guard.status): it shows none of these hidden changes
STATUS = ('status', '--porcelain', '--ignored', '--untracked-files=all', '--ignore-submodules=all')


def git(folder, *args):
    return subprocess.run([*GIT, '-C', str(folder), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(folder, message='c'):
    git(folder, 'add', '-A')
    git(folder, 'commit', '-qm', message)
    return git(folder, 'rev-parse', 'HEAD')


def caller_env(**extra):
    """The test runner's environment, less a parent make's: make check runs these tests."""
    env = {k: v for k, v in os.environ.items() if k not in ('MAKEFLAGS', 'MAKELEVEL', 'MFLAGS', 'MAKEOVERRIDES')}
    env.update(extra)
    return env


class ReleaseTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = Path(self.tmp.name).resolve()
        # the kernel, at two commits
        kernel = t / 'kernel'
        subprocess.run([*GIT, 'init', '-q', str(kernel)], check=True)
        (kernel / 'Makefile').write_text('v1\n')
        self.kernel_old = commit(kernel)
        (kernel / 'Makefile').write_text('v2\n')
        self.kernel_rev = commit(kernel)
        # Buildroot
        self.br = t / 'br'
        subprocess.run([*GIT, 'init', '-q', str(self.br)], check=True)
        (self.br / 'Makefile').write_text(BUILDROOT)
        (self.br / '.gitignore').write_text('/dl/\n/output/\n')
        (self.br / 'package/stress-ng').mkdir(parents=True)
        (self.br / 'package/stress-ng/stress-ng.mk').write_text('\n')
        self.br_rev = commit(self.br)
        # the BSP, with linux as a gitlink to a commit that is not the pin, as in the real tree
        self.bsp = t / 'bsp'
        (self.bsp / 'tools').mkdir(parents=True)
        subprocess.run([*GIT, 'init', '-q', str(self.bsp)], check=True)
        for name in COPIED:
            (self.bsp / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.bsp / name)
        for name in ('build-tdm8-uac2-pb2.sh', 'build-tdm8-uac2-sk.sh'):
            (self.bsp / name).write_text(SCRIPT)
            (self.bsp / name).chmod(0o755)
        (self.bsp / 'buildroot.pin').write_text(f'BUILDROOT_REV={self.br_rev}\n')
        # each board's stand-in loaders, outside the checkouts, and the BSP's lists that pin them
        self.pb2_loaders, self.sk_loaders = t / 'loaders-pb2', t / 'loaders-sk'
        for board, folder in (('pb2', self.pb2_loaders), ('sk', self.sk_loaders)):
            folder.mkdir()
            sums = []
            for name in LOADER_FILES:
                data = f'{board} {name}'.encode()
                (folder / name).write_bytes(data)
                sums.append(f'{hashlib.sha256(data).hexdigest()}  {name}\n')
            (self.bsp / 'res/sdcard').mkdir(parents=True, exist_ok=True)
            (self.bsp / f'res/sdcard/{board}-loaders.sha256').write_text(''.join(sums))
        (self.bsp / 'linux.pin').write_text(f'KERNEL_TAG=v7.1\nKERNEL_REV={self.kernel_rev}\n')
        commit(self.bsp)
        git(self.bsp, 'update-index', '--add', '--cacheinfo', f'160000,{self.kernel_old},linux')
        git(self.bsp, 'commit', '-qm', 'linux')
        self.root = t / 'release'
        self.log = t / 'log'

    def tearDown(self):
        self.tmp.cleanup()

    def release(self, *args, env=None):
        run = subprocess.run([MAKE, '--no-print-directory', 'release', f'LOADERS={self.pb2_loaders}',
                              f'SK_LOADERS={self.sk_loaders}', f'BR_SRC={self.br}',
                              f'KL_RELEASE_ROOT={self.root}', *args], cwd=self.bsp, text=True,
                             capture_output=True, env=env or caller_env())
        steps = self.log.read_text().splitlines() if self.log.exists() else []
        return run, steps

    def refused(self, message, steps_before, *args, env=None):
        run, steps = self.release(*args, env=env)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(message, run.stderr)
        self.assertEqual(steps, CLEAN[:steps_before], run.stderr)
        return run

    def outputs(self):
        return sorted(self.root.glob('buildroot-*')) if self.root.exists() else []

    def seen(self, step):
        return set((self.t / f'env-{step}').read_text().split())

    def test_a_clean_release(self):
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)
        [out] = self.outputs()
        state = json.loads((out / 'kl-release-checkouts.json').read_text())
        self.assertEqual(state['bsp']['head'], git(self.bsp, 'rev-parse', 'HEAD'))
        self.assertEqual(state['buildroot']['head'], self.br_rev)
        self.assertIsNone(state['kernel']['head'])
        for name in ('bsp', 'buildroot'):
            self.assertEqual(state[name]['index']['skip_worktree_or_assume_unchanged'], [])
            self.assertFalse(state[name]['index']['sparse_checkout'])
            self.assertGreater(state[name]['index']['entries'], 0)
        self.assertEqual((self.t / 'bundle-rauc').read_text().strip(), str(out / 'host/bin/rauc'))
        # the loaders as the check found them, by board and pinned name, for the receipt
        loaders = json.loads((out / 'kl-release-loaders.json').read_text())
        self.assertEqual(loaders, {board: {'folder': str(folder), 'files': {
            name: hashlib.sha256(f'{board} {name}'.encode()).hexdigest() for name in LOADER_FILES}}
            for board, folder in (('pb2', self.pb2_loaders), ('sk', self.sk_loaders))})

    def test_a_release_needs_the_sk_loaders(self):
        # a release publishes the SK card (docs/start-here.md): without its loaders, nothing is built
        run = subprocess.run([MAKE, '--no-print-directory', 'release', f'LOADERS={self.pb2_loaders}',
                              f'BR_SRC={self.br}', f'KL_RELEASE_ROOT={self.root}'], cwd=self.bsp, text=True,
                             capture_output=True, env=caller_env())
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('a release publishes the SK card', run.stderr)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.outputs(), [])

    def test_each_boards_loaders_are_the_pinned_ones_before_the_build(self):
        # a card step an hour in would refuse them: the release stops before it builds anything
        for board, folder in (('LOADERS', self.pb2_loaders), ('SK_LOADERS', self.sk_loaders)):
            listing = 'pb2' if board == 'LOADERS' else 'sk'
            with self.subTest(board=board, broken='changed'):
                kept = (folder / 'tispl.bin').read_bytes()
                (folder / 'tispl.bin').write_bytes(kept + b'x')
                self.refused(f'{board}: tispl.bin is not the one res/sdcard/{listing}-loaders.sha256 pins', 0)
                (folder / 'tispl.bin').write_bytes(kept)
            with self.subTest(board=board, broken='missing'):
                (folder / 'u-boot.img').rename(self.t / 'kept')
                self.refused(f'{board}: no file u-boot.img in {folder}', 0)
                (self.t / 'kept').rename(folder / 'u-boot.img')
        self.assertEqual(self.outputs(), [])

    # (a) the environment and the command line
    def test_the_callers_environment_reaches_no_step(self):
        evil = self.t / 'evil'
        evil.mkdir()
        (evil / 'rauc').write_text('#!/bin/sh\n')
        (evil / 'rauc').chmod(0o755)
        junk = {'HOSTCC': 'ccache disable=false gcc', 'HOSTCC_NOCCACHE': 'ccache gcc', 'BR2_CCACHE': 'y',
                'FLEXPTP_GPTP_OVERRIDE_SRCDIR': '/old/flexptp', 'ROOT_OVERLAY': str(self.t / 'overlay'),
                'BR_HOST': str(self.t / 'old/host'), 'BR_OUT': str(self.t / 'old'), 'KSRC': '/old/linux',
                'KL_MODDIR': 'none', 'KL_MODDIR_OPTIONAL': '1', 'KL_KERNEL_TREE': '/old', 'KCFLAGS': '-O0',
                'SOURCE_DATE_EPOCH': '1', 'KL_DEVELOPER': '1', 'BR_PER_PACKAGE': '0', 'MAKEOVERRIDES': 'BR2_CCACHE=y',
                'PATH': f'{evil}:{os.environ["PATH"]}'}
        run, steps = self.release(env=caller_env(**junk))
        self.assertEqual(steps, CLEAN, run.stderr)
        allowed = set(release_guard.FIXED) | set(release_guard.INPUTS) | set(release_guard.SHELL) | STEP_EXTRA
        for step in ('config', 'buildroot', 'bundle'):
            self.assertLessEqual(self.seen(step), allowed, step)
            if 'MAKEOVERRIDES' in self.seen(step):
                self.assertEqual((self.t / f'overrides-{step}').read_text(), MAKE_OVERRIDES, step)
        [out] = self.outputs()
        self.assertEqual((self.t / 'bundle-rauc').read_text().strip(), str(out / 'host/bin/rauc'))
        self.assertFalse((self.t / 'old').exists())

    def test_the_command_line_takes_only_the_inputs(self):
        for arg in ('BR_OUT=/x', 'BR_HOST=/x/host', 'KSRC=/x', 'KL_MODDIR=none', 'BR2_CCACHE=y', 'HOSTCC=ccache gcc',
                    'ROOT_OVERLAY=/x', 'MAKE=/x/make', 'IMAGES=/x', 'KL_DEVELOPER=1', 'BR_PER_PACKAGE=0',
                    'FLEXPTP_GPTP_OVERRIDE_SRCDIR=/x', 'CCACHE_DISABLE='):
            self.refused(f'make release: {arg.split("=")[0]} on the command line', 0, arg)
        self.assertEqual(self.outputs(), [])
        # the inputs themselves
        run, steps = self.release('BR_JOBS=2', f'RAUC_KEY={self.t}/key', 'TZ=UTC')
        self.assertEqual(steps, CLEAN, run.stderr)

    def test_release_sh_alone_refuses_a_callers_environment(self):
        run = subprocess.run(['bash', 'tools/release.sh'], cwd=self.bsp, capture_output=True, text=True,
                             env=caller_env(LOADERS='/L', BR_SRC=str(self.br), KL_RELEASE_ROOT=str(self.root),
                                            HOSTCC='ccache gcc'))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('not a release input', run.stderr)
        self.assertIn('HOSTCC', run.stderr)
        self.assertFalse(self.log.exists())

    def test_a_job_count_that_is_not_one(self):
        self.refused("BR_JOBS='x' is not a number of jobs", 0, 'BR_JOBS=x')

    # (b) the output folder
    def test_each_release_makes_its_own_output_folder(self):
        (self.root / 'buildroot-used/build/flexptp-gptp-old').mkdir(parents=True)
        self.release()
        self.log.unlink()
        # a release takes a clean checkout: the first one's staged kernel goes, as git clean -xdf would take it
        shutil.rmtree(self.bsp / STAGE)
        self.release()
        outputs = [p for p in self.outputs() if p.name != 'buildroot-used']
        self.assertEqual(len(outputs), 2)
        for out in outputs:
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ['.config', 'build', 'host', 'images', 'kl-release-checkouts.json',
                              'kl-release-loaders.json', 'target'])

    def test_a_release_root_inside_a_checkout(self):
        self.refused('is inside the BSP checkout', 0, f'KL_RELEASE_ROOT={self.bsp}/out')
        self.refused('is inside BR_SRC', 0, f'KL_RELEASE_ROOT={self.br}/out')

    # (c) clean checkouts at their pins
    def test_the_bsp_checkout_must_be_clean(self):
        for path, content in (('stray.patch', 'x'), ('buildroot.pin', None), ('images/old.raucb', 'x'),
                              ('.kstage-old/lib/modules/7.0.0-old/m.ko', 'x')):
            p = self.bsp / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content if content is not None else p.read_text() + '# changed\n')
            self.refused('is not a clean checkout', 0)
            git(self.bsp, 'checkout', '-q', '--', '.')
            git(self.bsp, 'clean', '-qfdx')
        # Python's byte code is no change
        (self.bsp / 'tools/__pycache__').mkdir()
        (self.bsp / 'tools/__pycache__/version.cpython-313.pyc').write_text('x')
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)

    def test_the_buildroot_checkout_must_be_clean_and_at_the_pin(self):
        patch = self.br / 'package/stress-ng/0099-local.patch'
        patch.write_text('x')
        self.refused('is not a clean checkout (?? package/stress-ng/0099-local.patch)', 0)
        patch.unlink()
        (self.br / 'output').mkdir()
        (self.br / 'output/.config').write_text('x')
        self.refused('is not a clean checkout (!! output/.config)', 0)
        shutil.rmtree(self.br / 'output')
        (self.br / 'Makefile').write_text(BUILDROOT + '\n')
        commit(self.br)
        self.refused('not at buildroot.pin', 0)
        git(self.br, 'checkout', '-q', self.br_rev)
        # the download cache is no change
        (self.br / 'dl').mkdir()
        (self.br / 'dl/pkg.tar.gz').write_text('x')
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)

    def test_the_kernel_checkout_must_be_clean_and_at_the_pin(self):
        linux = self.bsp / 'linux'
        subprocess.run([*GIT, 'clone', '-q', str(self.t / 'kernel'), str(linux)], check=True)
        git(linux, 'checkout', '-q', self.kernel_old)
        self.refused('not at linux.pin', 0)
        git(linux, 'checkout', '-q', self.kernel_rev)
        (linux / '.config').write_text('x')
        self.refused('is not a clean checkout', 0)
        (linux / '.config').unlink()
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)

    def test_a_dashboard_package_in_the_configuration_stops_before_the_build(self):
        # the configuration Buildroot resolved (a select, a --enable), not only the defconfig's lines
        (self.t / 'dot-config').write_text('BR2_PACKAGE_NGINX=y\n')
        run, steps = self.release()
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('BR2_PACKAGE_NGINX: names nginx', run.stdout)
        self.assertEqual(steps, CLEAN[:len(KERNEL_STEPS) + 1], run.stderr)     # the defconfig, never the build

    def test_a_kernel_cloned_at_another_commit_stops_before_the_root_file_system(self):
        (self.t / 'kernel-rev').write_text(self.kernel_old)
        self.refused('not at linux.pin', 3)

    # a tracked file git status does not show (skip-worktree, assume-unchanged, sparse checkout)
    def test_a_changed_bsp_file_hidden_by_skip_worktree(self):
        (self.bsp / 'VERSION').write_text('9.9.9\n')
        git(self.bsp, 'update-index', '--skip-worktree', 'VERSION')
        self.assertEqual(git(self.bsp, *STATUS), '')
        self.refused('hides tracked files from git status (S VERSION)', 0)

    def test_a_changed_buildroot_recipe_hidden_by_assume_unchanged(self):
        (self.br / 'package/stress-ng/stress-ng.mk').write_text('STRESS_NG_VERSION = old\n')
        git(self.br, 'update-index', '--assume-unchanged', 'package/stress-ng/stress-ng.mk')
        self.assertEqual(git(self.br, *STATUS), '')
        self.refused('hides tracked files from git status (h package/stress-ng/stress-ng.mk)', 0)

    def test_a_sparse_bsp_checkout(self):
        git(self.bsp, 'sparse-checkout', 'set', '--no-cone', '/*', '!/linux.pin')
        self.assertFalse((self.bsp / 'linux.pin').exists())
        self.assertEqual(git(self.bsp, *STATUS), '')
        run = self.refused('hides tracked files from git status (core.sparseCheckout=true, ', 0)
        self.assertIn('S linux.pin', run.stderr)

    def test_a_checkout_complete_again_after_sparse(self):
        git(self.bsp, 'sparse-checkout', 'set', '--no-cone', '/*', '!/linux.pin')
        git(self.bsp, 'sparse-checkout', 'disable')
        self.assertTrue((self.bsp / 'linux.pin').exists())
        self.assertTrue((Path(git(self.bsp, 'rev-parse', '--absolute-git-dir')) / 'info/sparse-checkout').exists())
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)

    def test_a_changed_executable_bit_hidden_by_filemode(self):
        for folder, path in ((self.bsp, 'tools/release.sh'), (self.br, 'package/stress-ng/stress-ng.mk')):
            file = folder / path
            mode = file.stat().st_mode
            git(folder, 'config', 'core.fileMode', 'false')
            file.chmod(mode ^ 0o111)
            self.assertEqual(git(folder, *STATUS), '')
            self.refused(f'is not a clean checkout ( M {path})', 0)
            file.chmod(mode)
        run, steps = self.release()
        self.assertEqual(steps, CLEAN, run.stderr)

    # (d) this run's tools
    def test_a_file_no_package_accounts_for_stops_before_the_bundle(self):
        (self.t / 'stray').write_text('x')
        self.refused('/opt/stray: no package lists it', CLEAN.index('bundle'))

    def test_packaging_takes_this_runs_tools_only(self):
        (self.t / 'notools').write_text('genimage\n')
        self.refused('not there: genimage', 5)

    def test_packaging_takes_no_tool_linked_from_another_tree(self):
        elsewhere = self.t / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'rauc').write_text('#!/bin/sh\n')
        (elsewhere / 'rauc').chmod(0o755)
        (self.t / 'linktools').write_text('rauc\n')
        run = self.refused('not there: rauc (', 5)
        [out] = self.outputs()
        self.assertIn(f'rauc ({out.resolve()}/host/bin/rauc -> {elsewhere.resolve()}/rauc)', run.stderr)


class SameValues(unittest.TestCase):

    def test_release_sh_sets_the_fixed_environment(self):
        text = (ROOT / 'tools/release.sh').read_text()
        fixed = ' '.join(f'{k}={v}' for k, v in release_guard.FIXED.items())
        self.assertIn(f'export {fixed}\n', text)

    def test_the_container_recipe_mounts_and_passes_both_boards_loaders(self):
        # a release stops without SK_LOADERS, and a folder the container does not mount looks empty in it
        recipes = {'docs/build/container.md': ('"LOADER_DIR SK_LOADER_DIR"', 'SK_LOADERS=SK_LOADER_DIR'),
                   'tools/in-container.sh': ('"/abs/pb2-loaders /abs/sk-loaders"', 'SK_LOADERS=/abs/sk-loaders')}
        for path, (mounts, passed) in recipes.items():
            with self.subTest(path=path):
                text = (ROOT / path).read_text()
                command = text[text.index('CONTAINER_MOUNTS='):text.index('make release')]
                self.assertIn(f'CONTAINER_MOUNTS={mounts}', command)
                line = text[text.index('make release'):].split('\n', 1)[0]
                self.assertIn(passed, line)

    def test_the_makefile_passes_the_inputs(self):
        text = (ROOT / 'Makefile').read_text()
        for name in release_guard.INPUTS:
            self.assertIn(name, text)

    def test_the_kernel_pin_names_the_scripts_tag(self):
        script = (ROOT / 'build-tdm8-uac2-pb2.sh').read_text()
        self.assertIn(f'KVER="${{KVER:-{release_guard.pin("linux.pin", "KERNEL_TAG")}}}"', script)

    def test_the_kernel_gitlink_is_the_pin(self):
        entry = subprocess.run(['git', 'ls-files', '-s', 'linux'], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(entry.stdout.split()[1], release_guard.pin('linux.pin', 'KERNEL_REV'))


if __name__ == '__main__':
    unittest.main()
