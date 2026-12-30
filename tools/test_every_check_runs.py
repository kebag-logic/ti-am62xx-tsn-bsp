#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every test of the tree is run by CI, or is named in LEFT_OUT with the reason why not.

CI runs a fixed list, tools/local-ci.sh. A test that nobody adds to it never runs there, and nothing says so: it can
stop building, or guard nothing, for months. So this test starts from that list and follows what each command names:
the make targets with the targets they need, and the scripts that a script or a recipe starts. A C test is run where a
recipe or a script starts its program, one of its builds: to build it is not enough. What is not reached is a fault:

- a check or test target of one of the tree's Makefiles, but the root's: its targets call tools/local-ci.sh;
- a file whose name says that it is a test (TEST_NAME), or a script of milan-linux that runs one (run-*.sh).

It reads names, not what a script does with them: a name in a comment or in a docstring does not count, one in a message
does. Where several files have one name, the folder before it says which is meant. An entry of LEFT_OUT that CI
reaches, or that is gone, is a fault too.
"""
import ast
import functools
import os
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'tools/local-ci.sh').read_text()
TEST_NAME = re.compile(r'(test|check|selftest)[-_][\w.-]*\.(py|sh|c)$|(.*[-_])?(self)?test\.(py|sh)$')
PROGRAM = re.compile(r'/((?:test|check|selftest)[-_][\w-]*)(?![\w.-])')   # started: a path to it, with no ending
RUNNER = re.compile(r'milan-linux/tests/run-[\w.-]+\.sh$')
CHECK_TARGET = re.compile(r'(check|test)(-[\w-]+)?$')
# what a file starts is not followed here: the script to judge, read already; the two tests of it, whose strings are
# examples; and what builds an image or a card, which CI only reads
NOT_READ = re.compile(r'tools/(local-ci\.sh|test_every_check_runs\.py|test_local_ci_parts\.py)|build[\w-]*\.sh|res/sdcard/build-sdcard\.py')
# but for one step: CI patches its kernel with build-tdm8-uac2-pb2.sh shim, and that step runs tests too
KERNEL_BUILD = 'build-tdm8-uac2-pb2.sh'
BOARD = 'runs on a board, by its operator'
UBOOT = "needs U-Boot's sandbox, built from its own tree, and for one of them a card image"
# a file or a target ('FOLDER: TARGET') that CI does not run, and why
LEFT_OUT = {
    'host/telemetry/dashboards/test_port_change.py': 'needs a Prometheus server',
    'host/telemetry/test-netns.sh': "needs the whole telemetry kit's downloads: Prometheus and Grafana",
    'milan-linux/tests/run-loaded.sh': 'no test: a tool that runs one on busy CPUs',
    'milan-linux: check-compat': "needs the source and a build of a controller library (tests/milan-compat/README.md)",
    'milan-linux: check-milan-roundtrip': 'fails on a host without real-time scheduling, as its comment in the Makefile says',
    'res/ab/test-pb2-bootchooser.sh': UBOOT,
    'res/sdcard/test-sd-layout.py': 'each card build runs it, on the card it has written; CI builds none',
    'res/uboot/check-bootloader.sh': 'each build of a bootloader runs it, on what it has built; CI builds none',
    'res/uboot/test-autoboot-sandbox.sh': UBOOT,
    'validation/pb2-tsn/check-identify.sh': BOARD,
    'validation/pb2-tsn/check-identify2.sh': BOARD,
    'validation/pb2-tsn/check-q8-lifecycle.sh': BOARD,
    'validation/pb2-tsn/check-uac2-host-volume.py': "reads the descriptors of a board on the host's USB",
    'validation/pb2-tsn/test-avb-ifup.sh': 'needs a BusyBox built for the host with the image\'s patches',
    'validation/pb2-tsn/test-ntp-clock.py': 'needs a BusyBox built for the host, and its source',
    'validation/pb2-tsn/test-q8-stress.sh': BOARD,
    'validation/usb-ncm/check-linux-host.sh': "reads the network link of a board on the host's USB",
    'validation/usb-ncm/paced/lifecycle.sh': 'needs a virtual machine of its own, with the patched USB drivers in its kernel',
}


def tracked():
    """The files of the tree, as git knows them, and the new ones it does not ignore."""
    out = subprocess.run(['git', 'ls-files', '-co', '--exclude-standard'], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [name for name in out.splitlines() if (ROOT / name).is_file()]


@functools.cache
def make_text(folder):
    """What make knows of FOLDER's Makefile, as it prints it."""
    env = {k: v for k, v in os.environ.items() if k not in ('MAKEFLAGS', 'MFLAGS', 'MAKELEVEL', 'MAKEOVERRIDES')}
    # -q ends with 1 when something is to be built, and 2 when there is no milan-fpga tree: the rules are printed anyway
    return subprocess.run(['make', '-C', str(ROOT / folder), '-pnq', 'O=OUT'], capture_output=True, text=True,
                          env=dict(env, LC_ALL='C')).stdout


