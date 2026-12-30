#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every test of the tree is run by CI, or is named in LEFT_OUT with the reason why not.

CI runs a fixed list, tools/local-ci.sh. A test that nobody adds to it never runs there, and nothing says so: it can
stop building, or guard nothing, for months. So this test starts from that list and follows what each command names:
the make targets, their prerequisites and recipes, and the scripts that a script starts. What it does not reach is:

- a check or test target of one of the tree's Makefiles;
- a file whose name says that it is a test (TEST_NAME), or a script of milan-linux that runs one (run-*.sh).

It reads names, not what a script does with them: a name in a comment or in a docstring does not count, one in a message
does. An entry of LEFT_OUT that CI reaches, or that is gone, is a fault too.
"""
import ast
import functools
import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'tools/local-ci.sh').read_text()
TEST_NAME = re.compile(r'(test|check|selftest)[-_][\w.-]*\.(py|sh|c)$|selftest\.sh$|test\.sh$')
RUNNER = re.compile(r'milan-linux/tests/run-[\w.-]+\.sh$')
CHECK_TARGET = re.compile(r'(check|test)(-[\w-]+)?$')
# a file or a target ('FOLDER: TARGET') that CI does not run, and why
# read already, as the script to judge; and this file, whose strings name what CI does not run
NOT_READ = ('tools/local-ci.sh', 'tools/test_every_check_runs.py')
BOARD = 'runs on a board, by its operator'
UBOOT = "needs U-Boot's sandbox, built from its own tree, and for one of them a card image"
LEFT_OUT = {
    'host/telemetry/dashboards/test_port_change.py': 'needs a Prometheus server',
    'host/telemetry/test-netns.sh': "needs the whole telemetry kit's downloads: Prometheus and Grafana",
    'milan-linux/tests/run-loaded.sh': 'no test: a tool that runs one on busy CPUs',
    'milan-linux: check-compat': "needs the source and a build of a controller library (tests/milan-compat/README.md)",
    'milan-linux: check-milan-roundtrip': 'fails on a host without real-time scheduling, as its comment in the Makefile says',
    'res/ab/test-pb2-bootchooser.sh': UBOOT,
    'res/uboot/test-autoboot-sandbox.sh': UBOOT,
    'validation/pb2-tsn/check-identify.sh': BOARD,
    'validation/pb2-tsn/check-identify2.sh': BOARD,
    'validation/pb2-tsn/check-q8-lifecycle.sh': BOARD,
    'validation/pb2-tsn/check-uac2-host-volume.py': "reads the descriptors of a board on the host's USB",
    'validation/pb2-tsn/test-avb-ifup.sh': 'needs a BusyBox built for the host with the image\'s patches',
    'validation/pb2-tsn/test-ntp-clock.py': 'needs a BusyBox built for the host, and its source',
    'validation/pb2-tsn/test-q8-stress.sh': BOARD,
    'validation/usb-ncm/check-linux-host.sh': "reads the network link of a board on the host's USB",
}


def tracked():
    """The files of the tree, as git knows them, and the new ones it does not ignore."""
    out = subprocess.run(['git', 'ls-files', '-co', '--exclude-standard'], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [name for name in out.splitlines() if (ROOT / name).is_file()]


@functools.cache
def make_rules(folder):
    """The rules of FOLDER's Makefile as make knows them: {target: the text of its prerequisites and recipe}."""
    env = {k: v for k, v in os.environ.items() if k not in ('MAKEFLAGS', 'MFLAGS', 'MAKELEVEL', 'MAKEOVERRIDES')}
    # -q ends with 1 when something is to be built, and 2 when there is no milan-fpga tree: the rules are printed anyway
    text = subprocess.run(['make', '-C', str(ROOT / folder), '-pnq', 'O=OUT'], capture_output=True, text=True,
                          env=dict(env, LC_ALL='C')).stdout
    rules, now = {}, []
    for line in text.splitlines():
        rule = re.match(r'([^\s#:=][^:=]*):(?!=)\s*(.*)$', line)
        if rule and not re.match(r'(export )?\w+ [:?+]?=', rule[2]):
            now = rule[1].split()
            for target in now:
                rules[target] = rules.get(target, '') + rule[2] + '\n'
        elif line.startswith('\t'):
            for target in now:
                rules[target] += line + '\n'
        elif line and not line.startswith('#'):
            now = []
    return rules


