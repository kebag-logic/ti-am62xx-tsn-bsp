#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Each Python script a Buildroot step of this tree runs can import its modules under Buildroot's host Python.

Buildroot puts its host Python first in PATH, so the post-build, fakeroot and post-image hooks and the package
hooks of br2-external run under it, not under the computer's. It is built with only the C modules its
configuration turns on: without BR2_PACKAGE_HOST_PYTHON3 and BR2_PACKAGE_HOST_PYTHON3_BZIP2 there is no _bz2, and
"import bz2" fails at the end of a release build.

It reads a configuration as Kconfig does: the last line that sets an option wins, "# ... is not set" unsets it,
and a bool is only y or n. An option of host Python set twice, or to another value, is a finding: the text would
say one thing and the build do another. make rootfs runs it on the configuration Buildroot resolved, too.

For each configuration it finds the scripts its steps run: a hook that is a Python script, and those a hook, a
shell script a hook runs, or br2-external/external.mk names after python3. A line of theirs that runs Python in
any other way is a finding: the check cannot follow it. It reads every import in those scripts, in functions too,
and in the tree's own modules they import. Then it imports each one in a child Python where the C modules that
configuration's host Python lacks cannot be found. This is a simulation of import time on the computer's Python:
a module a script loads later (tarfile opening an xz archive) is not seen.

usage: check_host_python.py CONFIG...      (a defconfig, or a resolved .config)
Exit status: 0 when every import works, 1 with a finding, 2 on a usage error.
"""

import ast
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ROOT / 'br2-external'
# The C modules Buildroot 2026.08.x's host-python3 builds only with an option (package/python3/python3.mk),
# and the option. The options sit under BR2_PACKAGE_HOST_PYTHON3, which olddefconfig drops when unset.
OPTIONAL = {'_bz2': 'BR2_PACKAGE_HOST_PYTHON3_BZIP2', '_lzma': 'BR2_PACKAGE_HOST_PYTHON3_XZ',
            '_ssl': 'BR2_PACKAGE_HOST_PYTHON3_SSL', '_hashlib': 'BR2_PACKAGE_HOST_PYTHON3_SSL',
            '_curses': 'BR2_PACKAGE_HOST_PYTHON3_CURSES', '_curses_panel': 'BR2_PACKAGE_HOST_PYTHON3_CURSES'}
PARENT = 'BR2_PACKAGE_HOST_PYTHON3'
CHECKED = {PARENT, *OPTIONAL.values()}
# Switched off (n/a, --disable), or built only when the build computer happens to have the library
# (readline, dbm): taken as absent, since a script cannot count on them.
NEVER = {'_uuid', '_sqlite3', '_tkinter', '_codecs_cn', '_codecs_hk', '_codecs_iso2022', '_codecs_jp',
         '_codecs_kr', '_codecs_tw', 'readline', '_dbm', '_gdbm'}
# The hook lists Buildroot runs with its host Python first in PATH
HOOKS = ('BR2_ROOTFS_POST_BUILD_SCRIPT', 'BR2_ROOTFS_POST_FAKEROOT_SCRIPT', 'BR2_ROOTFS_POST_IMAGE_SCRIPT')
# The ways the tree names its own files: in a hook ("$BSP/tools/x.py", "$HERE/../x.sh") or in external.mk
BASE = r'(\$BSP|\$\{BSP\}|\$HERE|\$\{HERE\}|\$\(BR2_EXTERNAL_KL_AM62X_PATH\))'
# python3 and the script it runs
RUNS = re.compile(r'python3\s+"?' + BASE + r'/([\w./-]+\.py)')
# a shell script a hook runs: its own lines run in the same build step
SHELLS = re.compile(r'(?:^|[\s;(&|])(?:sh|bash|\.)\s+"?' + BASE + r'/([\w./-]+\.sh)')
# the words a shell line runs, after any VAR=value: after a word that runs the next one, at the line's start, or
# after ; & | ( or `. A lookahead, so that "exec x.py" yields both exec and x.py; "find -name '*.py'" runs none.
COMMAND = re.compile(r'(?=(?:\b(?:exec|if|then|do|else|elif|while|until|command|env|nice|timeout)\b|^|[;&|(`])\s*'
                     r'(?:\w+=\S*\s+)*"?([^\s"\';&|()`]+))')
INTERPRETER = re.compile(r'python[\d.]*')
UNSET = re.compile(r'# (BR2_\w+) is not set$')
# The child: modules the configuration's host Python lacks raise ModuleNotFoundError, as there; each import is
# tried. It imports nothing that could load one of them first (importlib.abc loads zipfile, and so _bz2, on
# Python 3.12), and stops if one is loaded already: a module in sys.modules is never looked for again.
CHILD = '''
import importlib, json, sys
absent, names = json.loads(sys.argv[1]), json.loads(sys.argv[2])
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name in absent:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None
sys.meta_path.insert(0, Absent())
loaded = sorted(set(absent) & set(sys.modules))
if loaded:
    sys.exit(f"loaded before the check could take them away: {' '.join(loaded)}")
failed = {}
for name in names:
    try:
        importlib.import_module(name)
    except ImportError as error:
        failed[name] = error.name or str(error)
print(json.dumps(failed))
'''


class Finding(Exception):
    pass


def config_lines(path):
    """Each option a configuration sets, in order: (option, value as written); "is not set" is n."""
    for line in Path(path).read_text().splitlines():
        unset = UNSET.match(line)
        if unset:
            yield unset.group(1), 'n'
        elif line.startswith('BR2_') and '=' in line:
            yield tuple(line.split('=', 1))


def config_values(path):
    """The value Kconfig takes for each option: the last line's, as written, quotes kept."""
    return dict(config_lines(path))


