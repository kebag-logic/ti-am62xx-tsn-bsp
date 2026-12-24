#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

"""Every nft table the image loads has its kernel options built in.

  - each .nft file the tree ships (git ls-files '*.nft') names its tables'
    families and the statements it uses; FAMILIES and STATEMENTS give the
    kernel option each one needs;
  - each such option is =y in the release defconfig (DEFCONFIG), and in a
    `config_require y` line of the PB2 build script (BUILD), which stops the
    build when olddefconfig drops it.

The host's nft tests run on the host's kernel, which has every family: a
table the board's kernel refuses passes there. Only this check sees it.
A statement not in STATEMENTS needs no option of its own (it is in the
nf_tables core): a new one that does needs its line there.

Then it checks itself: each mutation in MUTATIONS, made in a copy, must fail.
No privilege, network or board needed. Exit 0 = pass, 1 = fail.
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFCONFIG = "res/kernel/bosphorus_am62x_defconfig"
BUILD = "build-tdm8-uac2-pb2.sh"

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


def built_in(defconfig):
    """The options a defconfig sets =y."""
    return set(re.findall(r"^(CONFIG_\w+)=y$", defconfig, re.M))


def required(script):
    """The options a build script's `config_require y` lines name, their continued lines joined."""
    joined = script.replace("\\\n", " ")
    names = set()
    for line in re.findall(r"config_require\s+y\s+'[^']*'([^\n]*)", joined):
        names.update(re.findall(r"\bCONFIG_\w+", line))
    return names


def problems(root, files):
    """What is missing, one line each; [] when every table loads on the board's kernel."""
    have = built_in((root / DEFCONFIG).read_text())
    kept = required((root / BUILD).read_text())
    found = []
    for rel in files:
        for option, why in sorted(needs((root / rel).read_text()).items()):
            if not option.startswith("CONFIG_"):
                found.append(f"{rel}: {option}, no kernel option known for it")
                continue
            if option not in have:
                found.append(f"{rel}: {why} needs {option}=y in {DEFCONFIG}")
            if option not in kept:
                found.append(f"{rel}: {why} needs {option} in a config_require y line of {BUILD}")
    return found


def replace(path, old, new):
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1))


TELEMETRY_NFT = "milan-linux/telemetry/init/telemetry.nft"
# each must make the check fail: (what it does, edit of a copy)
MUTATIONS = [
    ("the defconfig without the inet family",
     lambda r: replace(r / DEFCONFIG, "CONFIG_NF_TABLES_INET=y\n", "")),
    ("the build script no longer requiring it",
     lambda r: replace(r / BUILD, "CONFIG_NF_TABLES_INET ", "")),
    ("limit turned off in the defconfig",
     lambda r: replace(r / DEFCONFIG, "CONFIG_NFT_LIMIT=y", "# CONFIG_NFT_LIMIT is not set")),
    ("the guard as an ip6 table",
     lambda r: replace(r / TELEMETRY_NFT, "table inet telemetry", "table ip6 telemetry")),
    ("a log statement in the guard",
     lambda r: replace(r / TELEMETRY_NFT, "counter drop", "log counter drop")),
    ("a family nft does not have",
     lambda r: replace(r / TELEMETRY_NFT, "table inet telemetry", "table inet6 telemetry")),
]


def self_check(files):
    """Each mutation fails in a copy of the files the check reads."""
    missed = []
    for what, mutate in MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="nft-kernel-") as tmp:
            copy = Path(tmp)
            for rel in [Path(DEFCONFIG), Path(BUILD), *files]:
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / rel, copy / rel)
            mutate(copy)
            if not problems(copy, files):
                missed.append(what)
    return missed


def main():
    files = shipped(ROOT)
    if Path(TELEMETRY_NFT) not in files:
        print(f"FAIL  {TELEMETRY_NFT} is not tracked: the check reads no guard")
        return 1
    found = problems(ROOT, files)
    for line in found:
        print(f"FAIL  {line}")
    if found:
        return 1                                        # the mutations edit a tree that passes
    for what in self_check(files):
        print(f"FAIL  self-check: {what} still passed")
        found.append(what)
    if found:
        return 1
    for rel in files:
        print(f"ok    {rel}: {', '.join(sorted(needs((ROOT / rel).read_text())))} built in and required")
    print(f"ok    {len(MUTATIONS)} mutations each fail")
    return 0


if __name__ == "__main__":
    sys.exit(main())
