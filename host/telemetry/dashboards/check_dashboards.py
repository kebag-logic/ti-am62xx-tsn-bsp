#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Checks every dashboard of this folder against the rules of its README.md.

Each file must have:
  - a uid milan-<name>, the tag milan-board, no editing in Grafana, a 5 s refresh;
  - the $board variable from label_values(milan_exporter_build_info, board), a family and label of the page;
  - the datasource milan-prometheus on every panel, query, variable and annotation;
  - board=~"$board" in every selector, so no board or instance is fixed;
  - only families the merged exporter serves (the # TYPE lines of its page, from exporter_page.py), each
    selector naming one; up only in the Overview's reporting query;
  - every query read into its operands: each label a selector matches, an aggregation groups by, a binary
    operation matches on or a label function reads is one its operand carries, and each label a legend
    names one the result keeps; the same for every variable and annotation query;
  - nothing that turns a missing family into zero; no rate window shorter than four scrapes; a stat, gauge or bar
    gauge read by instant queries only; a stacked panel repeated per board; a coloured table cell with no
    reading shown as unknown;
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
BOARD_FAMILY = "milan_exporter_build_info"
BOARD_QUERY = f"label_values({BOARD_FAMILY}, board)"
BOARD_MATCH = 'board=~"$board"'
TAG = "milan-board"
# A variable query: the forms Grafana's Prometheus datasource runs that this check reads.
VARIABLE_QUERY = re.compile(r"(label_values|query_result)\s*\((.*)\)", re.S)
# Variables that run no query.
QUIET_VARIABLES = {"custom", "constant", "interval"}

# The one series of Prometheus's own a dashboard may read: whether a board's scrape answered. Only Prometheus
# knows a scrape failed, so the Overview's reporting column needs it, and only that query may read it.
PROMETHEUS = {"up"}
PROMETHEUS_LABELS = {"board", "instance", "job"}
REPORTING = ("milan-overview", "Boards", "A")        # dashboard uid, panel title, query refId
# A table cell with no reading: shown as unknown, in no state's colour, before any mapping by value.
UNKNOWN = {"text": "unknown", "color": "transparent", "index": 0}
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
AGGREGATIONS = {"sum", "min", "max", "avg", "group", "stddev", "stdvar", "count", "count_values", "bottomk", "topk",
                "quantile", "limitk", "limit_ratio"}
WITH_A_PARAMETER = {"count_values", "bottomk", "topk", "quantile", "limitk", "limit_ratio"}
SELECTING = {"bottomk", "topk", "limitk", "limit_ratio"}      # these keep each series they pick, labels and all
# binary operators, the loosest first; each level binds its operands tighter than the one before
BINARY = ({"or"}, {"and", "unless"}, {"==", "!=", "<=", "<", ">=", ">"}, {"+", "-"}, {"*", "/", "%", "atan2"}, {"^"})
SCALARS = {"time", "scalar", "pi"}
MATCH_OPS = ("=", "!=", "=~", "!~")


class Unreadable(Exception):
    """A query this reader cannot read: a finding, as Grafana would show it to no one."""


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


class Query:
    """One query, read into its operands as Prometheus evaluates it. Each operand carries the labels its series
    have: a selector its family's, an aggregation those it keeps, a binary operation those its matching leaves.
    So a label read, grouped or matched on is checked against the operand it applies to, and a legend against the
    result. It reads the forms PromQL has, not Grafana's other query languages."""

    def __init__(self, where, expr, families, reporting=False):
        self.where, self.families, self.reporting = where, families, reporting
        self.items, problems = tokens(expr)
        self.at = 0
        self.findings = [f"{where}: {problem}" for problem in problems]
        self.names = set()          # the families it reads
        self.unknown = False        # a family the page lacks: its labels are unknown, so no label is judged
        self.labels = None          # the result's labels; None for a scalar
        if problems:
            return
        try:
            self.labels = self.expression(0)
            if self.at < len(self.items):
                raise Unreadable(f"{self.text()!r} after the end")
        except Unreadable as error:
            self.findings.append(f"{where}: cannot read the query: {error}")

    # ---- tokens ----
    def peek(self, ahead=0):
        k = self.at + ahead
        return self.items[k] if k < len(self.items) else ("end", "")

    def text(self, ahead=0):
        return self.peek(ahead)[1]

    def take(self, expected=None):
        kind, text = self.peek()
        if kind == "end" or (expected is not None and text != expected):
            raise Unreadable(f"{expected!r} expected, found {text or 'the end'!r}")
        self.at += 1
        return kind, text

    def need(self, labels, have, what):
        """A finding for each label of labels that have, an operand's labels, lacks."""
        if self.unknown:
            return
        for label in sorted(set(labels) - have - {"__name__"}):
            self.findings.append(f"{self.where}: {what} {label}, which none of its families has")

    # ---- expressions ----
    def expression(self, level):
        """The labels of an expression whose loosest operator is at this level of BINARY."""
        if level == len(BINARY):
            return self.unary()
        left = self.expression(level + 1)
        while self.text() in BINARY[level]:
            operator = self.take()[1]
            if self.text() == "bool":
                self.take()
            matching = self.clause(("on", "ignoring"))
            grouping = self.clause(("group_left", "group_right"), optional_list=True)
            right = self.expression(level if operator == "^" else level + 1)      # ^ is right-associative
            left = self.combine(operator, matching, grouping, left, right)
        return left

    def clause(self, words, optional_list=False):
        """(word, its labels) of an on, ignoring, group_left or group_right; None when absent."""
        if self.text() not in words:
            return None
        word = self.take()[1]
        return word, self.label_list() if self.text() == "(" or not optional_list else set()

    def label_list(self):
        self.take("(")
        labels = set()
        while self.text() != ")":
            kind, text = self.take()
            if kind == "name":
                labels.add(text)
            elif text != ",":
                raise Unreadable(f"a label list holds {text!r}")
        self.take(")")
        return labels

    def combine(self, operator, matching, grouping, left, right):
        """The labels of left operator right, as Prometheus labels its result."""
        if left is None or right is None:               # a scalar on one side: the vector's series, as they are
            return right if left is None else left
        word, labels = matching or (None, set())
        if word == "on":
            self.need(labels, left, "matches on")
            self.need(labels, right, "matches on")
        elif word == "ignoring":
            self.need(labels, left | right, "ignores")
        side, include = grouping or (None, set())
        if operator == "or":
            return left | right
        if operator in ("and", "unless"):
            return left
        if side == "group_left":
            self.need(include, right, "group_left takes")
            return left | include
        if side == "group_right":
            self.need(include, left, "group_right takes")
            return right | include
        if word == "on":                                # one to one: only the labels matched on remain
            return set(labels)
        return left - labels

    def unary(self):
        if self.text() in ("-", "+"):
            self.take()
            return self.unary()
        labels = self.primary()
        while True:                                     # a range, a subquery, offset or @: the same series
            kind, text = self.peek()
            if kind == "range":
                self.take()
            elif text == "offset":
                self.take()
                if self.text() == "-":
                    self.take()
                if self.peek()[0] != "number":
                    raise Unreadable("offset without a duration")
                self.take()
            elif text == "@":
                self.take()
                if self.text() in ("start", "end"):
                    self.take()
                    self.take("(")
                    self.take(")")
                elif self.peek()[0] == "number":
                    self.take()
                else:
                    raise Unreadable("@ without a time")
            else:
                return labels

    def primary(self):
        kind, text = self.peek()
        if kind in ("number", "string"):
            self.take()
            return None
        if text == "(":
            self.take()
            labels = self.expression(0)
            self.take(")")
            return labels
        if text == "{":
            return self.selector(None)
        if kind == "name" and text in AGGREGATIONS and self.text(1) in ("(", "by", "without"):
            return self.aggregation()
        if kind == "name" and self.text(1) == "(":
            return self.function()
        if kind == "name" and text in ("inf", "nan"):
            self.take()
            return None
        if kind == "name":
            return self.selector(self.take()[1])
        raise Unreadable(f"{text or 'the end'!r} where a value belongs")

    # ---- selectors ----
    def selector(self, name):
        matchers = self.matchers() if self.text() == "{" else []
        family = self.family(name, matchers)
        if family is None:
            return set()
        self.names.add(family)
        self.findings += check_family(self.where, family, matchers, self.families, self.reporting)
        if family in self.families:
            return set(self.families[family])
        if family in PROMETHEUS and self.reporting:
            return set(PROMETHEUS_LABELS)
        self.unknown = True
        return set()

    def matchers(self):
        self.take("{")
        found = []
        while self.text() != "}":
            if self.text() == ",":
                self.take()
                continue
            label, op, value = self.peek(), self.peek(1), self.peek(2)
            if label[0] != "name" or op[1] not in MATCH_OPS or value[0] != "string":
                raise Unreadable(f"a selector holds {' '.join(t for _, t in (label, op, value))!r}, "
                                 'not label op "value"')
            self.at += 3
            found.append((label[1], op[1], unquote(value[1])))
        self.take("}")
        return found

    def family(self, name, matchers):
        """The one family a selector reads, or None with a finding. A name, or a single __name__="...": a
        negation, a pattern or a second name could read families no rule saw."""
        by_name = [(op, value) for label, op, value in matchers if label == "__name__"]
        if name is not None:
            if by_name:
                self.findings.append(f"{self.where}: {name} is named twice, by itself and by __name__")
            return name
        if not by_name:
            self.findings.append(f"{self.where}: a selector with no family name, which reads every family of "
                                 "the board")
            return None
        if len(by_name) > 1 or by_name[0][0] != "=":
            shown = ", ".join(f'__name__{op}"{value}"' for op, value in by_name)
            self.findings.append(f"{self.where}: {shown} is not one family: __name__ takes one = and one name")
            return None
        return by_name[0][1]

    # ---- aggregations and functions ----
    def aggregation(self):
        name = self.take()[1]
        clause = self.clause(("by", "without"))
        self.take("(")
        made = set()
        if name in WITH_A_PARAMETER:
            kind, text = self.peek()
            if name == "count_values":                  # its parameter is the label it makes
                if kind != "string":
                    raise Unreadable("count_values takes its label first")
                self.take()
                made.add(unquote(text))
            else:
                self.expression(0)
            self.take(",")
        inner = self.expression(0)
        self.take(")")
        clause = clause or self.clause(("by", "without"))
        if inner is None:
            raise Unreadable(f"{name} of a scalar")
        word, labels = clause or (None, set())
        self.need(labels, inner, f"{name} groups {word}")
        if name in SELECTING:
            return inner
        if word == "by":
            return set(labels) | made
        if word == "without":
            return inner - labels | made
        return made

    def function(self):
        name = self.take()[1]
        self.take("(")
        args = []
        while self.text() != ")":
            if args:
                self.take(",")
            kind, text = self.peek()
            if kind == "string" and self.text(1) in (",", ")"):
                self.take()
                args.append(("string", unquote(text)))
            else:
                args.append(("value", self.expression(0)))
        self.take(")")
        if name in ("label_replace", "label_join"):
            return self.label_function(name, args)
        if name in SCALARS:
            return None
        if name in ("vector", "absent", "absent_over_time"):    # one series, no labels
            return set()
        vectors = [labels for kind, labels in args if kind == "value" and labels is not None]
        if not vectors:
            return None
        return vectors[0] - {"le"} if name == "histogram_quantile" else vectors[0]

    def label_function(self, name, args):
        """label_replace(v, dst, replacement, src, regex), label_join(v, dst, separator, src...): each source
        label is v's, then v's labels and dst."""
        inner = args[0][1] if args and args[0][0] == "value" else None
        strings = [text for kind, text in args[1:] if kind == "string"]
        if inner is None or len(strings) != len(args) - 1 or len(strings) < (4 if name == "label_replace" else 2):
            raise Unreadable(f"{name} takes a vector, then its strings")
        sources = strings[2:3] if name == "label_replace" else strings[2:]
        self.need({label for label in sources if label}, inner, f"{name} reads")
        return inner | {strings[0]}


def check_expr(where, expr, families, reporting=False):
    """(findings, the result's labels or None for a scalar, whether a family's labels are unknown) of one query."""
    query = Query(where, expr, families, reporting)
    findings = query.findings
    if "up" in query.names and reporting and not UP_OVER_THE_RANGE.search(expr):
        findings.append(f"{where}: reads up but not max_over_time(up[$__range]), so a board that stops answering "
                        "loses its row instead of showing 0")
    if ZERO_FILL.search(expr):
        findings.append(f"{where}: fills a missing family with a value; absent must stay absent")
    for count, unit in WINDOW.findall(expr):
        if int(count) * SECONDS[unit] < SHORTEST_WINDOW_S:
            findings.append(f"{where}: window [{count}{unit}] holds under four scrapes; use $__rate_interval")
    return findings, query.labels, query.unknown


def check_family(where, name, matchers, families, reporting=False):
    findings = []
    if ("board", "=~", "$board") not in matchers:
        findings.append(f'{where}: {name} without {BOARD_MATCH}')
    if any(label == "instance" and not value.startswith("$") for label, _, value in matchers):
        findings.append(f"{where}: {name} fixes an instance")
    if name not in families and not (name in PROMETHEUS and reporting):
        where_up = " (up only in the Overview's reporting query)" if name in PROMETHEUS else ""
        findings.append(f"{where}: {name} is not a family the exporter publishes{where_up}")
        return findings
    known = families.get(name, PROMETHEUS_LABELS) | {"__name__"}
    for label in sorted({label for label, _, _ in matchers} - known):
        findings.append(f"{where}: {name} has no label {label}")
    return findings


def variable_query(variable):
    query = variable.get("query")
    return query.get("query", "") if isinstance(query, dict) else query or ""


def split_last_argument(text):
    """(all but the last argument, the last) of a comma-separated argument list, commas inside brackets or
    strings left alone; (text, None) with one argument."""
    depth, quote, cut = 0, None, None
    for k, char in enumerate(text):
        if quote:
            quote = None if char == quote and text[k - 1] != "\\" else quote
        elif char in "\"'`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            cut = k
    return (text, None) if cut is None else (text[:cut], text[cut + 1:].strip())


def variable_exprs(where, query):
    """(findings, [(expr, the label it reads or None)]) of a variable's query: label_values(expr, label) or
    query_result(expr); anything else is a query this check cannot read."""
    match = VARIABLE_QUERY.fullmatch(query.strip())
    if not match:
        return [f"{where}: {query!r} is not label_values(query, label) or query_result(query)"], []
    function, inside = match.groups()
    if function == "query_result":
        return [], [(inside, None)]
    expr, label = split_last_argument(inside)
    if label is None:
        return [f"{where}: label_values({inside}) reads every series of every board"], []
    return [], [(expr, label)]


def check_variables(name, dashboard, families):
    """The $board picker, from the family the page declares with its board label, then every other variable:
    each query one the panel rules hold, or one this check refuses."""
    findings, board = [], False
    for variable in dashboard.get("templating", {}).get("list", []):
        kind, query = variable.get("type", "query"), variable_query(variable)
        where = f"{name}: variable ${variable.get('name')}"
        if kind in QUIET_VARIABLES:
            continue
        if kind != "query":
            findings.append(f"{where} is of type {kind!r}, which this check cannot read")
            continue
        if variable.get("name") == "board":
            board = True
            findings += check_board_query(name, variable, query, families)
            continue
        if datasource_uid(variable) != DATASOURCE:
            findings.append(f"{where} does not use the datasource {DATASOURCE}")
        found, exprs = variable_exprs(where, query)
        findings += found
        for expr, label in exprs:
            found, labels, unknown = check_expr(where, expr, families)
            findings += found
            if label is not None and labels is not None and not unknown and label not in labels:
                findings.append(f"{where}: lists {label}, which none of its families has")
    if not board:
        findings.append(f"{name}: no $board variable")
    return findings


def check_board_query(name, variable, query, families):
    findings = []
    if query != BOARD_QUERY:
        findings.append(f"{name}: $board comes from {query!r}, not {BOARD_QUERY}")
    elif BOARD_FAMILY not in families:
        findings.append(f"{name}: $board lists {BOARD_FAMILY}, which the page does not declare")
    elif "board" not in families[BOARD_FAMILY]:
        findings.append(f"{name}: $board lists the board label, which {BOARD_FAMILY} lacks on the page")
    if datasource_uid(variable) != DATASOURCE:
        findings.append(f"{name}: $board does not use the datasource {DATASOURCE}")
    return findings


def annotation_expr(annotation):
    return annotation.get("expr") or annotation.get("target", {}).get("expr", "")


def check_annotations(name, dashboard, families):
    """Every annotation but Grafana's own: its query, as a panel's. A disabled one too, as a reader can turn it
    on."""
    findings = []
    for annotation in dashboard.get("annotations", {}).get("list", []):
        if annotation.get("builtIn") == 1:
            continue
        where = f"{name}: annotation {annotation.get('name')!r}"
        if datasource_uid(annotation) != DATASOURCE:
            findings.append(f"{where} does not use the datasource {DATASOURCE}")
        expr = annotation_expr(annotation)
        if not expr:
            findings.append(f"{where} has no query this check can read")
            continue
        findings += check_expr(where, expr, families)[0]
    return findings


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


def check_panel(name, panel, families, dashboard_uid=None):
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
        reporting = (dashboard_uid, panel.get("title"), target.get("refId")) == REPORTING
        found, labels, unknown = check_expr(f"{where} {target.get('refId')}", target.get("expr", ""), families,
                                            reporting)
        findings += found
        for label in sorted(set(LEGEND_LABEL.findall(target.get("legendFormat", ""))) - (labels or set())):
            if not unknown:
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
    for column in coloured_columns(panel):
        if not shows_null_first(column["properties"]):
            findings.append(f"{where}: column {column['matcher'].get('options')!r} colours a missing reading as "
                            "its base step; its first value mapping must show null as unknown")
    return findings


def coloured_columns(panel):
    """The overrides of a table that colour their cells."""
    if panel.get("type") != "table":
        return []
    return [o for o in panel.get("fieldConfig", {}).get("overrides", [])
            if any(p.get("id") == "custom.cellOptions" and p.get("value", {}).get("type") == "color-background"
                   for p in o.get("properties", []))]


def shows_null_first(properties):
    """Whether the first value mapping shows a missing reading (null or NaN) as unknown, in no state's colour."""
    mappings = next((p.get("value", []) for p in properties if p.get("id") == "mappings"), [])
    if not mappings or mappings[0].get("type") != "special":
        return False
    options = mappings[0].get("options", {})
    return options.get("match") == "null+nan" and options.get("result", {}) == UNKNOWN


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
        findings += check_variables(name, dashboard, families)
        findings += check_annotations(name, dashboard, families)
        findings += check_grid(name, dashboard)
        findings += check_links(name, dashboard, set(uids))
        for panel in query_panels(dashboard):
            findings += check_panel(name, panel, families, dashboard.get("uid"))
    if not read:
        findings.append(f"{folder}: no dashboard")
    return findings, read


def live_expr(expr):
    """The query as Grafana sends it, every board selected."""
    return expr.replace("$board", ".*").replace("$__rate_interval", "1m").replace("$__range", "1h")


def all_queries(name, dashboard):
    """(where, expr) of every query a dashboard runs: its panels', its variables' and its annotations'."""
    for panel in query_panels(dashboard):
        for target in panel.get("targets", []):
            yield f"{name}: panel {panel.get('title')!r} {target.get('refId')}", target.get("expr", "")
    for variable in dashboard.get("templating", {}).get("list", []):
        if variable.get("type", "query") == "query":
            for expr, _ in variable_exprs("", variable_query(variable))[1]:
                yield f"{name}: variable ${variable.get('name')}", expr
    for annotation in dashboard.get("annotations", {}).get("list", []):
        if annotation.get("builtIn") != 1 and annotation_expr(annotation):
            yield f"{name}: annotation {annotation.get('name')!r}", annotation_expr(annotation)


def run_live(url, read):
    """(errors, empty): queries Prometheus refuses, and queries it answers with no series."""
    errors, empty = [], []
    for name, dashboard in read:
        for where, expr in all_queries(name, dashboard):
            query = urllib.parse.urlencode({"query": live_expr(expr)})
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