def unquoted(value):
    """A string option's text."""
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


def ambiguous(path):
    """The host Python options set more than once, or to anything but y or n: what the text seems to say is not
    what Kconfig takes (the last line, and never a quoted "y")."""
    lines = [(key, value) for key, value in config_lines(path) if key in CHECKED]
    findings = [f'{Path(path).name}: {key} is set {n} times; Kconfig takes the last line: set it once'
                for key, n in sorted(Counter(key for key, _ in lines).items()) if n > 1]
    findings += [f'{Path(path).name}: {key}={value}: a bool is y or n; Kconfig ignores any other value'
                 for key, value in lines if value not in ('y', 'n')]
    return findings


def expand(path):
    """A hook's path as the configuration gives it, with br2-external's own variable: any other is a finding."""
    path = path.replace('$(BR2_EXTERNAL_KL_AM62X_PATH)', str(EXTERNAL))
    if '$' in path:
        raise Finding(f'{path}: a variable this check cannot expand')
    return Path(path)


def named(caller, base, rest):
    """The tree's file that a caller names from base, which must be there."""
    bases = {'$BSP': ROOT, '${BSP}': ROOT, '$HERE': caller.parent, '${HERE}': caller.parent,
             '$(BR2_EXTERNAL_KL_AM62X_PATH)': EXTERNAL}
    path = (bases[base] / rest).resolve()
    if not path.is_file():
        raise Finding(f'{caller.relative_to(ROOT)}: runs {path.relative_to(ROOT)}, which is not there')
    return path


def runs_python(line):
    """Whether a line runs a Python interpreter or a .py file: one the check has not recognised is a finding."""
    return any(word.endswith('.py') or INTERPRETER.fullmatch(word.rsplit('/', 1)[-1])
               for word in COMMAND.findall(line))


