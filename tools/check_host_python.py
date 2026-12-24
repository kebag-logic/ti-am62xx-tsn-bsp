#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Each Python script a Buildroot step of this tree runs can import its modules under Buildroot's host Python.

Buildroot puts its host Python first in PATH, so the post-build hooks and the package hooks of br2-external run
under it, not under the computer's. It is built with only the C modules its defconfig turns on: without
BR2_PACKAGE_HOST_PYTHON3_BZIP2 there is no _bz2, and "import bz2" fails at the end of a release build.

For each defconfig it finds the scripts its steps run: those a post-build hook or br2-external/external.mk names
after python3. It reads every import in them, in functions too, and in the tree's own modules they import. Then it
imports each one in a child Python where the C modules that defconfig's host Python lacks cannot be found.

usage: check_host_python.py DEFCONFIG...
Exit status: 0 when every import works, 1 with a finding, 2 on a usage error.
"""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ROOT / 'br2-external'
# The C modules Buildroot 2026.08.x's host-python3 builds only with an option (package/python3/python3.mk),
# and the option. The options sit under BR2_PACKAGE_HOST_PYTHON3, which olddefconfig drops when unset.
OPTIONAL = {'_bz2': 'BR2_PACKAGE_HOST_PYTHON3_BZIP2', '_lzma': 'BR2_PACKAGE_HOST_PYTHON3_XZ',
            '_ssl': 'BR2_PACKAGE_HOST_PYTHON3_SSL', '_hashlib': 'BR2_PACKAGE_HOST_PYTHON3_SSL',
            '_curses': 'BR2_PACKAGE_HOST_PYTHON3_CURSES', '_curses_panel': 'BR2_PACKAGE_HOST_PYTHON3_CURSES'}
PARENT = 'BR2_PACKAGE_HOST_PYTHON3'
# The ones it never builds: switched off (n/a, --disable) or without the library they need.
NEVER = {'_uuid', '_sqlite3', '_tkinter', '_codecs_cn', '_codecs_hk', '_codecs_iso2022', '_codecs_jp',
         '_codecs_kr', '_codecs_tw', 'readline', '_dbm', '_gdbm'}
# python3 and the script it runs, in a hook ("$BSP/tools/x.py") or in external.mk ($(BR2_EXTERNAL_..._PATH)/x.py)
RUNS = re.compile(r'python3\s+"?(\$BSP|\$\{BSP\}|\$\(BR2_EXTERNAL_KL_AM62X_PATH\))/([\w./-]+\.py)')
BASES = {'$BSP': ROOT, '${BSP}': ROOT, '$(BR2_EXTERNAL_KL_AM62X_PATH)': EXTERNAL}
# The child: modules the defconfig's host Python lacks raise ModuleNotFoundError, as there; each import is tried.
# It imports nothing that could load one of them first (importlib.abc loads zipfile, and so _bz2, on Python 3.12),
# and stops if one is loaded already: a module in sys.modules is never looked for again.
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


def config_values(path):
    """The options a defconfig sets, as text; an unset one is missing."""
    values = {}
    for line in Path(path).read_text().splitlines():
        if line.startswith('BR2_') and '=' in line:
            key, value = line.split('=', 1)
            values[key] = value.strip('"')
    return values


def expand(path):
    """A hook's path as the defconfig gives it, with br2-external's own variable: any other is a finding."""
    path = path.replace('$(BR2_EXTERNAL_KL_AM62X_PATH)', str(EXTERNAL))
    if '$' in path:
        raise Finding(f'{path}: a variable this check cannot expand')
    return Path(path)


def scripts_run(values):
    """The Python scripts the steps of a build with these values run: its post-build hooks' and external.mk's."""
    callers = [expand(p) for p in values.get('BR2_ROOTFS_POST_BUILD_SCRIPT', '').split()]
    callers.append(EXTERNAL / 'external.mk')
    found = []
    for caller in callers:
        for base, rest in RUNS.findall(caller.read_text()):
            script = (BASES[base] / rest).resolve()
            if not script.is_file():
                raise Finding(f'{caller.relative_to(ROOT)}: runs {script.relative_to(ROOT)}, which is not there')
            found.append(script)
    return sorted(set(found))


def optional_import(node, parents):
    """Whether an import sits in a try whose handler takes ImportError: the script runs without it."""
    for parent in parents.get(node, []):
        if isinstance(parent, ast.Try):
            for handler in parent.handlers:
                names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
                if any(isinstance(n, ast.Name) and n.id in ('ImportError', 'ModuleNotFoundError') for n in names):
                    return True
    return False


def imports_of(script, seen=None):
    """Every module a script imports where it is not optional, and those of the tree's own modules it imports."""
    seen = set() if seen is None else seen
    if script in seen:
        return set()
    seen.add(script)
    tree = ast.parse(script.read_text(), str(script))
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


def check(defconfig):
    """The findings of one defconfig."""
    values = config_values(defconfig)
    findings = []
    for script in scripts_run(values):
        failed = failed_imports(absent_from(values), imports_of(script))
        for name, module in sorted(failed.items()):
            findings.append(f'{Path(defconfig).name}: {script.relative_to(ROOT)} imports {name}, which fails under '
                            f"Buildroot's host Python: {why(module)}")
    return findings


def main(argv):
    if not argv:
        print(__doc__.split('usage: ', 1)[1].split('\n', 1)[0], file=sys.stderr)
        return 2
    findings = []
    try:
        for defconfig in argv:
            findings += check(defconfig)
    except Finding as finding:
        findings.append(str(finding))
    for finding in findings:
        print(f'  FAIL  {finding}')
    print(f'host python: {"FAIL" if findings else "OK"} ({len(argv)} defconfigs, {len(findings)} findings)')
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
