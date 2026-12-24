#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

"""Every nft table the image loads has its kernel options built in.

usage: test-nft-kernel.py KERNEL_DIR NEWDIR
  KERNEL_DIR  a kernel tree at linux.pin (local CI's PATCHED_KERNEL); only its Kconfig runs
  NEWDIR      a new folder, for the resolved configurations

  - each .nft file the tree ships (git ls-files '*.nft') names its tables'
    families and the statements it uses; FAMILIES and STATEMENTS give the
    kernel option each one needs;
  - each such option is =y in the kernel configuration as Kconfig resolves
    it: the build's parts (BUILD parts), merged by merge_config.sh, then
    olddefconfig, for the release parts and the developer parts alike. A
    later part unsetting the option, or a dependency turned off, is seen;
  - and it is in a `config_require y` line of BUILD, which stops the build
    when olddefconfig drops it.

The host's nft tests run on the host's kernel, which has every family: a
table the board's kernel refuses passes there. Only this check sees it.
A statement not in STATEMENTS needs no option of its own (it is in the
nf_tables core): a new one that does needs its line there.

Then it checks itself: each mutation in MUTATIONS, made in a copy, must fail.
No privilege, network or board needed: Kconfig writes only into NEWDIR (its
own conf program aside, built once in the kernel tree, as make config does).
Exit 0 = pass, 1 = fail, 2 = usage.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFCONFIG = "res/kernel/bosphorus_am62x_defconfig"
BOARD_PART = "res/kernel/board-pb2-sk.config"
DEVELOPER_PART = "res/kernel/developer.config"
BUILD = "build-tdm8-uac2-pb2.sh"
# the configurations an image is built from: KL_DEVELOPER's value for each
PART_SETS = {"release": "0", "developer": "1"}
# a table's family: the option that registers it
FAMILIES = {
    "ip": "CONFIG_NF_TABLES_IPV4",
    "ip6": "CONFIG_NF_TABLES_IPV6",
    "inet": "CONFIG_NF_TABLES_INET",
    "arp": "CONFIG_NF_TABLES_ARP",
    "bridge": "CONFIG_NF_TABLES_BRIDGE",
    "netdev": "CONFIG_NF_TABLES_NETDEV",
}
# a statement or expression outside the nf_tables core: the option that builds it
STATEMENTS = {
    "limit": "CONFIG_NFT_LIMIT",
    "connlimit": "CONFIG_NFT_CONNLIMIT",
    "quota": "CONFIG_NFT_QUOTA",
    "log": "CONFIG_NFT_LOG",
    "reject": "CONFIG_NFT_REJECT",
    "ct": "CONFIG_NFT_CT",
    "fib": "CONFIG_NFT_FIB",
    "snat": "CONFIG_NFT_NAT",
    "dnat": "CONFIG_NFT_NAT",
    "masquerade": "CONFIG_NFT_MASQ",
    "redirect": "CONFIG_NFT_REDIR",
    "queue": "CONFIG_NFT_QUEUE",
    "numgen": "CONFIG_NFT_NUMGEN",
    "jhash": "CONFIG_NFT_HASH",
    "symhash": "CONFIG_NFT_HASH",
    "socket": "CONFIG_NFT_SOCKET",
    "tproxy": "CONFIG_NFT_TPROXY",
    "synproxy": "CONFIG_NFT_SYNPROXY",
    "osf": "CONFIG_NFT_OSF",
    "ipsec": "CONFIG_NFT_XFRM",
    "tunnel": "CONFIG_NFT_TUNNEL",
    "fwd": "CONFIG_NFT_FWD_NETDEV",
    "dup": "CONFIG_NFT_DUP_NETDEV",
    "flowtable": "CONFIG_NFT_FLOW_OFFLOAD",
    # the bridge family's own meta keys
    "ibrname": "CONFIG_NFT_BRIDGE_META",
    "obrname": "CONFIG_NFT_BRIDGE_META",
    "ibrpvid": "CONFIG_NFT_BRIDGE_META",
    "ibrvproto": "CONFIG_NFT_BRIDGE_META",
    "broute": "CONFIG_NFT_BRIDGE_META",
}
COMMENT = re.compile(r"#.*$", re.M)
QUOTED = re.compile(r'"[^"\n]*"')
TABLE = re.compile(r"\btable\s+(\w+)\s+\w+")
WORD = re.compile(r"[A-Za-z_][\w-]*")


def shipped(root):
    """The .nft files git tracks, relative to root."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "*.nft"], capture_output=True, text=True, check=True)
    return [Path(line) for line in out.stdout.splitlines()]


def needs(text):
    """{kernel option: why} for one .nft file's text, its comments and quoted names aside."""
    rules = QUOTED.sub('""', COMMENT.sub("", text))
    found = {}
    for family in TABLE.findall(rules):
        found[FAMILIES.get(family, f"an unknown family {family}")] = f"table {family}"
    for word in WORD.findall(rules):
        if word in STATEMENTS:
            found[STATEMENTS[word]] = word
    return found


def part_sets():
    """{set name: [part, relative to ROOT]}, as BUILD lists them for config."""
    sets = {}
    for name, developer in PART_SETS.items():
        out = subprocess.run(["bash", str(ROOT / BUILD), "parts"], env={**os.environ, "KL_DEVELOPER": developer},
                             capture_output=True, text=True, check=True)
        sets[name] = [Path(line).relative_to(ROOT) for line in out.stdout.splitlines()]
    return sets


