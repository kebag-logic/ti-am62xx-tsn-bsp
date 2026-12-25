#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare the Ethernet part of a compiled device tree with its table, byte for byte.

Usage: check-ethcap-dtb.py TREE.dtb [TABLE]

Without TABLE it is res/dt-tables/TREE.table; a tree without a table is refused.
The table looks like device tree source (docs/network/two-phys.md):

    include FILE;            the rows of another table, from the same folder
    /path/of/node {          a node that must exist
        name = <1 &/a/node>; cells; &/a/node is that node's phandle
        name = "a", "b";     strings
        name = [00 ff];      bytes
        name;                a property without a value
        no name;             the property must not be there
        ...;                 other properties and child nodes are not checked
    }

A node without "...;" has the rows' properties and no others, and each of its child
nodes has a table entry. // starts a comment: it says why a value was chosen.
"""
from pathlib import Path
import re
import struct
import sys

TABLES = Path(__file__).resolve().parents[1] / 'dt-tables'
VALUE = re.compile(r'"[^"]*"|<[^<>]*>|\[[^\[\]]*\]')


class Refused(Exception):
    """The tree or the table cannot be read."""


def read_tree(path):
    """The compiled tree as {node path: {property: bytes}}."""
    blob = Path(path).read_bytes()
    magic, _, at, names = struct.unpack_from('>4I', blob)
    if magic != 0xd00dfeed:
        raise Refused('not a compiled device tree')

    def text(start):
        return blob[start:blob.index(b'\0', start)].decode('ascii')

    tree, path = {}, []
    while True:
        token, = struct.unpack_from('>I', blob, at)
        at += 4
        if token == 1:  # a node starts: its name, padded to four bytes
            name = text(at)
            at += len(name) // 4 * 4 + 4
            path.append(name)
            tree['/'.join(path) or '/'] = {}
        elif token == 2:  # it ends
            path.pop()
        elif token == 3:  # a property: length, name, value, padded
            size, name = struct.unpack_from('>2I', blob, at)
            tree['/'.join(path) or '/'][text(names + name)] = blob[at + 8:at + 8 + size]
            at += 8 + (size + 3) // 4 * 4
        elif token == 9:
            return tree
        elif token != 4:
            raise Refused(f'damaged device tree: token {token}')


def read_table(path, table=None):
    """The table as {node path: {row: (value or None, 'file:line')}}."""
    table = {} if table is None else table
    node = None
    source = re.sub(r'//.*', '', path.read_text())
    for match in re.finditer(r'\s*([^{};]*)([{};])', source):
        words, end = ' '.join(match[1].split()), match[2]
        where = f'{path.name}:{source.count(chr(10), 0, match.start(1)) + 1}'
        name, _, value = words.partition(' = ')
        if end == '{' and node is None and words.startswith('/'):
            node = table.setdefault(words, {})
        elif end == '}' and node is not None and not words:
            node = None
        elif end == ';' and node is None and words.startswith('include '):
            read_table(path.with_name(words.split()[1]), table)
        elif end == ';' and node is not None and name and name not in node:
            node[name] = (value or None, where)
        else:
            raise Refused(f'{where}: not understood, or given twice: {words}{end}')
    if node is not None or source[source.rfind('}') + 1:].strip(' \t\n'):
        raise Refused(f'{path.name}: the last node does not end')
    return table


def encode(value, tree):
    """The bytes the compiler writes for a table value; None if it names a node without a phandle."""
    if value is None:
        return b''
    parts = VALUE.findall(value)
    if ', '.join(parts) != value:
        raise Refused(f'value not understood: {value}')
    data = b''
    for part in parts:
        if part[0] == '"':
            data += part[1:-1].encode() + b'\0'
        elif part[0] == '[':
            data += bytes.fromhex(part[1:-1])
        else:
            for cell in part[1:-1].split():
                if cell[0] == '&':
                    phandle = tree.get(cell[1:], {}).get('phandle', b'')
                    if len(phandle) != 4:
                        return None
                    data += phandle
                else:
                    data += struct.pack('>I', int(cell, 0))
    return data


def show(data, wanted='', tree=()):
    """A property's bytes for a message, as strings, cells or bytes; a node where wanted names one."""
    if not data:
        return 'empty'
    strings = data[:-1].split(b'\0')
    if data[-1] == 0 and all(s and s.isascii() and s.decode().isprintable() for s in strings):
        return ', '.join(f'"{s.decode()}"' for s in strings)
    if len(data) % 4:
        return f'[{data.hex(" ")}]'
    cells = [f'{cell:#x}' if cell > 9 else str(cell) for cell, in struct.iter_unpack('>I', data)]
    for at, cell in enumerate(re.findall(r'[^\s<>,]+', wanted)[:len(cells)]):
        if cell[0] == '&':
            named = [node for node in tree if tree[node].get('phandle') == data[4 * at:4 * at + 4]]
            cells[at] = f'&{named[0]}' if named else f'{cells[at]} (no node)'
    return f"<{' '.join(cells)}>"


def node_differences(node, rows, tree):
    """What differs between one node and its rows."""
    found = tree[node]
    for name, (value, where) in rows.items():
        if name == '...':
            continue
        if name.startswith('no '):
            if name[3:] in found:
                yield f'{node}: {name[3:]} is {show(found[name[3:]])}, wanted none ({where})'
            continue
        wanted = value or 'without a value'
        if name not in found:
            yield f'{node} lacks {name}, wanted {wanted} ({where})'
        elif found[name] != encode(value, tree):
            yield f'{node}: {name} is {show(found[name], wanted, tree)}, wanted {wanted} ({where})'
    if '...' not in rows:
        # the compiler numbers the phandles itself; the rows that use one check it
        for name in sorted(found.keys() - rows.keys() - {'phandle'}):
            yield f'{node} has {name}, which has no row in the table'


def differences(tree, table):
    """Every difference between the tree and the table, as text."""
    phandles = [props['phandle'] for props in tree.values() if 'phandle' in props]
    if len(phandles) != len(set(phandles)):
        yield 'two nodes have the same phandle'
    for node, rows in table.items():
        if node not in tree:
            yield f'{node} is missing'
            continue
        yield from node_differences(node, rows, tree)
        if '...' not in rows:
            for child in tree:
                if child.rpartition('/')[0] == node and child not in table:
                    yield f'{child} is not in the table'


def check(dtb, table_path):
    """The differences, and whatever kept the check from reading its files."""
    if not table_path.is_file():
        return [f'no table {table_path}: each tree with Ethernet needs one']
    try:
        return list(differences(read_tree(dtb), read_table(table_path)))
    except (Refused, OSError, ValueError, struct.error) as error:
        return [f'cannot check: {error}']


def main(arguments):
    if len(arguments) not in (1, 2):
        sys.exit('usage: check-ethcap-dtb.sh TREE.dtb [TABLE]')
    dtb = Path(arguments[0])
    table = Path(arguments[1]) if len(arguments) == 2 else TABLES / f'{dtb.stem}.table'
    found = check(dtb, table)
    for line in found:
        print(f'ethcap DTB policy: {dtb}: {line}', file=sys.stderr)
    if found:
        sys.exit(f'ethcap DTB policy: FAIL {dtb}: correct the tree; if the change is meant, change the row in '
                 f'{table.name} too and say why there (docs/network/two-phys.md)')
    print(f'ethcap DTB policy: PASS {dtb} ({table.name})', file=sys.stderr)


if __name__ == '__main__':
    main(sys.argv[1:])