def sources(text, by_name):
    """The C tests whose programs TEXT names: OUT/test_x and OUT/test_x_2 are built from test_x.c, whatever the rule."""
    for word in re.findall(r'\bOUT/([\w-]+)', text):
        while word:
            yield from by_name.get(f'{word}.c', [])
            word = word.rpartition('_')[0]


def words_of(name):
    """What the file NAME says outside its comments and docstrings: a script's text, a Python file's strings and imports."""
    text = (ROOT / name).read_text(errors='replace')
    if not name.endswith('.py'):
        return re.sub(r'(?m)(^|\s)#.*$', '', text)
    tree = ast.parse(text)
    docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    said = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            said += [f'{a.name}.py' for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module:
            said.append(f'{n.module}.py')
    return '\n'.join(said)


def reached(script, files):
    """The files and targets that CI runs when tools/local-ci.sh has this text."""
    by_name = {}
    for name in files:
        if name.endswith(('.py', '.sh', '.c')):
            by_name.setdefault(name.rsplit('/', 1)[-1], []).append(name)
    makefiles = {name.rpartition('/')[0] for name in files if re.search(r'(^|/)Makefile$', name)}
    seen, todo = set(), []

    def read(text, folder=None):
        """Adds what TEXT names: files anywhere, and targets of the make it starts, by default FOLDER's."""
        for word in re.findall(r'[\w.-]+\.(?:py|sh|c)\b', text):
            todo.extend(by_name.get(word, []))
        todo.extend(sources(text, by_name))
        for line in text.replace('\\\n', ' ').splitlines():
            for args in re.findall(r'(?:\bmake|\$\(MAKE\)) ([^;&|]*)', line):
                other = re.search(r'-C (\S+)', args)
                where = other[1].strip('"') if other else folder
                if other and folder and not other[1].startswith('milan'):
                    where = os.path.normpath(f'{folder}/{other[1]}')
                if where in makefiles:
                    todo.extend(f'{where}: {word}' for word in args.split() if '=' not in word)

    read(re.sub(r'(?m)^\s*#.*$', '', script))
    for workflow in files:
        if workflow.startswith('.github/workflows/'):
            read(re.sub(r'(?m)^\s*#.*$', '', (ROOT / workflow).read_text()))
    while todo:
        node = todo.pop()
        if node in seen:
            continue
        seen.add(node)
        folder, target = node.split(': ') if ': ' in node else (None, None)
        if target is None:
            if not node.endswith('.c') and node not in NOT_READ:
                read(words_of(node))
                # test-x.c is the C half of test-x.py
                todo.extend(name for name in by_name.get(f"{node.rsplit('/', 1)[-1].rsplit('.', 1)[0]}.c", []))
        elif target in make_rules(folder):
            text = make_rules(folder)[target]
            read(text, folder)
            todo.extend(f'{folder}: {word}' for word in text.split('\n\t')[0].split() if word in make_rules(folder))
    return seen


def only_names(target_node, seen):
    """Whether a target runs nothing of its own, only targets that CI runs already: make check, for one."""
    folder, target = target_node.split(': ')
    needs, _, recipe = make_rules(folder)[target].partition('\n\t')
    lines = recipe.split('\n\t') if recipe else []
    if not all(re.match(r'\$\(MAKE\) [\w -]+\n*$', line) for line in lines):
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
            [f'in LEFT_OUT, but there is no such test: {test}' for test in sorted(set(left_out) - tests)])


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

    def test_a_reason_that_is_out_of_date(self):
        run, gone = 'validation/pb2-tsn/selftest.sh', 'tools/test_gone.py'
        self.assertEqual(faults(SCRIPT, dict(LEFT_OUT, **{run: '', gone: ''})),
                         [f'in LEFT_OUT, but CI runs it: {run}', f'in LEFT_OUT, but there is no such test: {gone}'])


if __name__ == '__main__':
    unittest.main()