class Kconfig:
    """The kernel's own Kconfig on a set of parts: the options it resolves =y.

    Each distinct set of part contents is resolved once, into a folder of
    its own under out. CROSS_COMPILE is left out: the host's compiler is
    always there, and no nft option depends on the compiler.
    """

    def __init__(self, kernel, out):
        self.kernel, self.out, self.seen = kernel, out, {}

    def built_in(self, parts):
        key = tuple(part.read_bytes() for part in parts)
        if key not in self.seen:
            self.seen[key] = self.resolve(parts, self.out / str(len(self.seen)))
        return self.seen[key]

    def resolve(self, parts, folder):
        folder.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("CROSS_COMPILE", "KCONFIG_CONFIG")}
        env["ARCH"] = "arm64"
        self.run(["./scripts/kconfig/merge_config.sh", "-m", "-O", str(folder), "/dev/null", *map(str, parts)], env,
                 folder / "merge.log")
        config = folder / ".config"
        self.run(["make", "-s", f"KCONFIG_CONFIG={config}", "olddefconfig"], env, folder / "olddefconfig.log")
        return set(re.findall(r"^(CONFIG_\w+)=y$", config.read_text(), re.M))

    def run(self, command, env, log):
        with open(log, "w") as out:
            done = subprocess.run(command, cwd=self.kernel, env=env, stdout=out, stderr=subprocess.STDOUT)
        if done.returncode:
            raise SystemExit(f"FAIL  {' '.join(command[:2])} in {self.kernel}: exit {done.returncode}, see {log}")


def required(script):
    """The options a build script's `config_require y` lines name, their continued lines joined."""
    joined = script.replace("\\\n", " ")
    names = set()
    for line in re.findall(r"config_require\s+y\s+'[^']*'([^\n]*)", joined):
        names.update(re.findall(r"\bCONFIG_\w+", line))
    return names


def problems(root, files, sets, kconfig):
    """What is missing, one line each; [] when every table loads on the board's kernel."""
    have = {name: kconfig.built_in([root / part for part in parts]) for name, parts in sets.items()}
    kept = required((root / BUILD).read_text())
    found = []
    for rel in files:
        for option, why in sorted(needs((root / rel).read_text()).items()):
            if not option.startswith("CONFIG_"):
                found.append(f"{rel}: {option}, no kernel option known for it")
                continue
            for name, options in have.items():
                if option not in options:
                    found.append(f"{rel}: {why} needs {option}=y, not in the {name} kernel configuration as resolved")
            if option not in kept:
                found.append(f"{rel}: {why} needs {option} in a config_require y line of {BUILD}")
    return found


def replace(path, old, new):
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1))


def append(path, line):
    path.write_text(path.read_text() + line + "\n")


TELEMETRY_NFT = "milan-linux/telemetry/init/telemetry.nft"
# each must make the check fail: (what it does, edit of a copy)
MUTATIONS = [
    ("the defconfig without the inet family",
     lambda r: replace(r / DEFCONFIG, "CONFIG_NF_TABLES_INET=y\n", "")),
    ("the build script no longer requiring it",
     lambda r: replace(r / BUILD, "CONFIG_NF_TABLES_INET ", "")),
    ("limit turned off in the defconfig",
     lambda r: replace(r / DEFCONFIG, "CONFIG_NFT_LIMIT=y", "# CONFIG_NFT_LIMIT is not set")),
    ("a later part unsetting the inet family",
     lambda r: append(r / BOARD_PART, "# CONFIG_NF_TABLES_INET is not set")),
    ("IPv6 off in a later part, which drops the inet family with it",
     lambda r: append(r / BOARD_PART, "# CONFIG_IPV6 is not set")),
    ("limit unset in the developer part alone",
     lambda r: append(r / DEVELOPER_PART, "# CONFIG_NFT_LIMIT is not set")),
    ("the guard as an ip6 table",
     lambda r: replace(r / TELEMETRY_NFT, "table inet telemetry", "table ip6 telemetry")),
    ("a log statement in the guard",
     lambda r: replace(r / TELEMETRY_NFT, "counter drop", "log counter drop")),
    ("a family nft does not have",
     lambda r: replace(r / TELEMETRY_NFT, "table inet telemetry", "table inet6 telemetry")),
]


def fails(root, files, sets, kconfig):
    """Whether anything is missing: one set of parts at a time, so a mutation costs one resolution."""
    return any(problems(root, files, {name: parts}, kconfig) for name, parts in sets.items())


def self_check(files, sets, kconfig):
    """Each mutation fails in a copy of the files the check reads."""
    read = {Path(BUILD), *files, *(part for parts in sets.values() for part in parts)}
    missed = []
    for what, mutate in MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="nft-kernel-") as tmp:
            copy = Path(tmp)
            for rel in read:
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / rel, copy / rel)
            mutate(copy)
            if not fails(copy, files, sets, kconfig):
                missed.append(what)
    return missed


def main(argv):
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    kernel, out = Path(argv[1]).resolve(), Path(argv[2])
    out.mkdir()
    kconfig = Kconfig(kernel, out.resolve())
    files, sets = shipped(ROOT), part_sets()
    if Path(TELEMETRY_NFT) not in files:
        print(f"FAIL  {TELEMETRY_NFT} is not tracked: the check reads no guard")
        return 1
    found = problems(ROOT, files, sets, kconfig)
    for line in found:
        print(f"FAIL  {line}")
    if found:
        return 1                                        # the mutations edit a tree that passes
    for what in self_check(files, sets, kconfig):
        print(f"FAIL  self-check: {what} still passed")
        found.append(what)
    if found:
        return 1
    for rel in files:
        print(f"ok    {rel}: {', '.join(sorted(needs((ROOT / rel).read_text())))} built in "
              f"({', '.join(sets)} configurations, as Kconfig resolves them) and required")
    print(f"ok    {len(MUTATIONS)} mutations each fail")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
