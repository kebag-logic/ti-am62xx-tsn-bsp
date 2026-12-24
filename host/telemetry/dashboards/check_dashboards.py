#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Checks every dashboard of this folder against the rules of its README.md.

Each file must have:
  - a uid milan-<name>, the tag milan-board, no editing in Grafana, a 5 s refresh;
  - the $board variable from label_values(milan_exporter_build_info, board);
  - the datasource milan-prometheus on every panel and query;
  - board=~"$board" in every selector, so no board or instance is fixed;
  - only families the merged exporter serves (the # TYPE lines of its page, from exporter_page.py), or a
    planned family on a panel whose description says "needs the next firmware";
  - nothing that turns a missing family into zero; no rate window shorter than four scrapes;
  - no address, MAC or host path; links to dashboards that exist; panels inside the 24-column grid,
    none on top of another.

With --prometheus URL, every query also runs on that Prometheus ($board as .*). A query error fails;
an empty answer is listed, since some panels are empty on a healthy board.

usage: check_dashboards.py --page FILE [--prometheus URL] [FOLDER]
       FILE: a page of the exporter, as exporter_page.py writes it (host/telemetry/check.sh does both)
Exit 0 = pass, 1 = findings, 2 = usage.
"""

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATASOURCE = "milan-prometheus"
BOARD_QUERY = "label_values(milan_exporter_build_info, board)"
BOARD_MATCH = 'board=~"$board"'
TAG = "milan-board"
NEXT_FIRMWARE = "needs the next firmware"

# Families the dashboards may show before the board publishes them. Their panels say NEXT_FIRMWARE.
PLANNED = {
    # the follow-up exporter PR: the media mode of milan-mediad's block, eth0's driver counters, the qdiscs
    "milan_media_mode_info", "milan_media_pto_short",
    "milan_eth_tx_priority_frames_total", "milan_eth_tx_priority_bytes_total",
    "milan_eth_tx_priority_drop_frames_total", "milan_eth_tx_priority_drop_bytes_total",
    "milan_eth_host_tx_priority_frames_total", "milan_eth_errors_total",
    "milan_qdisc_bytes_total", "milan_qdisc_packets_total", "milan_qdisc_drops_total", "milan_qdisc_backlog_bytes",
    # the loops' own figures, published by milan-mediad (design 3.3)
    "board_loop_work_seconds_total", "board_loop_work_seconds", "board_loop_slow_passes_total",
}
# Prometheus's own series per target
PROMETHEUS = {"up", "scrape_duration_seconds", "scrape_samples_scraped"}

FAMILY = re.compile(r"\b((?:milan|board)_[a-z0-9_]+|up|scrape_duration_seconds|scrape_samples_scraped)\b")
NAME_MATCH = re.compile(r'__name__=~?"([^"]*)"')
# functions whose result has no __name__: several families of one name match then share label sets
NAME_DROPPING = re.compile(r"\b(rate|irate|increase|delta|idelta|deriv|changes|resets|[a-z]+_over_time)\s*\(\s*$")
WINDOW = re.compile(r"\[(\d+)([smhd])\]")
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
SHORTEST_WINDOW_S = 20              # four 5 s scrapes, what $__rate_interval gives
ZERO_FILL = re.compile(r"\bvector\s*\(|\babsent(_over_time)?\s*\(")
DOTTED_QUAD = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
MAC = re.compile(r"\b[0-9a-fA-F]{2}([:-][0-9a-fA-F]{2}){5}\b")
IPV6 = re.compile(r"\b[0-9a-fA-F]{1,4}::[0-9a-fA-F:]*|\b[0-9a-fA-F]{1,4}(:[0-9a-fA-F]{1,4}){4,7}\b")
LINK_UID = re.compile(r"/d/([A-Za-z0-9_-]+)")


def page_families(page):
    """The families a page of the exporter declares: each has its # TYPE line, so a name in a help text, a
    label or a source comment is none."""
    return set(re.findall(r"^# TYPE ((?:milan|board)_[a-z0-9_]+) ", page, re.M))


def all_panels(dashboard):
    """Every panel, those inside rows too."""
    for panel in dashboard.get("panels", []):
        yield panel
        yield from panel.get("panels", [])


def query_panels(dashboard):
    return [p for p in all_panels(dashboard) if p.get("type") not in ("row", "text")]


def datasource_uid(holder):
    source = holder.get("datasource")
    return source.get("uid") if isinstance(source, dict) else source


def selectors(expr, start):
    """The text between the braces that open at expr[start], or None when no brace opens there."""
    if start >= len(expr) or expr[start] != "{":
        return None
    end = expr.find("}", start)
    return expr[start + 1:end] if end > 0 else None


def quoted_spans(expr):
    """The spans of quoted text, label values and __name__ matches, which FAMILY must not read as series."""
    return [m.span() for m in re.finditer(r'"[^"]*"', expr)]


def expand(pattern):
    """The names a __name__ pattern of plain names, groups and | matches; None for any other regex."""
    group = re.search(r"\(([^()]*)\)", pattern)
    if group:
        names = set()
        for alternative in group.group(1).split("|"):
            more = expand(pattern[:group.start()] + alternative + pattern[group.end():])
            if more is None:
                return None
            names |= more
        return names
    if not re.fullmatch(r"[a-z0-9_|]+", pattern):
        return None
    return set(pattern.split("|"))


def check_expr(where, expr, families):
    """Findings for one query; the planned families it names."""
    findings, planned = [], set()
    quoted = quoted_spans(expr)
    bare = "".join(" " if any(a <= i < b for a, b in quoted) else c for i, c in enumerate(expr))
    for match in FAMILY.finditer(bare):
        name = match.group(1)
        if bare[match.end():match.end() + 1] == "(" or (name == "up" and bare[match.end():match.end() + 1] != "{"):
            continue                    # a function or a word, not a series
        if re.search(r"\b(by|on|without|ignoring|group_left|group_right)\s*\([^)]*$", bare[:match.start()]):
            continue                    # a label list
        text = selectors(expr, match.end())
        findings += check_family(where, name, text, families, planned)
    for match in NAME_MATCH.finditer(expr):
        text = selectors(expr, expr.rfind("{", 0, match.start()))
        names = expand(match.group(1))
        if names is None:
            findings.append(f"{where}: __name__ pattern {match.group(1)!r} is more than names, groups and |")
            continue
        for name in sorted(names):
            findings += check_family(where, name, text, families, planned)
        if len(names) > 1 and NAME_DROPPING.search(expr[:expr.rfind("{", 0, match.start())]):
            findings.append(f"{where}: {match.group(1)!r} inside a function that drops the name: "
                            "two families with one label set collide")
    if ZERO_FILL.search(expr):
        findings.append(f"{where}: fills a missing family with a value; absent must stay absent")
    for count, unit in WINDOW.findall(expr):
        if int(count) * SECONDS[unit] < SHORTEST_WINDOW_S:
            findings.append(f"{where}: window [{count}{unit}] holds under four scrapes; use $__rate_interval")
    return findings, planned


def check_family(where, name, text, families, planned):
    findings = []
    if text is None or BOARD_MATCH not in text:
        findings.append(f'{where}: {name} without {BOARD_MATCH}')
    if text is not None and re.search(r'\binstance\s*=~?\s*"[^$]', text):
        findings.append(f"{where}: {name} fixes an instance")
    if name in PLANNED:
        planned.add(name)
    elif name not in families and name not in PROMETHEUS:
        findings.append(f"{where}: {name} is not a family the exporter publishes")
    return findings


def planned_but_served(families):
    """A planned family the exporter serves now: PLANNED and its panels' note are stale."""
    return [f"PLANNED: the exporter serves {name} now; remove it there and the note from its panels"
            for name in sorted(PLANNED & families)]


def check_board_variable(name, dashboard):
    for variable in dashboard.get("templating", {}).get("list", []):
        if variable.get("name") != "board":
            continue
        query = variable.get("query")
        query = query.get("query") if isinstance(query, dict) else query
        findings = []
        if query != BOARD_QUERY:
            findings.append(f"{name}: $board comes from {query!r}, not {BOARD_QUERY}")
        if datasource_uid(variable) != DATASOURCE:
            findings.append(f"{name}: $board does not use the datasource {DATASOURCE}")
        return findings
    return [f"{name}: no $board variable"]


def check_header(name, dashboard):
    findings = []
    if not re.fullmatch(r"milan-[a-z0-9-]+", str(dashboard.get("uid", ""))):
        findings.append(f"{name}: uid {dashboard.get('uid')!r} is not milan-<name>")
    if TAG not in dashboard.get("tags", []):
        findings.append(f"{name}: no tag {TAG}, which the dashboard links list")
    if dashboard.get("editable") is not False:
        findings.append(f"{name}: editable is not false; the files are the source")
    if dashboard.get("refresh") != "5s":
        findings.append(f"{name}: refresh {dashboard.get('refresh')!r}, not 5s, the scrape interval")
    return findings


def check_panel(name, panel, families):
    where = f"{name}: panel {panel.get('title')!r}"
    findings = []
    if datasource_uid(panel) != DATASOURCE:
        findings.append(f"{where}: datasource is not {DATASOURCE}")
    targets = panel.get("targets", [])
    if not targets:
        findings.append(f"{where}: no query")
    planned = set()
    for target in targets:
        if datasource_uid(target) != DATASOURCE:
            findings.append(f"{where}: query {target.get('refId')} does not use {DATASOURCE}")
        found, names = check_expr(f"{where} {target.get('refId')}", target.get("expr", ""), families)
        findings += found
        planned |= names
    noted = NEXT_FIRMWARE in panel.get("description", "")
    if planned and not noted:
        findings.append(f"{where}: shows {', '.join(sorted(planned))} without saying it {NEXT_FIRMWARE}")
    if noted and not planned:
        findings.append(f"{where}: says it {NEXT_FIRMWARE} but every family it shows exists")
    if str(panel.get("fieldConfig", {}).get("defaults", {}).get("noValue", "")).strip() == "0":
        findings.append(f"{where}: noValue 0 shows a missing family as zero")
    return findings


def check_grid(name, dashboard):
    findings, taken = [], []
    for panel in all_panels(dashboard):
        grid = panel.get("gridPos", {})
        try:
            x, y, w, h = (int(grid[k]) for k in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            findings.append(f"{name}: panel {panel.get('title')!r} has no whole gridPos")
            continue
        if x < 0 or w < 1 or h < 1 or x + w > 24:
            findings.append(f"{name}: panel {panel.get('title')!r} leaves the 24-column grid")
        for title, (ox, oy, ow, oh) in taken:
            if x < ox + ow and ox < x + w and y < oy + oh and oy < y + h:
                findings.append(f"{name}: panels {title!r} and {panel.get('title')!r} overlap")
        taken.append((panel.get("title"), (x, y, w, h)))
    ids = [p.get("id") for p in all_panels(dashboard)]
    if len(ids) != len(set(ids)):
        findings.append(f"{name}: two panels share an id")
    return findings


def check_text(name, text):
    """Addresses, MACs and host paths, anywhere in the file."""
    findings = []
    for label, pattern in (("an IPv4 address", DOTTED_QUAD), ("a MAC", MAC), ("an IPv6 address", IPV6)):
        for match in pattern.finditer(text):
            findings.append(f"{name}: {label} {match.group(0)!r}")
    if "/home/" in text:
        findings.append(f"{name}: a host path under /home/")
    return findings


def check_links(name, dashboard, uids):
    findings = []
    links = list(dashboard.get("links", []))
    for panel in all_panels(dashboard):
        links += panel.get("links", [])
    for link in links:
        for uid in LINK_UID.findall(link.get("url", "")):
            if uid not in uids:
                findings.append(f"{name}: a link to /d/{uid}, which no dashboard here has")
    return findings


def check_folder(folder, families):
    """Findings for every .json file of the folder; the (name, dashboard) pairs read."""
    findings, read = [], []
    for path in sorted(Path(folder).glob("*.json")):
        text = path.read_text()
        try:
            read.append((path.name, json.loads(text)))
        except json.JSONDecodeError as error:
            findings.append(f"{path.name}: not JSON: {error}")
        findings += check_text(path.name, text)
    uids = [d.get("uid") for _, d in read]
    for uid in {u for u in uids if uids.count(u) > 1}:
        findings.append(f"uid {uid!r} is used by more than one dashboard")
    for name, dashboard in read:
        findings += check_header(name, dashboard)
        findings += check_board_variable(name, dashboard)
        findings += check_grid(name, dashboard)
        findings += check_links(name, dashboard, set(uids))
        for panel in query_panels(dashboard):
            findings += check_panel(name, panel, families)
    if not read:
        findings.append(f"{folder}: no dashboard")
    return findings, read


def live_expr(expr):
    """The query as Grafana sends it, every board selected."""
    return expr.replace("$board", ".*").replace("$__rate_interval", "1m").replace("$__range", "1h")


def run_live(url, read):
    """(errors, empty): queries Prometheus refuses, and queries it answers with no series."""
    errors, empty = [], []
    for name, dashboard in read:
        for panel in query_panels(dashboard):
            for target in panel.get("targets", []):
                where = f"{name}: panel {panel.get('title')!r} {target.get('refId')}"
                query = urllib.parse.urlencode({"query": live_expr(target.get("expr", ""))})
                try:
                    with urllib.request.urlopen(f"{url}/api/v1/query?{query}", timeout=10) as answer:
                        result = json.load(answer)["data"]["result"]
                except (OSError, ValueError, KeyError) as error:
                    errors.append(f"{where}: {error}")
                    continue
                if not result:
                    empty.append(where)
    return errors, empty


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", nargs="?", default=str(HERE))
    parser.add_argument("--page", required=True, help="a page the exporter served (exporter_page.py)")
    parser.add_argument("--prometheus", help="also run every query on this Prometheus, e.g. a loopback URL")
    args = parser.parse_args(argv)
    try:
        families = page_families(Path(args.page).read_text())
    except OSError as error:
        print(f"check_dashboards: {error}", file=sys.stderr)
        return 2
    if not families:
        print(f"check_dashboards: {args.page} declares no family: not a page of the exporter", file=sys.stderr)
        return 2
    findings, read = check_folder(args.folder, families)
    findings += planned_but_served(families)
    if args.prometheus:
        errors, empty = run_live(args.prometheus.rstrip("/"), read)
        findings += errors
        for where in empty:
            print(f"  empty {where}")
    for finding in findings:
        print(f"  FAIL  {finding}")
    print(f"check_dashboards: {len(read)} dashboards, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
