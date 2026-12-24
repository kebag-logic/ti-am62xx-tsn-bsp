#!/usr/bin/env python3
"""Judge two proof builds (docs/developer/image-proofs.md): every artifact's exact hash, the stamps, the replay.

Usage: tools/proof/compare.py proof1 A B --cert PEM [--report FILE]
       tools/proof/compare.py proof2 A B --cert PEM --repo DIR --commit COMMIT [--report FILE]

A and B are two DIR/artifacts folders of tools/proof/build.sh. PEM, a certificate, verifies the replayed bundle: the
test signer's in proof 1, the product keyring (res/rauc/rauc-dev.cert.pem) in proof 2.

proof1  two fixture builds, base and candidate: every artifact equal, both stamped with the fixture.
proof2  two release builds of COMMIT: every artifact equal, both stamped with COMMIT's own identity, the receipts
        compared field by field.
Both    each kept file matches its recorded hash; the cards carry the pinned loaders; B's payload with A's
        signing output is A's bundle, byte for byte, and verifies; an altered payload or a cut signing output
        does not verify.

Exit 0 when every check holds, 1 when any fails, 2 before any check when rauc or unsquashfs is not on PATH.
Nothing is allowed to differ: there is no allowed-difference list.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture  # noqa: E402

BARE = ('bsp-version', 'os-release VERSION_ID')
FULL = ('os-release VERSION', 'os-release BUILD_ID', 'bundle version', 'pb2.boot', 'sk.boot')
# Receipt fields that differ by design between two runs: where each ran, and the signing time's bytes.
APART = ('path', 'output_dir', 'raucb', 'bundle')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def load(folder):
    folder = Path(folder)
    return folder, json.loads((folder / 'hashes.json').read_text())


def kept_intact(folder, record):
    """Each kept file still has the hash collect.py recorded: a planted byte shows here."""
    return [f'{folder.name}/{name}: changed since collected' for name, digest in record['kept'].items()
            if sha256((folder / name).read_bytes()) != digest]


def expected_stamps(bare, build_id):
    return {**{k: bare for k in BARE}, **{k: build_id for k in FULL}}


def stamps_hold(label, record, want):
    return [f'{label}: {field} is {record["stamps"].get(field)!r}, not {value!r}'
            for field, value in want.items() if record['stamps'].get(field) != value]


def loaders_hold(label, record):
    problems = []
    for board, sets in record['loaders'].items():
        if not sets['card'] == sets['pinned'] == sets['given']:
            problems.append(f'{label}: the {board} card does not carry the pinned loaders')
    return problems


def artifacts_table(a, b):
    """Every artifact of either build, with both hashes. Missing on one side counts as different."""
    names = sorted(set(a['artifacts']) | set(b['artifacts']))
    return [(n, a['artifacts'].get(n), b['artifacts'].get(n)) for n in names]


# rauc info verifies the replayed bundle and reads its manifest with unsquashfs. Without either, every bundle
# would fail verification: a fault of the host that would read as one of the builds.
REPLAY_TOOLS = ('rauc', 'unsquashfs')


def rauc_verifies(bundle, cert):
    run = subprocess.run(['rauc', 'info', f'--keyring={cert}', str(bundle)], capture_output=True, text=True)
    return run.returncode == 0


def replay(folder_a, a, folder_b, b, cert, verify=rauc_verifies):
    """B's payload [0, N) with A's signing output [N, end) must be A's bundle, and verify; tampering must not."""
    data_a, data_b = (Path(f, 'bundle.raucb').read_bytes() for f in (folder_a, folder_b))
    n = a['bundle']['payload_end']
    if b['bundle']['payload_end'] != n:
        return [f'payload ends differ: {n} and {b["bundle"]["payload_end"]}']
    rebuilt = data_b[:n] + data_a[n:]
    problems = [] if sha256(rebuilt) == a['bundle']['sha256'] else ['the replayed bundle is not A\'s bundle']
    with tempfile.TemporaryDirectory() as tmp:
        cases = {'replayed': (rebuilt, True),
                 'altered payload': (rebuilt[:n // 2] + bytes([rebuilt[n // 2] ^ 1]) + rebuilt[n // 2 + 1:], False),
                 'cut signing output': (rebuilt[:-1], False)}
        for name, (data, good) in cases.items():
            path = Path(tmp, name.replace(' ', '-') + '.raucb')
            path.write_bytes(data)
            if verify(path, cert) != good:
                problems.append(f'{name} bundle {"fails" if good else "passes"} verification')
    return problems


def flatten(value, prefix=''):
    if isinstance(value, dict):
        return {k: v for key, item in value.items() for k, v in flatten(item, f'{prefix}{key}.').items()}
    if isinstance(value, list):
        return {k: v for i, item in enumerate(value) for k, v in flatten(item, f'{prefix}{i}.').items()}
    return {prefix.rstrip('.'): value}


def receipts(folder_a, folder_b):
    """Field by field. Paths and signing digests differ by design and are listed apart; nothing else may."""
    ra, rb = (flatten(json.loads(Path(f, 'receipt.json').read_text())) for f in (folder_a, folder_b))
    differ = sorted(k for k in set(ra) | set(rb) if ra.get(k) != rb.get(k))
    apart = [k for k in differ if any(word in k.lower() for word in APART)]
    return apart, [f'receipt field {k} differs' for k in differ if k not in apart]


def commit_identity(repo, commit):
    full = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--verify', f'{commit}^{{commit}}'],
                          capture_output=True, text=True, check=True).stdout.strip()
    bare = subprocess.run(['git', '-C', str(repo), 'show', f'{full}:VERSION'], capture_output=True, text=True,
                          check=True).stdout.strip()
    return full, bare, f'{bare}+{full[:12]}'


def judge(args, verify=rauc_verifies):
    (fa, a), (fb, b) = load(args.a), load(args.b)
    problems = kept_intact(fa, a) + kept_intact(fb, b)
    mode = 'fixture' if args.proof == 'proof1' else 'release'
    problems += [f'{f.name}: a {r["mode"]} build, not {mode}' for f, r in ((fa, a), (fb, b)) if r['mode'] != mode]
    if args.proof == 'proof1':
        want = expected_stamps(fixture.VERSION, fixture.BUILD_ID)
    else:
        full, bare, build_id = commit_identity(args.repo, args.commit)
        want = expected_stamps(bare, build_id)
        problems += [f'{f.name}: built from {r["commit"][:12]}, not {full[:12]}' for f, r in ((fa, a), (fb, b))
                     if r['commit'] != full]
    for label, record in (('A', a), ('B', b)):
        problems += stamps_hold(label, record, want) + loaders_hold(label, record)
    table = artifacts_table(a, b)
    problems += [f'artifact {n} differs' for n, x, y in table if x is None or x != y]
    problems += replay(fa, a, fb, b, args.cert, verify)
    apart = []
    if args.proof == 'proof2':
        apart, differ = receipts(fa, fb)
        problems += differ
    return a, b, table, apart, problems


def report(args, a, b, table, apart, problems):
    lines = [f'# {args.proof}: {a["commit"]} (A) and {b["commit"]} (B)', '',
             f'{len(table)} artifacts, {sum(x == y for _, x, y in table)} equal. '
             f'Result: {"PASS" if not problems else "FAIL"}.', '',
             '| Artifact | A sha256 | B sha256 | Equal |', '|---|---|---|---|']
    lines += [f'| {n} | `{x}` | `{y}` | {"yes" if x == y else "NO"} |' for n, x, y in table]
    lines += ['', f'Bundle payload end N = {a["bundle"]["payload_end"]}; A whole {a["bundle"]["sha256"]}, '
              f'B whole {b["bundle"]["sha256"]} (the signing output differs by its time).']
    if apart:
        lines += ['', 'Receipt fields judged apart (paths, signing digests): ' + ', '.join(apart)]
    lines += ['', 'Problems: ' + ('none' if not problems else '')] + [f'- {p}' for p in problems]
    text = '\n'.join(lines) + '\n'
    if args.report:
        Path(args.report).write_text(text)
    print(text)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('proof', choices=('proof1', 'proof2'))
    parser.add_argument('a')
    parser.add_argument('b')
    parser.add_argument('--cert', required=True, metavar='PEM')
    parser.add_argument('--repo', help='proof2: the checkout that holds COMMIT')
    parser.add_argument('--commit', help='proof2: the commit both builds must be (the tag target)')
    parser.add_argument('--report')
    args = parser.parse_args(argv[1:])
    if args.proof == 'proof2' and not (args.repo and args.commit):
        parser.error('proof2 needs --repo and --commit')
    missing = [name for name in REPLAY_TOOLS if not shutil.which(name)]
    if missing:
        parser.error(f'{" and ".join(missing)} not on PATH: rauc info verifies the replayed bundle with both')
    a, b, table, apart, problems = judge(args)
    report(args, a, b, table, apart, problems)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