@functools.cache
def make_rules(folder):
    """The rules of FOLDER's Makefile: {target: (what it needs, its recipe without comments)}."""
    rules, now = {}, []
    for line in make_text(folder).splitlines():
        rule = re.match(r'([^\s#:=][^:=]*):(?!=)\s*(.*)$', line)
        if rule and not re.match(r'(export )?\w+ [:?+]?=', rule[2]):
            now = rule[1].split()
            for target in now:
                needs, recipe = rules.get(target, ('', ''))
                rules[target] = f'{needs} {rule[2]}', recipe
        elif line.startswith('\t'):
            for target in now:
                needs, recipe = rules[target]
                rules[target] = needs, recipe + without_comments(line) + '\n'
        elif line and not line.startswith('#'):
            now = []
    return rules


def without_comments(text):
    return re.sub(r'(?m)(^|\s)[@-]?#.*$', '', text)


def as_run(needs, recipe):
    """The recipe with what it needs written out."""
    first = needs.split()[0] if needs.split() else ''
    return recipe.replace('$<', first).replace('$^', needs)


@functools.cache
def words_of(name):
    """What the file NAME says outside its comments and docstrings: a script's text, a Python file's strings and imports."""
    text = (ROOT / name).read_text(errors='replace')
    if not name.endswith('.py'):
        return without_comments(text)
    tree = ast.parse(text)
    docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    said = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            said += [f'{a.name}.py' for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module:
            said.append(f'{n.module}.py')
    return '\n'.join(said)


class Reader:
    """Follows names from CI's list on: what it has reached is in seen."""

    def __init__(self, files):
        self.by_name = {}
        for name in files:
            if name.endswith(('.py', '.sh', '.c')):
                self.by_name.setdefault(name.rsplit('/', 1)[-1], []).append(name)
        self.makefiles = {name.rpartition('/')[0] for name in files if re.search(r'(^|/)Makefile$', name)}
        self.seen, self.todo = set(), []

    def read(self, text, folder='.'):
        """Adds what TEXT names, a script of FOLDER or a recipe of its Makefile. A C file is named to build it, and
        after -o stands what is built: the program counts where it is started."""
        text = re.sub(r'\s-o \S+', ' ', text.replace('\\\n', ' '))
        for path in re.findall(r'[\w./-]+\.(?:py|sh)\b', text):
            self.todo.extend(self.meant(path, folder))
        for program in PROGRAM.findall(text):
            self.todo.extend(self.source(program))
        for line in text.splitlines():
            for args in re.findall(r'(?:\bmake|\$\(MAKE\)) ([^;&|]*)', line):
                other = re.search(r'-C (\S+)', args)
                where = self.make_folder(other[1].strip('"'), folder) if other else folder
                if where in self.makefiles:
                    self.todo.extend(f'{where}: {word}' for word in args.split() if '=' not in word)

    def meant(self, path, folder):
        """The files of that name; of several, the one whose folder fits, from the root or from FOLDER."""
        named = self.by_name.get(path.rsplit('/', 1)[-1], [])
        if len(named) < 2:
            return named
        near = [os.path.normpath(f'{at}/{path.lstrip("/")}') for at in ('.', folder)]
        return [name for name in named if name in near]

    def source(self, program):
        """The C test it is built from: test_x and test_x_2 from test_x.c, test-x from test-x.c or test_x.c."""
        while program:
            for name in (program, program.replace('-', '_')):
                if f'{name}.c' in self.by_name:
                    return self.by_name[f'{name}.c']
            program = re.sub(r'(^|[-_])[^-_]*$', '', program)
        return []

    def make_folder(self, named, folder):
        """The folder that make -C NAMED means, from the root or from FOLDER."""
        near = os.path.normpath(f'{folder}/{named}')
        return near if near in self.makefiles else named

    def follow(self):
        while self.todo:
            node = self.todo.pop()
            if node in self.seen:
                continue
            self.seen.add(node)
            folder, _, target = node.rpartition(': ')
            if folder:
                needs, recipe = make_rules(folder).get(target, ('', ''))
                self.read(as_run(needs, recipe), folder)
                self.todo.extend(f'{folder}: {word}' for word in needs.split() if word in make_rules(folder))
            elif node.endswith(('.py', '.sh')) and not NOT_READ.fullmatch(node):
                self.read(words_of(node), node.rpartition('/')[0])
                # test-x.c is the C half of test-x.py
                self.todo.extend(self.by_name.get(f"{node.rsplit('/', 1)[-1].rsplit('.', 1)[0]}.c", []))


def reached(script, files):
    """The files and targets that CI runs when tools/local-ci.sh has this text."""
    reader = Reader(files)
    reader.read(without_comments(script))
    for workflow in files:
        if workflow.startswith('.github/workflows/'):
            reader.read(without_comments((ROOT / workflow).read_text()))
    build = without_comments((ROOT / KERNEL_BUILD).read_text())
    reader.read(re.search(r'(?ms)^shim\(\) \{\n(.*?)^\}', build)[1])
    reader.follow()
    return reader.seen


def only_names(target_node, seen):
    """Whether a target runs nothing of its own, only targets that CI runs already: make check, for one."""
    folder, target = target_node.split(': ')
    needs, recipe = make_rules(folder)[target]
    lines = recipe.split('\n\t') if recipe else []
    if not all(re.match(r'\t?\$\(MAKE\) [\w -]+\n*$', line) for line in lines):
        return False
    named = needs.split() + [word for line in lines for word in line.split()[1:]]
    return bool(named) and all(f'{folder}: {word}' in seen for word in named)


def tests_of(files):
    """Every test of the tree: files, and 'FOLDER: TARGET'."""
    found = {name for name in files if TEST_NAME.match(name.rsplit('/', 1)[-1]) or RUNNER.match(name)}
    for name in files:
        folder = name.rpartition('/')[0]
        if folder and name.endswith('/Makefile'):
            found |= {f'{folder}: {target}' for target in make_rules(folder) if CHECK_TARGET.match(target)}
    return found


def faults(script, left_out):
    """What is wrong when tools/local-ci.sh has this text: tests nobody runs or names, and names out of date."""
    files = tracked()
    tests, seen = tests_of(files), reached(script, files)
    seen |= {test for test in tests if ': ' in test and only_names(test, seen)}
    return ([f'CI never runs it, and LEFT_OUT has no reason: {test}' for test in sorted(tests - seen - set(left_out))] +
            [f'in LEFT_OUT, but CI runs it: {test}' for test in sorted(set(left_out) & seen)] +
            [f'in LEFT_OUT, but there is no such test: {test}' for test in sorted(set(left_out) - tests - set(files))])


class EveryCheckRuns(unittest.TestCase):
    def test_every_test_is_run_or_named(self):
        self.assertEqual(faults(SCRIPT, LEFT_OUT), [])


class Planted(unittest.TestCase):
    """The same on a damaged list: each fault must be named, and nothing else."""

    def without(self, line):
        self.assertEqual(SCRIPT.count(line), 1, line)
        return faults(SCRIPT.replace(line, ''), LEFT_OUT)

    def test_a_script_taken_out_of_the_list(self):
        name = 'validation/pb2-tsn/test-cushion.sh'
        self.assertEqual(self.without(f'    sh {name}\n'), [f'CI never runs it, and LEFT_OUT has no reason: {name}'])

    def test_a_script_whose_name_another_folder_has_too(self):
        # validation/pb2-tsn/selftest.sh, and three more run.sh
        said = self.without('    sh validation/usb-ncm/selftest.sh "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/usb-ncm"\n')
        self.assertIn('CI never runs it, and LEFT_OUT has no reason: validation/usb-ncm/selftest.sh', said)
        said = self.without('    sh validation/gptp-ascapable/run.sh "$CI_OUTPUT_DIR/flexptp/patched" "$CI_OUTPUT_DIR/test-pdelay"\n')
        self.assertEqual(said, ['CI never runs it, and LEFT_OUT has no reason: validation/gptp-ascapable/test_pdelay.c'])

    def test_a_script_that_only_a_comment_names(self):
        line = '    sh validation/pb2-tsn/test-cushion.sh\n'
        self.assertEqual(len(faults(SCRIPT.replace(line, f'    # {line}'), LEFT_OUT)), 1)

    def test_a_part_of_the_whole_check_taken_out(self):
        said = ' '.join(self.without(' check-streams\n'))
        for test in ('milan-linux: check-streams', 'milan-linux: check ', 'milan-linux/tests/run-netns-medialock.sh'):
            self.assertIn(test, said + ' ')
        self.assertNotIn('check-programs', said)

    def test_a_make_target_that_nothing_asks_for(self):
        # its programs are then not run either
        said = ' '.join(self.without(' check-gptp-headers'))
        self.assertIn('milan-linux: check-gptp-headers', said)

    def with_make(self, folder, old, new):
        """The faults when FOLDER's Makefile says NEW for OLD."""
        real = make_text
        self.assertEqual(real(folder).count(old), 1, old)
        self.addCleanup(make_rules.cache_clear)
        make_rules.cache_clear()
        with patch(f'{__name__}.make_text', lambda f: real(f).replace(old, new) if f == folder else real(f)):
            return faults(SCRIPT, LEFT_OUT)

    def test_a_recipe_line_that_is_a_comment_or_gone(self):
        line = '\ttests/run-netns-medialock.sh $(O) config/entity.conf\n'
        for new in (line.replace('\t', '\t# '), line.replace('\t', '\t@# '), ''):
            with self.subTest(new):
                self.assertIn('CI never runs it, and LEFT_OUT has no reason: milan-linux/tests/run-netns-medialock.sh',
                              self.with_make('milan-linux', line, new))

    def test_a_program_that_is_built_and_never_started(self):
        for name in 'test_clock', 'test_loops':
            with self.subTest(name):
                self.assertEqual(self.with_make('milan-linux', f'\t$(O)/{name}\n', ''),
                                 [f'CI never runs it, and LEFT_OUT has no reason: milan-linux/tests/{name}.c'])

    def test_a_program_that_a_script_builds_and_never_starts(self):
        self.assertEqual(self.without('    "$CI_OUTPUT_DIR/test-uac-diag"\n'),
                         ['CI never runs it, and LEFT_OUT has no reason: validation/pb2-tsn/test-uac-diag.c'])

    def test_a_test_that_another_makefile_has_under_the_same_name(self):
        for folder in 'milan-obs', 'milan-linux/board-clock':
            with self.subTest(folder):
                name = 'tests/test_init.sh'
                self.assertEqual(self.with_make(folder, name, 'tests/none'),
                                 [f'CI never runs it, and LEFT_OUT has no reason: {folder}/{name}'])

    def test_what_is_a_test_by_its_name(self):
        tests = {'a/test-x.sh', 'a/test_x.py', 'a/test_x.c', 'a/check-x.sh', 'a/selftest.sh', 'a/install_test.py',
                 'a/install-test.sh', 'a/margin-selftest.sh', 'milan-linux/tests/run-x.sh'}
        self.assertEqual(tests_of(tests | {'a/latest.sh', 'a/attest.py', 'a/x.sh', 'a/run-x.sh', 'a/testing.py'}), tests)

    def test_a_reason_that_is_out_of_date(self):
        run, gone = 'validation/pb2-tsn/selftest.sh', 'tools/test_gone.py'
        self.assertEqual(faults(SCRIPT, dict(LEFT_OUT, **{run: '', gone: ''})),
                         [f'in LEFT_OUT, but CI runs it: {run}', f'in LEFT_OUT, but there is no such test: {gone}'])


if __name__ == '__main__':
    unittest.main()
