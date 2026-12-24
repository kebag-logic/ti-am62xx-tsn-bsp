#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Checks every dashboard of this folder against the rules of its README.md.

Each file must have:
  - a uid milan-<name>, the tag milan-board, no editing in Grafana, a 5 s refresh;
  - the $board variable from label_values(milan_exporter_build_info, board);
  - the datasource milan-prometheus on every panel and query;
  - board=~"$board" in every selector, so no board or instance is fixed;
  - only families the merged exporter serves (the # TYPE lines of its page, from exporter_page.py), and up;
    every selector read whole, each of its labels one its family carries on that page or the scrape adds,
    each label a query groups by or a legend names one of its families carries;
  - nothing that turns a missing family into zero; no rate window shorter than four scrapes; a stat, gauge or bar
    gauge read by instant queries only; a stacked panel repeated per board;
  - no address, MAC or host path; links to dashboards that exist; panels inside the 24-column grid,
    none on top of another.

With --prometheus URL, every query also runs on that Prometheus ($board as .*). A query error fails;
an empty answer is listed, since some panels are empty on a healthy board.

usage: check_dashboards.py --page FILE [--prometheus URL] [FOLDER]
       FILE: a page of the exporter, as exporter_page.py writes it (host/telemetry/check.sh does both)
Exit 0 = pass, 1 = findings, 2 = usage.
"""

import argparse
import collections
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

# The one series of Prometheus's own a dashboard may read: whether a board's scrape answered. Only Prometheus
# knows a scrape failed, so the Overview's reporting column needs it; every other query reads the page.
PROMETHEUS = {"up"}
PROMETHEUS_LABELS = {"board", "instance", "job"}
# up ends with the target of a board gone from the network; over the time range it was there, so a query of up
# also reads max_over_time(up[$__range]), and the board keeps its row, shown as 0.
UP_OVER_THE_RANGE = re.compile(r"max_over_time\(\s*up\s*\{[^}]*\}\s*\[\$__range\]\s*\)")
# Panels that show one value now: their queries are instant, so a board whose series ended shows nothing, not the
# last value of the time range.
CURRENT_VALUE = {"stat", "gauge", "bargauge"}
# Panels of numbers: with no alerting in this version, a threshold drawn on them is the only warning. One with no
# limit says why in its description; tables and state timelines colour their cells by value mappings.
LIMITED = {"timeseries", "stat", "gauge", "bargauge"}
NO_LIMIT = re.compile(r"(^|[.:]\s)No limit: \S")
LEGEND_LABEL = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
WINDOW = re.compile(r"\[(\d+)([smhd])\]")
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
SHORTEST_WINDOW_S = 20              # four 5 s scrapes, what $__rate_interval gives
ZERO_FILL = re.compile(r"\bvector\s*\(|\babsent(_over_time)?\s*\(")
DOTTED_QUAD = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
MAC = re.compile(r"\b[0-9a-fA-F]{2}([:-][0-9a-fA-F]{2}){5}\b")
IPV6 = re.compile(r"\b[0-9a-fA-F]{1,4}::[0-9a-fA-F:]*|\b[0-9a-fA-F]{1,4}(:[0-9a-fA-F]{1,4}){4,7}\b")
LINK_UID = re.compile(r"/d/([A-Za-z0-9_-]+)")


SAMPLE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+\S+")
LABEL_PAIR = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="(?:\\.|[^"\\])*"')
# the labels Prometheus adds to every series it scrapes from a board (the kit's file discovery)
TARGET_LABELS = {"board", "instance", "job"}


def page_families(page):
    """{family: its label names} of a page of the exporter: a family is declared by its # TYPE line, so a name in
    a help text or a comment is none; its labels are those its sample lines carry, and the target's."""
    families = {name: set(TARGET_LABELS) for name in re.findall(r"^# TYPE ([a-zA-Z_:][a-zA-Z0-9_:]*) ", page, re.M)}
    for line in page.splitlines():
        sample = SAMPLE.match(line)
        if sample and sample.group(1) in families:
            families[sample.group(1)] |= set(LABEL_PAIR.findall(sample.group(2) or ""))
    return families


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


TOKEN = re.compile(r"""
    (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`)
  | (?P<range>\[[^\]]*\])
  | (?P<variable>\$[A-Za-z_][A-Za-z0-9_]*)
  | (?P<number>0x[0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:[smhdwy]|ms)?)
  | (?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)
  | (?P<op>=~|!~|!=|==|<=|>=|[-+*/%^<>=,(){}@])
  | (?P<space>\s+)
""", re.X)
GROUPING = {"by", "without", "on", "ignoring", "group_left", "group_right"}
AGGREGATIONS = {"sum", "min", "max", "avg", "group", "stddev", "stdvar", "count", "count_values", "bottomk", "topk",
                "quantile", "limitk", "limit_ratio"}
WORDS = {"and", "or", "unless", "bool", "offset", "inf", "nan"}
# label_replace(v, dst, replacement, src, regex), label_join(v, dst, separator, src...): the strings that are labels
MADE = {"label_replace": (0, [2]), "label_join": (0, "rest")}

Selector = collections.namedtuple("Selector", "name matchers")      # matchers: [(label, op, value)]
Parsed = collections.namedtuple("Parsed", "selectors grouped made used problems")


def tokens(expr):
    """The tokens of a query, spaces left out; an unknown character is a problem."""
    found, problems, at = [], [], 0
    while at < len(expr):
        match = TOKEN.match(expr, at)
        if not match:
            problems.append(f"cannot read {expr[at:at + 10]!r}")
            break
        if match.lastgroup != "space":
            found.append((match.lastgroup, match.group()))
        at = match.end()
    return found, problems


def unquote(text):
    return text[1:-1]


def parse(expr):
    """Every vector selector of a query, the labels its grouping clauses and legend name, the labels
    label_replace and label_join make, and what this reader cannot read. It reads the forms the dashboards use:
    a family name with or without {matchers}, {__name__...}, functions, aggregations, grouping clauses."""
    items, problems = tokens(expr)
    found, grouped, made, used = [], set(), set(), set()
    i = 0
    while i < len(items):
        kind, text = items[i]
        following = items[i + 1][1] if i + 1 < len(items) else ""
        if kind == "name" and text in GROUPING:
            if following == "(":
                i, labels = label_list(items, i + 1, problems)
                grouped |= labels
                continue
        elif kind == "name" and following == "(" and (text in AGGREGATIONS or text not in WORDS):
            if text in MADE:
                made_by, used_by = label_function(items, i + 1)
                made |= made_by
                used |= used_by
        elif kind == "name" and text not in AGGREGATIONS and text not in WORDS:
            matchers = []
            if following == "{":
                i, matchers = matcher_list(items, i + 1, problems)
            found.append(Selector(text, matchers))
            if following == "{":
                continue
        elif text == "{":
            i, matchers = matcher_list(items, i, problems)
            found.append(Selector(None, matchers))
            continue
        i += 1
    return Parsed(found, grouped, made, used, problems)


def label_list(items, i, problems):
    """(the index after the closing parenthesis, the label names) of a list that opens at items[i]."""
    labels, i = set(), i + 1
    while i < len(items) and items[i][1] != ")":
        kind, text = items[i]
        if kind == "name":
            labels.add(text)
        elif text != ",":
            problems.append(f"a label list holds {text!r}")
        i += 1
    return i + 1, labels


def matcher_list(items, i, problems):
    """(the index after the closing brace, [(label, op, value)]) of the matchers that open at items[i]."""
    matchers, i = [], i + 1
    while i < len(items) and items[i][1] != "}":
        if items[i][1] == ",":
            i += 1
            continue
        part = items[i:i + 3]
        if len(part) < 3 or part[0][0] != "name" or part[1][1] not in ("=", "!=", "=~", "!~") or part[2][0] != "string":
            problems.append(f"a selector holds {' '.join(t for _, t in part)!r}, not label op \"value\"")
            while i < len(items) and items[i][1] != "}":
                i += 1
            break
        matchers.append((part[0][1], part[1][1], unquote(part[2][1])))
        i += 3
    return i + 1, matchers


def label_function(items, i):
    """(labels made, labels read) of a label_replace or label_join whose arguments open at items[i]."""
    name = items[i - 1][1]
    strings, depth, braces = [], 0, 0
    for kind, text in items[i:]:
        depth += text == "("
        depth -= text == ")"
        braces += (text == "{") - (text == "}")
        if depth == 0:
            break
        if depth == 1 and not braces and kind == "string":        # an argument, not a matcher's value
            strings.append(unquote(text))
    if not strings:
        return set(), set()
    made, sources = {strings[0]}, (strings[2:3] if name == "label_replace" else strings[2:])
    return made, {label for label in sources if label}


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
    """Findings for one query; the labels its families carry, and those it makes."""
    findings, labels = [], set()
    parsed = parse(expr)
    findings += [f"{where}: {problem}" for problem in parsed.problems]
    for selector in parsed.selectors:
        for name in selector_names(where, selector, findings):
            findings += check_family(where, name, selector.matchers, families)
            labels |= families.get(name, PROMETHEUS_LABELS if name in PROMETHEUS else set())
    if any(selector.name == "up" for selector in parsed.selectors) and not UP_OVER_THE_RANGE.search(expr):
        findings.append(f"{where}: reads up but not max_over_time(up[$__range]), so a board that stops answering "
                        "loses its row instead of showing 0")
    for label in sorted((parsed.grouped | parsed.used) - labels - parsed.made - {"__name__"}):
        if labels:
            findings.append(f"{where}: groups or reads by {label}, which none of its families has")
    if ZERO_FILL.search(expr):
        findings.append(f"{where}: fills a missing family with a value; absent must stay absent")
    for count, unit in WINDOW.findall(expr):
        if int(count) * SECONDS[unit] < SHORTEST_WINDOW_S:
            findings.append(f"{where}: window [{count}{unit}] holds under four scrapes; use $__rate_interval")
    return findings, labels | parsed.made


def selector_names(where, selector, findings):
    """The family names a selector reads: its name, or its __name__ matcher's plain names."""
    if selector.name is not None:
        return [selector.name]
    by_name = [value for label, op, value in selector.matchers if label == "__name__"]
    if not by_name:
        findings.append(f"{where}: a selector with no family name, which reads every family of the board")
        return []
    names = expand(by_name[0])
    if names is None:
        findings.append(f"{where}: __name__ pattern {by_name[0]!r} is more than names, groups and |")
        return []
    if len(names) > 1:
        findings.append(f"{where}: {by_name[0]!r} reads several families in one selector, whose label sets "
                        "collide once a function drops the name")
    return sorted(names)


def check_family(where, name, matchers, families):
    findings = []
    if ("board", "=~", "$board") not in matchers:
        findings.append(f'{where}: {name} without {BOARD_MATCH}')
    if any(label == "instance" and not value.startswith("$") for label, _, value in matchers):
        findings.append(f"{where}: {name} fixes an instance")
    if name not in families and name not in PROMETHEUS:
        findings.append(f"{where}: {name} is not a family the exporter publishes")
        return findings
    known = families.get(name, PROMETHEUS_LABELS) | {"__name__"}
    for label in sorted({label for label, _, _ in matchers} - known):
        findings.append(f"{where}: {name} has no label {label}")
    return findings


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
    for target in targets:
        if datasource_uid(target) != DATASOURCE:
            findings.append(f"{where}: query {target.get('refId')} does not use {DATASOURCE}")
        found, labels = check_expr(f"{where} {target.get('refId')}", target.get("expr", ""), families)
        findings += found
        for label in sorted(set(LEGEND_LABEL.findall(target.get("legendFormat", ""))) - labels):
            if labels:
                findings.append(f"{where} {target.get('refId')}: its legend names {label}, which its series lack")
    stacking = panel.get("fieldConfig", {}).get("defaults", {}).get("custom", {}).get("stacking", {})
    if stacking.get("mode") in ("normal", "percent") and panel.get("repeat") != "board":
        findings.append(f"{where}: stacks its series without a panel per board, so two boards add up")
    if panel.get("type") in CURRENT_VALUE and any(t.get("instant") is not True or t.get("range") is not False
                                                  for t in targets):
        findings.append(f"{where}: a current value from a range query, which keeps a gone board's last reading")
    if str(panel.get("fieldConfig", {}).get("defaults", {}).get("noValue", "")).strip() == "0":
        findings.append(f"{where}: noValue 0 shows a missing family as zero")
    if panel.get("type") in LIMITED and not draws_a_limit(panel) and not NO_LIMIT.search(panel.get("description", "")):
        findings.append(f"{where}: draws no threshold, and its description gives no 'No limit: <why>'")
    return findings


def draws_a_limit(panel):
    """Whether the panel shows a threshold step past its base: a time series only with its thresholds style on."""
    config = panel.get("fieldConfig", {})
    defaults = config.get("defaults", {})
    steps = defaults.get("thresholds", {}).get("steps", [])[1:]
    style = defaults.get("custom", {}).get("thresholdsStyle", {}).get("mode", "off")
    for override in config.get("overrides", []):
        for prop in override.get("properties", []):
            if prop.get("id") == "thresholds":
                steps += prop.get("value", {}).get("steps", [])[1:]
            elif prop.get("id") == "custom.thresholdsStyle":
                style = prop.get("value", {}).get("mode", style)
    return bool(steps) and (panel.get("type") != "timeseries" or style != "off")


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