def runs_of(caller, seen):
    """The Python scripts a shell script or makefile runs, and those of the shell scripts it runs."""
    if caller in seen:
        return set()
    seen.add(caller)
    found = set()
    for number, line in enumerate(caller.read_text().splitlines(), 1):
        if line.lstrip().startswith('#'):
            continue
        runs = RUNS.findall(line)
        found |= {named(caller, base, rest) for base, rest in runs}
        for base, rest in SHELLS.findall(line):
            found |= runs_of(named(caller, base, rest), seen)
        if not runs and runs_python(line):
            raise Finding(f'{caller.relative_to(ROOT)}:{number}: runs Python in a way this check cannot follow: '
                          f'write python3 "$BSP/<path>.py"')
    return found


def scripts_run(values):
    """The Python scripts the steps of a build with these values run: its hooks' and external.mk's."""
    hooks = [expand(p) for option in HOOKS for p in unquoted(values.get(option, '')).split()]
    found, seen = set(), set()
    for caller in [*hooks, EXTERNAL / 'external.mk']:
        if caller.suffix == '.py':
            found.add(caller.resolve())
        else:
            found |= runs_of(caller, seen)
    return sorted(found)


def takes_import_error(node):
    """Whether a try has a handler for ImportError."""
    for handler in node.handlers:
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(isinstance(n, ast.Name) and n.id in ('ImportError', 'ModuleNotFoundError') for n in names):
            return True
    return False


def optional_import(node, parents):
    """Whether an import sits in the body of a try that takes ImportError, in the same function: the script runs
    without it. One in a handler, an else or a finally, or in a function the try defines, runs whatever the try
    did."""
    child = node
    for parent in parents.get(node, []):
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            return False
        if isinstance(parent, (ast.Try, getattr(ast, 'TryStar', ast.Try))) and child in parent.body:
            if takes_import_error(parent):
                return True
        child = parent
    return False


def imports_of(script, seen=None):
    """Every module a script imports where it is not optional, and those of the tree's own modules it imports."""
    seen = set() if seen is None else seen
    if script in seen:
        return set()
    seen.add(script)
    tree = ast.parse(script.read_text(), str(script))
    # each node's parents, the nearest first
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents.setdefault(child, []).extend([parent, *parents.get(parent, [])])
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and not optional_import(node, parents):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and not optional_import(node, parents):
            names.add(node.module)
    modules = set()
    for name in names:
        local = script.parent / (name.split('.')[0] + '.py')
        modules |= imports_of(local, seen) if local.is_file() else {name}
    return modules


def absent_from(values):
    """The C modules the host Python of a build with these values lacks."""
    has_parent = values.get(PARENT) == 'y'
    return sorted(NEVER | {module for module, option in OPTIONAL.items()
                           if not (has_parent and values.get(option) == 'y')})


def failed_imports(absent, names, python=sys.executable):
    """The imports among names that fail in a child Python without the absent modules: {name: module}."""
    child = subprocess.run([python, '-I', '-c', CHILD, json.dumps(absent), json.dumps(sorted(names))],
                           capture_output=True, text=True)
    if child.returncode != 0:
        raise Finding(f'{python}: the import check cannot run: {child.stderr.strip()}')
    return json.loads(child.stdout)


def why(module):
    option = OPTIONAL.get(module)
    if option is None:
        return f'{module} is never in it'
    return f'it has {module} only with {PARENT}=y and {option}=y'


def check(config):
    """The findings of one configuration."""
    findings = ambiguous(config)
    values = config_values(config)
    for script in scripts_run(values):
        failed = failed_imports(absent_from(values), imports_of(script))
        for name, module in sorted(failed.items()):
            findings.append(f'{Path(config).name}: {script.relative_to(ROOT)} imports {name}, which fails under '
                            f"Buildroot's host Python: {why(module)}")
    return findings


def main(argv):
    if not argv:
        print(__doc__.split('usage: ', 1)[1].split('\n', 1)[0], file=sys.stderr)
        return 2
    findings = []
    for config in argv:
        try:
            findings += check(config)
        except Finding as finding:
            findings.append(str(finding))
    for finding in findings:
        print(f'  FAIL  {finding}')
    print(f'host python: {"FAIL" if findings else "OK"} ({len(argv)} configurations, {len(findings)} findings)')
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
