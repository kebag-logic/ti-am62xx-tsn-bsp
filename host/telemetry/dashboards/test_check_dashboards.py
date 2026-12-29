#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_dashboards.py: each rule is broken once in a copy of exporter.json, and must be found.

usage: python3 -I test_check_dashboards.py    (host/telemetry/check.sh runs it)
Exit 0 = pass, 1 = fail.
"""

import ast
import copy
import itertools
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_dashboards as cd  # noqa: E402

TEMPLATE = json.loads((HERE / "exporter.json").read_text())
OVERVIEW = json.loads((HERE / "overview.json").read_text())
# the families exporter.json shows, with the labels the merged exporter's page gives them
LABELS = {
    "milan_exporter_scrape_duration_seconds": (), "milan_exporter_scrape_bytes": (),
    "milan_exporter_cpu_seconds_total": (), "milan_exporter_cpu_paused_seconds_total": (),
    "board_cgroup_memory_bytes": ("group",), "board_cgroup_memory_events_total": ("event", "group"),
    "milan_exporter_resident_bytes": (), "milan_exporter_restarts_total": (),
    "milan_exporter_source_up": ("source",), "milan_exporter_source_age_seconds": ("source",),
    "milan_exporter_read_retries_total": ("source",), "milan_exporter_rejected_total": ("reason",),
    "milan_exporter_scrapes_total": (), "milan_exporter_accept_pauses_total": (),
    "milan_exporter_read_overflows_total": (), "milan_exporter_snapshot_age_seconds": (),
    "milan_talker_underruns_total": ("index",), "milan_listener_underruns_total": ("index",),
    "board_cpu_seconds_total": ("cpu", "mode"), "milan_exporter_build_info": ("model", "version"),
    # and those the Overview reads
    "board_build_info": ("build", "kernel", "model", "version"), "board_net_bytes_total": ("dev", "direction"),
    "board_temperature_celsius": ("type", "zone"), "board_usb_net_cap_bits_per_second": (),
    "milan_gptp_gm_is_self": (), "milan_gptp_locked": (), "milan_gptp_offset_seconds": (),
    "milan_gptp_link_up": (), "milan_gptp_as_capable": (), "milan_gptp_gm_present": (), "milan_gptp_port_state": (),
    "milan_media_locked": ("descriptor", "index"), "milan_playout_underruns_total": (),
    "milan_stream_input_bound": ("index",),
}
# the values these labels have on the page, as far as the two dashboards ask for them; every other label has "x"
VALUES = {"cpu": ("0", "1"), "descriptor": ("STREAM_INPUT", "STREAM_OUTPUT"), "dev": ("eth0", "usb0"),
          "event": ("high", "oom_kill"), "group": ("system", "telemetry"), "mode": ("user", "idle", "iowait")}


def page_of(names):
    """A page declaring these families, each with a sample for each set of its labels' values."""
    lines = []
    for name in sorted(names):
        lines.append(f"# TYPE {name} gauge\n")
        for values in itertools.product(*(VALUES.get(label, ("x",)) for label in LABELS[name])):
            labels = ",".join(f'{label}="{value}"' for label, value in zip(LABELS[name], values))
            lines.append(f"{name}{{{labels}}} 0\n" if labels else f"{name} 0\n")
    return "".join(lines)


FAMILIES = cd.page_families(page_of(LABELS))


def findings(*dashboards, families=FAMILIES):
    """The checker's findings on a folder holding these dashboards, as one text."""
    with tempfile.TemporaryDirectory() as folder:
        for k, dashboard in enumerate(dashboards):
            Path(folder, f"d{k}.json").write_text(json.dumps(dashboard, indent=2))
        return "\n".join(cd.check_folder(folder, families)[0])


def boards(overview):
    return next(panel for panel in overview["panels"] if panel.get("title") == "Boards")


def column(table, name):
    """The properties of a table's column."""
    override = next(o for o in table["fieldConfig"]["overrides"] if o["matcher"] == {"id": "byName", "options": name})
    return override["properties"]


def cell(properties, value):
    """(text, colour) of a table cell, as Grafana draws it: the first value mapping that matches, else the
    threshold step the value reaches, the base step for none."""
    mappings = next((p["value"] for p in properties if p["id"] == "mappings"), [])
    for mapping in mappings:
        options = mapping["options"]
        if mapping["type"] == "special" and options["match"] == "null+nan" and (value is None or value != value):
            return options["result"].get("text"), options["result"].get("color")
        if value is None:
            continue
        if mapping["type"] == "value" and f"{value:g}" in options:
            return options[f"{value:g}"].get("text"), options[f"{value:g}"].get("color")
        if mapping["type"] == "range" and options["from"] <= value <= options["to"]:
            return options["result"].get("text"), options["result"].get("color")
    steps = next((p["value"]["steps"] for p in properties if p["id"] == "thresholds"), [{"color": "green"}])
    reached = [s for s in steps if s.get("value") is None or (value is not None and value >= s["value"])]
    return None, reached[-1]["color"]


GPTP_SELECTOR = re.compile(r'(milan_gptp_\w+)\{board=~"\$board"\}')
ARITHMETIC = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
              ast.Div: lambda a, b: a / b}


def arithmetic(node):
    """The value of a parsed sum, difference, product or == of numbers; anything else is no such query."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in ARITHMETIC:
        return ARITHMETIC[type(node.op)](arithmetic(node.left), arithmetic(node.right))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
        return int(arithmetic(node.left) == arithmetic(node.comparators[0]))
    raise ValueError(f"not arithmetic: {ast.dump(node)}")


def one_boards_value(expr, gauges):
    """The value Prometheus gives max by (board) (ARITHMETIC) for one board whose unlabelled gauges are these:
    each selector its value, == bool a 0 or 1."""
    body = re.fullmatch(r"max by \(board\) \((.*)\)", expr.strip()).group(1)
    body = GPTP_SELECTOR.sub(lambda m: repr(gauges[m.group(1).removeprefix("milan_gptp_")]), body)
    return arithmetic(ast.parse(body.replace("== bool", "=="), mode="eval").body)


# an aggregation by board of one family's readings, or of its rates guarded by them
OF_ONE_BOARD = re.compile(r"""(max|sum)\ by\ \(board\)\ \((?:
    (?P<gauge>\w+)\{(?P<of>[^}]*)\}
  | \(rate\((?P<counter>\w+)\{(?P<by>[^}]*)\}\[\$__rate_interval\]\)\ and\ (?P=counter)\{(?P=by)\}\)
    )\)""", re.X)


def one_boards_result(expr, readings):
    """The value of a query for one board: readings holds each series' value now, or its rate for a counter, as
    {(family, its labels): value}. A family with no series there makes the query empty: None."""
    empty = False

    def aggregated(match):
        nonlocal empty
        family, matchers = match["gauge"] or match["counter"], match["of"] or match["by"]
        wanted = set(re.findall(r'(\w+)="([^"]*)"', matchers))
        values = [value for (name, labels), value in readings.items() if name == family and wanted <= set(labels)]
        empty = empty or not values
        return repr({"max": max, "sum": sum}[match[1]](values)) if values else "0"

    body = OF_ONE_BOARD.sub(aggregated, expr)
    return None if empty else arithmetic(ast.parse(body, mode="eval").body)


def with_expr(expr, description=None):
    """The template with its first query replaced."""
    dashboard = copy.deepcopy(TEMPLATE)
    panel = dashboard["panels"][0]
    panel["targets"] = [{"refId": "A", "datasource": {"type": "prometheus", "uid": "milan-prometheus"},
                         "expr": expr}]
    if description is not None:
        panel["description"] = description
    return dashboard


class TemplateTest(unittest.TestCase):
    def test_the_template_passes(self):
        self.assertEqual(findings(TEMPLATE), "")

    def test_a_dashboard_without_a_panel_fails(self):
        bare = copy.deepcopy(TEMPLATE)
        bare["panels"] = []
        self.assertIn("no panel with a query", findings(bare))

    def test_an_empty_folder_fails(self):
        self.assertIn("no dashboard", findings())


class HeaderTest(unittest.TestCase):
    def test_uid_tag_editing_and_refresh(self):
        for key, value, expected in (("uid", "overview", "is not milan-<name>"), ("tags", [], "no tag milan-board"),
                                     ("editable", True, "editable is not false"), ("refresh", "1m", "not 5s")):
            with self.subTest(key=key):
                dashboard = copy.deepcopy(TEMPLATE)
                dashboard[key] = value
                self.assertIn(expected, findings(dashboard))

    def test_two_files_with_one_uid(self):
        self.assertIn("used by more than one dashboard", findings(TEMPLATE, TEMPLATE))

    def test_a_link_to_a_missing_dashboard(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][0]["links"] = [{"title": "gPTP", "url": "/d/milan-nowhere"}]
        self.assertIn("/d/milan-nowhere", findings(dashboard))
        dashboard["panels"][0]["links"] = [{"title": "itself", "url": "/d/milan-exporter?var-board=${board}"}]
        self.assertEqual(findings(dashboard), "")


class BoardVariableTest(unittest.TestCase):
    def test_no_board_variable(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["templating"]["list"] = []
        self.assertIn("no $board variable", findings(dashboard))

    def test_board_from_another_query_or_datasource(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["templating"]["list"][0]["query"] = {"query": "label_values(up, instance)"}
        self.assertIn("$board comes from", findings(dashboard))
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["templating"]["list"][0]["datasource"] = {"uid": "other"}
        self.assertIn("$board does not use the datasource", findings(dashboard))


class QueryTest(unittest.TestCase):
    def test_another_datasource(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][1]["datasource"] = {"type": "prometheus", "uid": "other"}
        dashboard["panels"][2]["targets"][0]["datasource"] = {"uid": "other"}
        text = findings(dashboard)
        self.assertIn("'Page size': datasource is not milan-prometheus", text)
        self.assertIn("'Exporter CPU': query A does not use milan-prometheus", text)

    def test_a_panel_with_no_query(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][0]["targets"] = []
        self.assertIn("no query", findings(dashboard))

    def test_a_selector_without_the_board(self):
        for expr in ("milan_exporter_scrape_bytes", 'milan_exporter_scrape_bytes{source="media"}',
                     'rate(milan_exporter_scrapes_total{board="x"}[$__rate_interval])',
                     'up{job="milan-board"}'):
            with self.subTest(expr=expr):
                self.assertIn('without board=~"$board"', findings(with_expr(expr)))

    def test_every_selector_of_a_query_needs_the_board(self):
        expr = 'milan_exporter_resident_bytes{board=~"$board"} / board_cgroup_memory_bytes{group="telemetry"}'
        self.assertIn('board_cgroup_memory_bytes without board=~"$board"', findings(with_expr(expr)))

    def test_a_fixed_instance(self):
        expr = 'milan_exporter_scrape_bytes{instance="loopback:19101", board=~"$board"}'
        self.assertIn("fixes an instance", findings(with_expr(expr)))

    def test_a_family_the_exporter_does_not_publish(self):
        self.assertIn("milan_exporter_typo is not a family",
                      findings(with_expr('milan_exporter_typo{board=~"$board"}')))

    def test_a_selector_names_one_family_by_one_equality(self):
        # A's round-2 cases: a negation read four scrape_* families; a second name hid behind a real one
        for expr in ('{__name__!="milan_exporter_scrape_bytes",job="milan-board",board=~"$board"}',
                     '{__name__=~"milan_exporter_scrape_bytes",board=~"$board"}',
                     '{__name__="milan_exporter_scrape_bytes",__name__="nonexistent_metric",board=~"$board"}'):
            with self.subTest(expr=expr):
                self.assertIn("is not one family: __name__ takes one = and one name", findings(with_expr(expr)))
        self.assertIn("named twice", findings(with_expr(
            'milan_exporter_scrape_bytes{__name__="nonexistent_metric",board=~"$board"}')))
        self.assertEqual(findings(with_expr('{__name__="milan_exporter_scrape_bytes",board=~"$board"}')), "")
        self.assertIn("milan_tipo_underruns_total is not a family",
                      findings(with_expr('{__name__="milan_tipo_underruns_total",board=~"$board"}')))

    def test_label_lists_and_label_values_are_not_families(self):
        expr = ('sum by (board, mode) (rate(board_cpu_seconds_total{mode="milan_mode", board=~"$board"}'
                '[$__rate_interval]) and board_cpu_seconds_total{mode="milan_mode", board=~"$board"}) * on (board) '
                'group_left (instance) milan_exporter_restarts_total{board=~"$board"}')
        families = cd.page_families(page_of(LABELS).replace('mode="user"', 'mode="milan_mode"'))
        self.assertEqual(findings(with_expr(expr), families=families), "")

    def test_up_is_read_by_the_overviews_reporting_query_only(self):
        reporting = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "A")
        self.assertEqual(findings(OVERVIEW), "")
        # A's round-2 cases, in the Exporter dashboard: each passed
        for expr in (reporting, '{__name__="up",board=~"$board"}'):
            with self.subTest(expr=expr):
                self.assertIn("up is not a family the exporter publishes (up only in the Overview's reporting",
                              findings(with_expr(expr)))
        overview = copy.deepcopy(OVERVIEW)
        next(t for t in boards(overview)["targets"] if t["refId"] == "D")["expr"] = reporting
        self.assertIn("'Boards' D: up is not a family", findings(overview))
        for name in ("scrape_samples_scraped", "scrape_duration_seconds"):
            with self.subTest(name=name):
                self.assertIn(f"{name} is not a family", findings(with_expr(f'{name}{{board=~"$board"}}')))

    def test_up_keeps_the_boards_that_stopped_answering(self):
        # up of a board gone from the network ends with its target; over the time range it is still there, as 0
        overview = copy.deepcopy(OVERVIEW)
        next(t for t in boards(overview)["targets"] if t["refId"] == "A")["expr"] = \
            'max by (board) (up{job="milan-board", board=~"$board"})'
        self.assertIn("a board that stops answering loses its row", findings(overview))

    # A's delta case: with only a failed board chosen no build line came back, and the table lost its column
    def test_the_firmware_column_keeps_a_row_of_a_board_with_no_build_line(self):
        firmware = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "C")
        self.assertTrue(firmware.startswith('max by (board, version) (board_build_info{board=~"$board"}) or '))
        self.assertIn('max_over_time(up{job="milan-board", board=~"$board"}[$__range])) unless on (board) '
                      'board_build_info{board=~"$board"}, "version", "unknown", "", "")', firmware)

    def test_the_overview_shows_a_gone_board_as_down(self):
        self.assertEqual(cell(column(boards(OVERVIEW), "reporting"), 0), ("down or gone", "red"))

    def test_a_family_the_page_does_not_declare_is_never_exempt(self):
        self.assertIn("milan_media_mode_info is not a family",
                      findings(with_expr('milan_media_mode_info{board=~"$board"}', "It needs the next firmware.")))


class VariableAndAnnotationTest(unittest.TestCase):
    """Queries outside the panels: A's round-2 cases each passed."""
    BAD = 'nonexistent_metric{board=~"$board",nonsense="x"}'

    def test_the_board_picker_reads_a_family_of_the_page(self):
        families = {name: labels for name, labels in FAMILIES.items() if name != "milan_exporter_build_info"}
        self.assertIn("$board lists milan_exporter_build_info, which the page does not declare",
                      findings(TEMPLATE, families=families))
        families["milan_exporter_build_info"] = {"version"}
        self.assertIn("$board lists the board label, which milan_exporter_build_info lacks",
                      findings(TEMPLATE, families=families))

    def test_every_variable_query_is_checked(self):
        dashboard = copy.deepcopy(TEMPLATE)
        variables = dashboard["templating"]["list"]
        variables.append({"name": "other", "type": "query", "datasource": {"uid": "milan-prometheus"},
                          "query": {"query": f"query_result({self.BAD})"}})
        self.assertIn("variable $other: nonexistent_metric is not a family", findings(dashboard))
        variables[-1]["query"] = {"query": 'label_values(milan_exporter_source_up{board=~"$board"}, nonsense)'}
        self.assertIn("lists nonsense", findings(dashboard))
        variables[-1]["query"] = {"query": 'label_values(milan_exporter_source_up{board=~"$board"}, source)'}
        self.assertEqual(findings(dashboard), "")
        variables[-1]["query"] = {"query": "metrics(milan_.*)"}
        self.assertIn("is not label_values(query, label) or query_result(query)", findings(dashboard))
        variables[-1] = {"name": "filters", "type": "adhoc", "datasource": {"uid": "milan-prometheus"}}
        self.assertIn("of type 'adhoc', which this check cannot read", findings(dashboard))

    def test_every_annotation_query_is_checked(self):
        dashboard = copy.deepcopy(TEMPLATE)
        annotations = dashboard.setdefault("annotations", {}).setdefault("list", [])
        annotations.append({"builtIn": 1, "name": "Annotations & Alerts", "enable": True,
                            "datasource": {"type": "grafana", "uid": "-- Grafana --"}})
        self.assertEqual(findings(dashboard), "")
        annotations.append({"name": "restarts", "enable": True, "datasource": {"uid": "milan-prometheus"},
                            "expr": f"changes({self.BAD}[5m])"})
        self.assertIn("annotation 'restarts': nonexistent_metric is not a family", findings(dashboard))
        annotations[-1]["enable"] = False                   # a reader can turn it on
        self.assertIn("annotation 'restarts': nonexistent_metric is not a family", findings(dashboard))
        annotations[-1]["expr"] = ('changes(milan_exporter_restarts_total{board=~"$board"}[5m]) > 0 '
                                   'and milan_exporter_restarts_total{board=~"$board"}')
        self.assertEqual(findings(dashboard), "")

    # Grafana sends target.expr: an expr beside it went unread by Grafana, and the check read only that one
    def test_an_annotation_is_read_as_grafana_sends_it(self):
        dashboard = copy.deepcopy(TEMPLATE)
        good = 'milan_exporter_scrape_bytes{board=~"$board"}'
        bad = 'nonexistent_metric{board=~"$board",nonsense="x"}'
        annotation = {"name": "two", "enable": True, "datasource": {"type": "prometheus", "uid": "milan-prometheus"},
                      "expr": good, "target": {"refId": "Anno", "expr": bad}}
        dashboard["annotations"] = {"list": [annotation]}
        found = findings(dashboard)
        self.assertIn("holds two queries, target.expr and expr; Grafana sends target.expr", found)
        self.assertIn("annotation 'two': nonexistent_metric is not a family", found)
        self.assertIn(bad, [expr for _, expr in cd.all_queries("d0.json", dashboard)])   # the live mode too
        annotation.pop("expr")
        self.assertIn("nonexistent_metric is not a family", findings(dashboard))
        annotation["target"]["expr"] = good
        self.assertEqual(findings(dashboard), "")

    def test_builtin_exempts_only_grafanas_own_annotation(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["annotations"] = {"list": [{"builtIn": 1, "name": "planted", "enable": True,
                                              "datasource": {"type": "prometheus", "uid": "milan-prometheus"},
                                              "expr": self.BAD}]}
        self.assertIn("annotation 'planted': nonexistent_metric is not a family", findings(dashboard))
        self.assertTrue(list(cd.all_queries("d0.json", dashboard)))


Y = 'milan_exporter_scrape_bytes{board=~"$board"}'


class FreshTest(unittest.TestCase):
    """A reading only from a sample of now: Prometheus's lookback holds a selector of now to the last two scrapes,
    and a family read over a window is shown only where its sample of now is there too."""
    X = 'milan_exporter_scrapes_total{board=~"$board"}'

    def guard_finding(self, expr):
        return "reads milan_exporter_scrapes_total over a window or a past time" in findings(with_expr(expr))

    # a failed scrape, or a reading withdrawn, left increase[1h] and rate green with the hour's samples
    def test_a_window_needs_its_sample_of_now(self):
        x = self.X
        self.assertTrue(self.guard_finding(f"increase({x}[1h])"))
        self.assertTrue(self.guard_finding(f"sum by (board) (rate({x}[$__rate_interval]))"))
        self.assertTrue(self.guard_finding(f"{x} offset 1h"))
        self.assertTrue(self.guard_finding(f"increase({x}[1h]) and milan_exporter_scrape_bytes{{board=~\"$board\"}}"))
        self.assertTrue(self.guard_finding(f"increase({x}[1h]) unless {x}"))
        self.assertTrue(self.guard_finding(f"increase({x}[1h]) or {x}"))
        self.assertFalse(self.guard_finding(f"increase({x}[1h]) and {x}"))
        self.assertFalse(self.guard_finding(f"sum by (board) (rate({x}[$__rate_interval]) and ({x}))"))
        self.assertFalse(self.guard_finding(f"(increase({x}[1h]) and {x}) * 8 / on (board) group_left () {Y}"))

    # A's delta case: a guard of another series, family or board, or of a choice of them, passed as fresh
    def test_only_the_same_selector_on_all_labels_guards(self):
        x = self.X
        for guard in ("and on () " + x, "and on (board) " + x, "and ignoring (instance) " + x,
                      "and on (board) group_left () " + x, f"and ({x} or {Y})", f"and ({Y} or {x})",
                      'and milan_exporter_scrapes_total{board=~".*"}',
                      'and milan_exporter_scrapes_total{board=~"$board", instance!=""}',
                      "and rate(" + x + "[$__rate_interval])", "and (" + x + " > 0)", "and sum(" + x + ")"):
            with self.subTest(guard=guard):
                self.assertTrue(self.guard_finding(f"increase({x}[1h]) {guard}"))
        newest = 'max by (board) (timestamp(milan_exporter_build_info{board=~"$board"}))'
        self.assertFalse(self.guard_finding(f"rate({x}[1h]) and (timestamp({x}) == on (board) group_left () {newest})"))
        for guard in (f"(timestamp({Y}) == on (board) group_left () {newest})", f"(timestamp({x}) == on (board) {newest})",
                      f"(timestamp({x}) != on (board) group_left () {newest})", f"timestamp({x})",
                      f"(timestamp({x}) == on (board) group_left () max by (board) (timestamp({Y})))",
                      f"(timestamp(rate({x}[1h])) == on (board) group_left () {newest})",
                      f"(timestamp({x} offset 1h) == on (board) group_left () {newest})"):
            with self.subTest(guard=guard):
                self.assertTrue(self.guard_finding(f"increase({x}[1h]) and {guard}"))
        # guarded after an aggregation or a match: its series are no longer the window's
        self.assertTrue(self.guard_finding(f"sum by (board) (increase({x}[1h])) and {x}"))
        self.assertTrue(self.guard_finding(f"sum by (board) (increase({x}[1h])) and on (board) {x}"))
        self.assertTrue(self.guard_finding(f"(increase({x}[1h]) * on (board) group_left () {Y}) and {x}"))
        self.assertTrue(self.guard_finding(f'label_replace(increase({x}[1h]), "k", "v", "", "") and {x}'))

    # A's delta case: a window on the right of and or unless picks the series shown, and was never checked
    def test_a_window_on_either_side_of_and_or_unless_needs_its_own_guard(self):
        x = self.X
        for operator in ("and", "unless"):
            with self.subTest(operator=operator):
                self.assertTrue(self.guard_finding(f"{Y} {operator} on (board) (increase({x}[1h]) == 0)"))
                self.assertTrue(self.guard_finding(f"{Y} {operator} increase({x}[1h])"))
                self.assertTrue(self.guard_finding(f"(increase({x}[1h]) == 0) {operator} on (board) {Y}"))
                self.assertTrue(self.guard_finding(f"({Y} {operator} increase({x}[1h])) and {x}"))
                self.assertFalse(self.guard_finding(f"{Y} {operator} on (board) (increase({x}[1h]) and {x})"))

    def overview_with(self, ref, old, new):
        overview = copy.deepcopy(OVERVIEW)
        target = next(t for t in boards(overview)["targets"] if t["refId"] == ref)
        self.assertEqual(target["expr"].count(old), 1)
        target["expr"] = target["expr"].replace(old, new)
        return overview

    # A's delta edits of the shipped Overview, each a green reading of a failed board beside a healthy one
    def test_the_overviews_planted_guards_are_refused(self):
        playout = 'milan_playout_underruns_total{board=~"$board"}'
        listener = 'milan_listener_underruns_total{board=~"$board"}'
        edits = (("H", f"and {playout}", f"and on () {playout}"),
                 ("H", f"and {playout}", f'and ({playout} or milan_exporter_scrape_bytes{{board=~"$board"}})'),
                 ("F", f"and on (board, index) {listener}", f"and on (board, index) (increase({listener}[1h]) == 0)"),
                 ("F", f"and on (board, index) {listener}", f"unless on (board, index) (increase({listener}[1h]) == 0)"))
        for ref, old, new in edits:
            with self.subTest(edit=new):
                found = findings(self.overview_with(ref, old, new))
                self.assertIn(f"Boards' {ref}: reads milan_", found)
                self.assertIn("over a window or a past time with no 'and' of that same selector", found)

    def test_every_shipped_window_is_guarded(self):     # a family the list lacks is still read for it
        self.assertNotIn("over a window", "\n".join(cd.check_folder(HERE, FAMILIES)[0]))

    def kit(self, interval="5s", parameters="lookback_delta=10s"):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        (folder / "provisioning/datasources").mkdir(parents=True)
        (folder / "prometheus.yml").write_text(f"global:\n  scrape_interval: {interval}\n")
        line = f"      customQueryParameters: {parameters}\n" if parameters is not None else ""
        (folder / "provisioning/datasources/milan.yaml").write_text(f"    jsonData:\n      timeInterval: 5s\n{line}")
        return folder

    # with Prometheus's default 5 min, a selector of now showed a sample up to 5 min old
    def test_the_datasource_looks_back_two_scrapes(self):
        self.assertEqual(cd.lookback(cd.KIT), ([], "10s"))
        self.assertEqual(cd.lookback(self.kit()), ([], "10s"))
        self.assertEqual(cd.lookback(self.kit("2s", "timeout=5s&lookback_delta=4s")), ([], "4s"))
        for kit in (self.kit(parameters=None), self.kit(parameters="lookback_delta=5m"), self.kit("10s")):
            found, _ = cd.lookback(kit)
            self.assertIn("2 scrape intervals", "\n".join(found))


class OverviewTest(unittest.TestCase):
    """What the Overview's cells show a manager, read from its own file."""

    def columns(self, table):
        """{name: properties} of every column the Boards table shows: its own, or the table's default mappings."""
        shown = next(t for t in table["transformations"] if t["id"] == "organize")["options"]["renameByName"]
        default = [{"id": "mappings", "value": table["fieldConfig"]["defaults"].get("mappings", [])}]
        own = {o["matcher"]["options"]: o["properties"] for o in table["fieldConfig"]["overrides"]
               if any(p["id"] == "mappings" for p in o["properties"])}
        return {name: own.get(name, default) for name in shown.values()}

    def test_a_missing_reading_is_unknown_not_normal(self):
        # A's round-2 case: a missing source and a failed scrape left solid green blank cells; round 3's, the audio
        # counts and the firmware blank
        columns = self.columns(boards(OVERVIEW))
        self.assertEqual(len(columns), 12)
        for name, properties in columns.items():
            with self.subTest(column=name):
                self.assertEqual(cell(properties, None), ("unknown", "transparent"))
                self.assertEqual(cell(properties, float("nan")), ("unknown", "transparent"))
        overview = copy.deepcopy(OVERVIEW)
        boards(overview)["fieldConfig"]["defaults"]["mappings"] = []
        self.assertIn("panel 'Boards': a cell with no reading is blank", findings(overview))
        overview = copy.deepcopy(OVERVIEW)
        mappings = next(p for p in column(boards(overview), "time error") if p["id"] == "mappings")
        mappings["value"] = mappings["value"][1:]
        self.assertIn("column 'time error' shows a missing reading as its base step", findings(overview))

    # A's round-3 case: an isolated board compares its own identity with itself, and showed a green provides time
    def test_in_time_names_the_boards_gptp_state(self):
        query = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "D")
        in_time = column(boards(OVERVIEW), "in time")
        follower = dict(link_up=1, as_capable=1, gm_present=1, gm_is_self=0, port_state=4, locked=1)
        grandmaster = dict(follower, gm_is_self=1, port_state=3, locked=0)
        for name, gauges, shown in (
                ("a locked follower", follower, ("yes", "green")),
                ("the grandmaster serving a neighbour", grandmaster, ("provides time", "green")),
                ("an isolated board", dict(link_up=0, as_capable=0, gm_present=0, gm_is_self=1, port_state=1,
                                           locked=0), ("no: link down", "red")),
                ("a link to no gPTP device", dict(grandmaster, as_capable=0), ("no: no gPTP neighbour", "red")),
                ("no grandmaster", dict(follower, gm_present=0, locked=0), ("no: no grandmaster", "red")),
                ("a follower not locked", dict(follower, locked=0), ("no: not in sync", "red")),
                ("its own grandmaster, not yet master", dict(grandmaster, port_state=1), ("no: not in sync", "red")),
                ("locked, but no longer a follower", dict(follower, port_state=1), ("no: not in sync", "red"))):
            with self.subTest(name):
                self.assertEqual(cell(in_time, one_boards_value(query, gauges)), shown)
        self.assertEqual(cell(in_time, None), ("unknown", "transparent"))

    # A's round-3 case: the isolated board's offset from itself showed a green 0 s
    def test_the_time_error_is_a_followers_only(self):
        query = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "E")
        conditions = re.findall(r'and on \(board\) \(milan_gptp_(\w+)\{board=~"\$board"\} == (\d)\)', query)
        self.assertEqual(sorted(conditions), [("gm_is_self", "0"), ("gm_present", "1"), ("link_up", "1")])
        self.assertTrue(query.startswith('max by (board) (milan_gptp_offset_seconds{board=~"$board"} and on (board) '))

    def test_the_audio_counts_read_audio_inputs_only(self):
        # A's round-2 case: the clock stream counted, and an unbound input counted as locked
        targets = {t["refId"]: re.sub(r"\s+", " ", t["expr"]) for t in boards(OVERVIEW)["targets"]}
        audio = 'and on (board, index) milan_listener_underruns_total{board=~"$board"}'
        self.assertTrue(targets["F"].endswith(audio + ")"), targets["F"])
        self.assertIn('milan_media_locked{descriptor="STREAM_INPUT", board=~"$board"} * on (board, index) '
                      f'milan_stream_input_bound{{board=~"$board"}} {audio}', targets["G"])


class AnyRateTest(unittest.TestCase):
    def test_any_rate_above_zero_is_orange(self):
        # A's round-2 case: one loss in five minutes, 0.0033 a second, stayed green under a 0.01 step
        one_a_day = 1 / 86400
        said = 0
        for path in sorted(HERE.glob("*.json")):
            for panel in cd.all_panels(json.loads(path.read_text())):
                if "Any rate above 0 is orange" not in panel.get("description", ""):
                    continue
                said += 1
                steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
                with self.subTest(panel=panel["title"]):
                    self.assertEqual(cell([{"id": "thresholds", "value": {"steps": steps}}], one_a_day)[1],
                                     "orange")
                    self.assertEqual(cell([{"id": "thresholds", "value": {"steps": steps}}], 0)[1], "green")
        self.assertEqual(said, 10)


class PanelResultTest(unittest.TestCase):
    """What a computed panel draws from readings whose result is known."""

    def drawn(self, dashboard, panel_id, readings):
        """{legend: value} of a panel's queries that reduce a board to one value."""
        panels = json.loads((HERE / dashboard).read_text())["panels"]
        panel = next(p for p in panels if p.get("id") == panel_id)
        return {t["legendFormat"].removeprefix("{{board}} "): one_boards_result(t["expr"], readings)
                for t in panel["targets"] if " by (board) " in t["expr"]}

    LATENCY = {("milan_talker_fifo_frames", (("index", "0"), ("stat", "avg"))): 150,
               ("milan_talker_fifo_frames", (("index", "0"), ("stat", "target"))): 144,
               ("milan_talker_fifo_frames", (("index", "0"), ("stat", "max"))): 190,
               ("milan_stream_output_pto_seconds", (("index", "0"),)): 0.002,
               ("milan_stream_output_pto_seconds", (("index", "1"),)): 0.004,
               ("milan_playout_post_seconds", ()): 0.001,
               ("milan_playout_error_seconds", (("stat", "avg"),)): 0.0001,
               ("milan_playout_error_seconds", (("stat", "max"),)): 0.0009}

    def test_the_parts_of_the_latency(self):
        drawn = self.drawn("streams.json", 19, self.LATENCY)
        expected = {"FIFO": 0.003125, "fixed delay": 0.000125, "presentation offset, out 0": 0.002, "playout": 0.001,
                    "playout error": 0.0001, "nominal": 0.006125}
        self.assertEqual(set(drawn), set(expected))
        for part, value in expected.items():
            self.assertAlmostEqual(drawn[part], value, 9, part)

    def test_no_nominal_latency_without_all_its_parts(self):
        for family in ("milan_talker_fifo_frames", "milan_stream_output_pto_seconds", "milan_playout_post_seconds"):
            readings = {series: value for series, value in self.LATENCY.items() if series[0] != family}
            self.assertIsNone(self.drawn("streams.json", 19, readings)["nominal"], family)

    def test_no_latency_line_but_the_nominal_series(self):
        # the parts are settings of each board: a line drawn at a fixed time is right for one set of them only
        panels = json.loads((HERE / "streams.json").read_text())["panels"]
        self.assertFalse(cd.draws_a_limit(next(p for p in panels if p.get("id") == 19)))

    def test_the_reserved_share_of_the_link(self):
        slope = {("milan_class_a_idle_slope_bits_per_second", ()): 12345678}
        speed = {("board_net_speed_bits_per_second", (("dev", "eth0"),)): 100000000}
        self.assertEqual(set(self.drawn("network.json", 7, slope | speed).values()), {0.12345678})
        self.assertEqual(set(self.drawn("network.json", 7, slope).values()), {None})        # no link, no share

    def test_the_reserved_rate_of_each_output(self):
        """Its own family, one line an output: another one of the same labels is no finding of the checker."""
        panels = json.loads((HERE / "network.json").read_text())["panels"]
        shown = {t["legendFormat"]: t["expr"] for t in next(p for p in panels if p.get("id") == 6)["targets"]}
        self.assertEqual(shown, {
            "{{board}} all outputs": 'milan_class_a_idle_slope_bits_per_second{board=~"$board"}',
            "{{board}} output {{index}}": 'milan_stream_output_reserved_bits_per_second{board=~"$board"}'})

    def test_the_talkers_side_of_a_lost_packet(self):
        """The slots are one thread's, repeated for each output: once. Each output's refused sends are its own."""
        rates = {(f"milan_talker_{what}_total", (("index", str(k)),)): rate
                 for what, per_output in (("late", (5, 5, 5, 5)), ("skipped", (2, 2, 2, 2)),
                                          ("send_errors", (1, 0, 3, 0, 13)))
                 for k, rate in enumerate(per_output)}
        self.assertEqual(self.drawn("streams.json", 17, rates),
                         {"talker late": 5, "talker skipped": 2, "talker send errors": 17})


# what a caption of timing.json calls each stat, and the thresholds of what it says of a line or a colour
STATS = {"min": "the least", "avg": "the mean", "max": "the greatest"}
LIMITS = {"The line is 0": [("red", None), ("green", 0)],
          "The line is a slot, 125 us": [("green", None), ("red", 0.000125)],
          "Any rate above 0 is orange": [("green", None), ("orange", 1e-06)]}
# the fault table's columns: the family each shows, but for the labels
FAULT_COLUMNS = {"age": "milan_fault_age_seconds", "input": "milan_fault_input", "sequence": "milan_fault_sequence",
                 "slack": "milan_fault_slack_seconds", "slots skipped": "milan_fault_skipped_slots", "packets missing": "milan_fault_missing_sequence_numbers",
                 "presentation s": "milan_fault_presentation_seconds",
                 "presentation ns": "milan_fault_presentation_nanoseconds",
                 "time sure": "milan_fault_time_sure", "after a time step": "milan_fault_after_time_step"}
NEWEST = 'max by (board) (timestamp(milan_exporter_build_info{board=~"$board"}))'
ONE_SCRAPE = f' * on (board) group_left (scrape) count_values by (board) ("scrape", {NEWEST})'
# the colours of a panel of single values, where they are not "above 0 is orange", and the words of its values
COUNTED = [("green", None), ("orange", 1)]
COLOURS = {"Threads that report now": [("orange", None), ("green", 1)]}
WORDS = {"Threads that report now": [
    {"type": "value", "options": {"0": {"text": "no", "index": 0}, "1": {"text": "yes", "index": 1}}}]}
# the graphs: what each query reads, its fixed matchers with it, and the name it is drawn by. written() makes the whole
# query of it. The loops' two queries differ in the thread that they wait for
DRAWN = {
    "Talker slack": [('milan_talker_slack_seconds{window="5s", stat=~"min|avg"}', "{{stat}}")],
    "Listener slack": [('milan_listener_slack_seconds{window="5s", stat=~"min|avg"}', "in {{index}} {{stat}}"),
                       ("milan_listener_guard_seconds{}", "guard")],
    "Talker wake lateness": [('milan_talker_wake_late_seconds{window="5s", stat="max"}', "{{stat}}"),
                             ("milan_talker_lead_seconds{}", "lead")],
    "Listener delay after its tick": [('milan_listener_tick_to_drain_seconds{window="5s", stat=~"max|avg"}', "{{stat}}")],
    "Loop work": [('milan_loop_work_seconds{window="5s", stat=~"max|avg"}', "{{loop}} {{stat}}")],
    "Loop passes over a threshold, per second": [
        (f'milan_loop_passes_over_total{{loop="{loop}"}}', "{{loop}} over {{threshold_us}} us") for loop in ("talker", "listener")],
    "Talker FIFO, 5 s window": [('milan_talker_fifo_window_frames{window="5s"}', "{{stat}}")],
    "Media clock error": [('milan_media_clock_error_seconds{window="5s"}', "{{stat}}")],
    "Late packets per second, by the listener's own delay": [
        ("milan_listener_late_by_delay_total{}", "in {{index}} {{delay}}")],
    "Missing and out of order, per second": [
        ("milan_listener_missing_sequence_numbers_total{}", "in {{index}} missing"),
        ("milan_listener_sequence_back_total{}", "in {{index}} back")],
    "Faults per second, by kind": [("milan_talker_fault_slots_total{}", "talker {{kind}}"),
                                   ("milan_listener_faults_total{}", "listener {{kind}}")],
    "Packets the inputs take in a pass": [('milan_listener_drain_pdus{window="5s"}', "{{stat}}")],
    "Threads that report now": [("milan_timing_side_reports{}", "{{side}}")],
    "Fault records left out in the last hour": [('milan_fault_records_total{state="left_out"}', "{{side}}")],
    "Records lost and reports left out in the last hour": [
        ("milan_timing_records_lost_total{}", "records lost"), ("milan_timing_reports_left_out_total{}", "reports left out")]}
# what a caption says of a name in the legend
SAID = {"Late packets per second, by the listener's own delay": (
            "covers: the listener looked at least as late", "short: its delay alone does not explain it",
            "unknown: no delay to compare, or one short by 1 us at most"),
        "Missing and out of order, per second": ("missing: sequence numbers skipped", "back: a repeated or older number"),
        "Loop work": ("estimates from steps of 1 us",
                      "At 256 us the pass took 255 us or more, how much more is not known"),
        "Threads that report now": ("yes: the side's thread gave a report within the last 2 s", "no: it stands still")}


def unit_of(expr):
    """The unit of what a query of timing.json shows, by its family's suffix."""
    family = re.search(r"\bmilan_\w+", expr)[0]
    if "rate(" in expr:
        return "suffix:/s"
    return "s" if family.endswith("_seconds") else "none"


def of_now(selector, reading):
    """READING, a selector or a count over it, only where the selector's sample of now is of the board's newest scrape. A
    series that only a board's earlier relay port had stays in reach for the datasource's lookback, beside the new port's."""
    return f"{reading} and (timestamp({selector}) == on (board) group_left () {NEWEST})"


def written(selector, kind):
    """The whole query of a panel of KIND that reads SELECTOR, one of DRAWN: nothing stands before it or after it."""
    family, matchers = re.fullmatch(r"(milan_\w+)\{(.*)\}", selector).groups()
    read = f'{family}{{{matchers}{", " if matchers else ""}board=~"$board"}}'
    if kind == "timeseries":
        if not family.endswith("_total"):
            return of_now(read, read)
        # a thread that stands still counts nothing, which is no 0 of now: a rate waits for its own side's reports
        side = re.search(r'milan_(talker|listener)_|loop="(talker|listener)"', selector)
        reports = f'milan_timing_side_reports{{side="{side[1] or side[2]}", board=~"$board"}}'
        return f"({of_now(read, f'rate({read}[$__rate_interval])')}) and on (board) ({of_now(reports, reports)}) == 1"
    if not family.endswith("_total"):
        return f"({of_now(read, read)})"
    hour = f"({of_now(read, f'increase({read}[1h])')})"
    # several sources show the same loss: the most of any one
    return f"max by (board) ({hour})" if family.startswith("milan_timing_") else hour


def written_in_the_table(family):
    """The whole query of a column of the fault table."""
    read = f'{family}{{board=~"$board"}}'
    row = "board, side, rank" + (", kind" if family == "milan_fault_kind" else "")
    return f"max by ({row}) ({of_now(read, read)}){ONE_SCRAPE}"


def graph_findings(panel):
    """Where a graph's queries, unit, stats, window, limit or words are not what they must be and its caption says."""
    defaults, caption = panel["fieldConfig"]["defaults"], panel["description"]
    found = []
    shown = [(target["expr"], target["legendFormat"]) for target in panel["targets"]]
    if shown != [(written(selector, panel["type"]), f"{{{{board}}}} {name}") for selector, name in DRAWN.get(panel["title"], ())]:
        found.append(f"draws {shown}")
    for target in panel["targets"]:
        expr = target["expr"]
        if unit_of(expr) != defaults["unit"]:
            found.append(f"unit {defaults['unit']} of {expr}")
        stats = re.search(r'stat=~?"([^"]*)"', expr)
        read = set(stats[1].split("|")) if stats else set(STATS) if "window=" in expr else None
        said = {stat for stat, words in STATS.items() if words in caption}
        if read is not None and read != said:
            found.append(f"stats {sorted(read)}, the caption says {sorted(said)}")
        if "rate(" in expr and "whose thread gives no reports" not in caption:
            found.append("the caption does not say when a rate is missing")
        windows = re.findall(r'window="(\d+)s"', expr)
        if any(f"over the last {w} s" not in caption for w in windows):
            found.append(f"window {windows}")
    if "min" in defaults and ("The line is 0" in caption or "clock_error" in panel["targets"][0]["expr"]):
        found.append("an axis from 0 hides what is below it")
    if not all(words in caption for words in SAID.get(panel["title"], ())):
        found.append("the caption says something else of a label")
    steps = [(s["color"], s["value"]) for s in defaults.get("thresholds", {}).get("steps", [])]
    if steps != (next((v for k, v in LIMITS.items() if k in caption), []) if panel["type"] == "timeseries" else
                 COLOURS.get(panel["title"], COUNTED)):
        found.append(f"thresholds {steps}")
    if defaults.get("mappings", []) != WORDS.get(panel["title"], []) or panel["fieldConfig"]["overrides"]:
        found.append("a value has another word or colour")
    return found


def table_findings(table):
    """Where a column of the fault table is not its family, or not of one scrape with the others."""
    options = next(t["options"] for t in table["transformations"] if t["id"] == "organize")
    names, found = options["renameByName"], []
    shown = {}
    for target in table["targets"]:
        expr = target["expr"]
        family = re.search(r"\bmilan_fault_\w+", expr)[0]
        if expr != written_in_the_table(family):
            found.append(f"{target['refId']} is not the query of {family}")
        if (target.get("instant"), target.get("range")) != (True, False):
            found.append(f"{target['refId']} is not of one instant")
        shown[names.get(f"Value #{target['refId']}")] = family
    shown.pop(None, None)
    if shown != FAULT_COLUMNS:
        found.append(f"columns {shown}")
    if not options["excludeByName"].get("scrape"):
        found.append("the scrape is shown")
    seconds = {o["matcher"]["options"] for o in table["fieldConfig"]["overrides"]
               if {"id": "unit", "value": "s"} in o["properties"]}
    if seconds != {"age", "slack"}:
        found.append(f"in seconds: {seconds}")
    return found


def timing_findings(dashboard):
    panels = dashboard["panels"]
    tables = [p for p in panels if p["type"] == "table"]
    found = [] if len(panels) == 16 and len(tables) == 1 else [f"{len(panels)} panels, {len(tables)} tables"]
    for panel in panels:
        found += table_findings(panel) if panel["type"] == "table" else graph_findings(panel)
    return found


class TimingTest(unittest.TestCase):
    """timing.json: what a panel shows is what its caption says."""

    TIMING = json.loads((HERE / "timing.json").read_text())

    def broken(self, title, change):
        dashboard = copy.deepcopy(self.TIMING)
        change(next(p for p in dashboard["panels"] if p["title"] == title), dashboard["panels"])
        return timing_findings(dashboard)

    def test_the_file_as_it_is(self):
        self.assertEqual(timing_findings(self.TIMING), [])

    def test_a_wrong_figure_under_a_right_caption(self):
        def expr(old, new, ref=0):
            def change(panel, _):
                self.assertIn(old, panel["targets"][ref]["expr"])
                panel["targets"][ref]["expr"] = panel["targets"][ref]["expr"].replace(old, new)
            return change

        def around(before, after="", ref=0):
            return lambda panel, _: panel["targets"][ref].update(expr=before + panel["targets"][ref]["expr"] + after)

        def caption(*pairs):
            def change(panel, _):
                for old, new in pairs:
                    self.assertIn(old, panel["description"])
                    panel["description"] = panel["description"].replace(old, new)
            return change

        def steps(new):
            return lambda panel, _: panel["fieldConfig"]["defaults"]["thresholds"].update(steps=new)

        def words(new):
            return lambda panel, _: panel["fieldConfig"]["defaults"].update(mappings=new)

        def column(ref, name):
            return lambda panel, _: panel["transformations"][1]["options"]["renameByName"].update({f"Value #{ref}": name})
        table, status = "The first and the last faults", "Threads that report now"
        for name, title, change in (
                ("ns for s", "Talker slack", lambda p, _: p["fieldConfig"]["defaults"].update(unit="ns")),
                ("the greatest for the least", "Listener slack", expr("min|avg", "max|avg")),
                ("a mean that is not measured", "Talker wake lateness", expr('stat="max"', 'stat=~"max|avg"')),
                ("the 1 s window", "Talker wake lateness", expr('window="5s"', 'window="1s"')),
                ("a line at 1.25 ms", "Loop work",
                 steps([{"color": "green", "value": None}, {"color": "red", "value": 0.00125}])),
                ("the colours upside down", "Talker slack",
                 steps([{"color": "green", "value": None}, {"color": "red", "value": 0}])),
                ("the caption's window", "Media clock error",
                 lambda p, _: p.update(description=p["description"].replace("5 s", "1 s"))),
                ("the age named sequence", table, column("C", "sequence")),
                ("the sequence named otherwise", table, column("D", "packet")),
                ("the last sequence for the sequence", table, expr("milan_fault_sequence", "milan_fault_last_sequence", 3)),
                ("a query of any scrape", table, expr(ONE_SCRAPE, "", 3)),
                ("the time sure of a time step", table, column("K", "after a time step")),
                ("any sample in reach", "Talker slack", lambda p, _: p["targets"][0].update(
                    expr=p["targets"][0]["expr"].split(" and (")[0])),
                ("any sample in reach, of a count", "Loop passes over a threshold, per second", lambda p, _: p["targets"][0].update(
                    expr=p["targets"][0]["expr"].split(" and (")[0])),
                ("any sample in reach, in the table", table, lambda p, _: p["targets"][4].update(
                    expr=re.sub(r" and \(timestamp\(.*?\{.*?\}\)\)\)(?=\) \*)", "", p["targets"][4]["expr"]))),
                ("another family's time", "Listener delay after its tick",
                 expr("(timestamp(milan_listener_tick_to_drain_seconds", "(timestamp(milan_listener_slack_seconds")),
                ("ten minutes for the hour", "Fault records left out in the last hour", expr("[1h]", "[10m]")),
                ("an axis from 0", "Talker slack", lambda p, _: p["fieldConfig"]["defaults"].update(min=0)),
                ("the guard named lead", "Listener slack",
                 lambda p, _: p["targets"][1].update(legendFormat="{{board}} lead")),
                ("missing and back changed over", "Missing and out of order, per second", lambda p, _: [
                    t.update(legendFormat="{{board}} in {{index}} " + name) for t, name in zip(p["targets"], ("back", "missing"))]),
                ("the talker's kinds named the listener's", "Faults per second, by kind",
                 lambda p, _: p["targets"][0].update(legendFormat="{{board}} listener {{kind}}")),
                ("a rate that waits for no thread", "Missing and out of order, per second", lambda p, _: p["targets"][1].update(
                    expr=p["targets"][1]["expr"].split(" and on (board) (milan_timing_side")[0])),
                ("a rate that waits for the other thread", "Loop passes over a threshold, per second",
                 expr('side="listener"', 'side="talker"', 1)),
                ("records lost and reports left out changed over", "Records lost and reports left out in the last hour",
                 lambda p, _: p["targets"][0].update(legendFormat="{{board}} reports left out")),
                ("another family", "Talker slack", expr("milan_talker_slack_seconds", "milan_loop_work_seconds")),
                ("another family that has no unit", "Talker FIFO, 5 s window",
                 expr("milan_talker_fifo_window_frames", "milan_listener_drain_pdus")),
                ("two titles changed over", "Talker FIFO, 5 s window",
                 lambda p, _: p.update(title="Packets the inputs take in a pass")),
                ("the records kept", "Fault records left out in the last hour", expr("left_out", "kept")),
                ("a threshold in ms", "Loop passes over a threshold, per second",
                 lambda p, _: p["targets"][0].update(legendFormat="{{board}} {{loop}} over {{threshold_us}} ms")),
                ("no stat in the name", "Talker slack", lambda p, _: p["targets"][0].update(legendFormat="{{board}}")),
                ("no delay in the name", "Late packets per second, by the listener's own delay",
                 lambda p, _: p["targets"][0].update(legendFormat="{{board}} in {{index}}")),
                ("the captions of missing and back changed over", "Missing and out of order, per second",
                 lambda p, _: p.update(description=p["description"].replace("missing:", "x:").replace(
                     "back:", "missing:").replace("x:", "back:"))),
                ("covers and short changed over", "Late packets per second, by the listener's own delay",
                 lambda p, _: p.update(description=p["description"].replace("covers:", "x:").replace(
                     "short:", "covers:").replace("x:", "short:"))),
                ("yes for a thread that stands", status, around("1 - ")),
                ("yes for a thread that stands, inside", status, expr("(milan_", "(1 - milan_")),
                ("yes and no changed over", status, words([{"type": "value", "options": {
                    "0": {"text": "yes", "index": 0}, "1": {"text": "no", "index": 1}}}])),
                ("no words", status, words([])),
                ("the colours of yes and no changed over", status,
                 steps([{"color": "green", "value": None}, {"color": "orange", "value": 1}])),
                ("the captions of yes and no changed over", status, caption(("yes:", "x:"), ("no:", "yes:"), ("x:", "no:"))),
                ("20 s for 2 s", status, caption(("the last 2 s", "the last 20 s"))),
                ("no side in the name", status, lambda p, _: p["targets"][0].update(legendFormat="{{board}}")),
                ("the slack in ms", "Talker slack", around("1000 * (", ")")),
                ("the slack in ms, at its end", "Talker slack", around("", " * 1000")),
                ("the slack's sign turned", "Talker slack", around("-")),
                ("a thousand times the packets", "Missing and out of order, per second", around("1000 * ")),
                ("a thousand times the packets, inside", "Missing and out of order, per second",
                 expr("[$__rate_interval])", "[$__rate_interval]) * 1000")),
                ("a fault's age in ms", table, expr("(milan_fault_age_seconds", "(1000 * milan_fault_age_seconds", 2)),
                ("no word of the overflow", "Loop work",
                 caption(("At 256 us the pass took 255 us or more, how much more is not known. ", ""))),
                ("the overflow in ms", "Loop work", caption(("At 256 us", "At 256 ms"))),
                ("short by 1 ms", "Late packets per second, by the listener's own delay",
                 caption(("short by 1 us", "short by 1 ms"))),
                ("a table's query over a range", table, lambda p, _: p["targets"][3].update(instant=False, range=True)),
                ("no table", table, lambda p, panels: panels.remove(p))):
            with self.subTest(name):
                self.assertNotEqual(self.broken(title, change), [])


class CurrentValueTest(unittest.TestCase):
    def test_a_current_value_comes_from_an_instant_query(self):
        # a range query reduced to its last value keeps a gone board's reading for the whole time range
        dashboard = copy.deepcopy(TEMPLATE)
        panel = next(p for p in dashboard["panels"] if p["type"] == "stat")
        self.assertEqual(findings(dashboard), "")
        for target in panel["targets"]:
            target.pop("instant")
            target.pop("range")
        self.assertIn("a current value from a range query", findings(dashboard))


class LimitTest(unittest.TestCase):
    def panel(self):
        dashboard = copy.deepcopy(TEMPLATE)
        return dashboard, next(p for p in dashboard["panels"] if p["title"] == "Page size")

    def test_a_panel_draws_its_limit(self):
        # with no alerting in this version, the line on the panel is the only warning a reader gets
        dashboard, panel = self.panel()
        self.assertEqual(findings(dashboard), "")
        panel["fieldConfig"]["defaults"]["thresholds"]["steps"] = [{"color": "green", "value": None}]
        self.assertIn("draws no threshold", findings(dashboard))

    def test_a_threshold_a_time_series_does_not_draw_is_none(self):
        dashboard, panel = self.panel()
        panel["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"]["mode"] = "off"
        self.assertIn("draws no threshold", findings(dashboard))

    def test_a_panel_with_no_limit_says_why(self):
        dashboard, panel = self.panel()
        panel["fieldConfig"]["defaults"].pop("thresholds")
        for description, found in (("A trend.", "draws no threshold"), ("No limit:", "draws no threshold"),
                                   ("Bytes. No limit: a trend, the cap is on Page size.", "")):
            with self.subTest(description=description):
                panel["description"] = description
                if found:
                    self.assertIn(found, findings(dashboard))
                else:
                    self.assertEqual(findings(dashboard), "")


class StackTest(unittest.TestCase):
    def test_a_stack_is_one_boards(self):
        # two boards at 40 % each once drew 80 % on a one-CPU stack
        dashboard = copy.deepcopy(TEMPLATE)
        panel = dashboard["panels"][0]
        panel.setdefault("fieldConfig", {}).setdefault("defaults", {}).setdefault("custom", {})["stacking"] = {
            "mode": "normal", "group": "A"}
        self.assertIn("stacks its series without a panel per board", findings(dashboard))
        panel["repeat"] = "board"
        self.assertEqual(findings(dashboard), "")


class BudgetTest(unittest.TestCase):
    def test_the_cpu_line_is_the_exporters_budget(self):
        # the red line of Exporter CPU is the budget the exporter enforces, TM_CPU_NS_PER_S of each second
        header = (HERE.parents[2] / "milan-linux/telemetry/tm_server.h").read_text()
        budget = int(re.search(r"#define TM_CPU_NS_PER_S (\d+)u", header).group(1)) / 1e9
        panel = next(p for p in TEMPLATE["panels"] if p["title"] == "Exporter CPU")
        steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
        self.assertEqual([s["value"] for s in steps if s["color"] == "red"], [budget])
        self.assertIn(f"{budget * 100:g} % of CPU 0", panel["description"])


class LabelTest(unittest.TestCase):
    """Each label a query names must be one its families carry on the page, or the scrape's."""

    def test_a_matcher_on_a_label_the_family_lacks(self):
        for expr in ('milan_exporter_scrape_bytes{board=~"$board",nonsense="x"}',
                     'milan_exporter_source_up{board=~"$board", reason="x"}'):
            with self.subTest(expr=expr):
                self.assertIn("has no label", findings(with_expr(expr)))

    def test_a_matcher_on_a_value_the_page_never_has(self):
        for selector, wanted in (('group="telemetri"', "'telemetri'"), ('group!="telemetri"', "'telemetri'"),
                                 ('group=~"system|telemetri"', "'telemetri'"), ('group=~"tele"', "'tele'"),
                                 ('group=~"(tele|sys)"', "'(tele|sys)'")):
            with self.subTest(selector=selector):
                found = findings(with_expr(f'board_cgroup_memory_bytes{{{selector}, board=~"$board"}}'))
                self.assertIn(f"board_cgroup_memory_bytes never has group {wanted} on the page", found)
        for selector in ('group="telemetry"', 'group!="system"', 'group=~"system|telemetry"',
                         'group=~"tele.*"', 'group=~"(tele|sys).*"', 'group=~"$group"'):
            with self.subTest(selector=selector):
                self.assertNotIn("never has", findings(with_expr(
                    f'board_cgroup_memory_bytes{{{selector}, board=~"$board"}}')))

    def test_a_grouping_on_a_label_no_family_has(self):
        for expr in ('sum by (no_such_label) (milan_exporter_source_up{board=~"$board"})',
                     'sum without (no_such_label) (milan_exporter_source_up{board=~"$board"})',
                     'milan_exporter_source_up{board=~"$board"} * on (board, port) group_left '
                     'milan_exporter_restarts_total{board=~"$board"}'):
            with self.subTest(expr=expr):
                self.assertIn("which none of its families has", findings(with_expr(expr)))

    def test_a_label_label_replace_makes_may_be_grouped_on(self):
        expr = ('sum by (kind) (label_replace(milan_exporter_source_up{board=~"$board"}, '
                '"kind", "$1", "source", "(.*)"))')
        self.assertEqual(findings(with_expr(expr)), "")
        expr = ('sum by (kind) (label_replace(milan_exporter_source_up{board=~"$board"}, '
                '"kind", "$1", "nonsense", "(.*)"))')
        self.assertIn("label_replace reads nonsense", findings(with_expr(expr)))

    def test_a_label_function_reads_a_label_its_input_has(self):
        # A's round-2 case: the label the function writes once vouched for the one it reads
        expr = ('label_replace(milan_exporter_scrape_bytes{board=~"$board"}, "nonsense", "fixed", "nonsense", '
                '"x")')
        self.assertIn("label_replace reads nonsense", findings(with_expr(expr)))
        expr = ('sum by (what) (label_replace(label_replace(milan_exporter_source_up{board=~"$board"}, "kind", '
                '"$1", "source", "(.*)"), "what", "$1", "kind", "(.*)"))')
        self.assertEqual(findings(with_expr(expr)), "")

    def test_labels_belong_to_their_own_operand(self):
        # source is milan_exporter_source_up's; once, any family of the query vouched for every label in it
        expr = ('sum by (board, source) (milan_exporter_scrape_bytes{board=~"$board"}) + on (board) group_left () '
                'max by (board) (milan_exporter_source_up{board=~"$board"})')
        self.assertIn("sum groups by source", findings(with_expr(expr)))
        expr = ('sum by (board) (milan_exporter_scrape_bytes{board=~"$board"}) + on (board) group_left (source) '
                'milan_exporter_source_up{board=~"$board"}')
        self.assertEqual(findings(with_expr(expr)), "")

    def test_a_legend_names_a_label_the_result_keeps(self):
        # B's round-2 case: the aggregation drops cpu, so Grafana shows it empty
        dashboard = with_expr('sum by (board) (board_cpu_seconds_total{board=~"$board"})')
        dashboard["panels"][0]["targets"][0]["legendFormat"] = "{{board}} {{cpu}}"
        self.assertIn("its legend names cpu", findings(dashboard))
        dashboard["panels"][0]["targets"][0]["expr"] = 'sum by (board, cpu) (board_cpu_seconds_total{board=~"$board"})'
        self.assertEqual(findings(dashboard), "")

    def test_a_legend_naming_a_label_the_series_lack(self):
        dashboard = with_expr('milan_exporter_source_up{board=~"$board"}')
        dashboard["panels"][0]["targets"][0]["legendFormat"] = "{{board}} {{reason}}"
        self.assertIn("its legend names reason", findings(dashboard))
        dashboard["panels"][0]["targets"][0]["legendFormat"] = "{{board}} {{source}}"
        self.assertEqual(findings(dashboard), "")

    def test_a_selector_with_no_family_name(self):
        self.assertIn("a selector with no family name", findings(with_expr('{board=~"$board"}')))

    def test_a_selector_this_reader_cannot_read(self):
        self.assertIn("not label op", findings(with_expr('milan_exporter_scrape_bytes{board=~"$board", 3}')))


class NeverZeroTest(unittest.TestCase):
    def test_zero_fill(self):
        for expr in ('milan_exporter_scrape_bytes{board=~"$board"} or vector(0)',
                     'absent(milan_exporter_scrape_bytes{board=~"$board"})',
                     'absent_over_time(milan_exporter_scrape_bytes{board=~"$board"}[5m])'):
            with self.subTest(expr=expr):
                self.assertIn("absent must stay absent", findings(with_expr(expr)))

    def test_no_value_zero(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][0]["fieldConfig"]["defaults"]["noValue"] = "0"
        self.assertIn("noValue 0", findings(dashboard))

    def test_a_window_under_four_scrapes(self):
        expr = 'rate(milan_exporter_scrapes_total{board=~"$board"}[10s])'
        self.assertIn("window [10s]", findings(with_expr(expr)))
        expr = 'increase(milan_exporter_scrapes_total{board=~"$board"}[1h]) and milan_exporter_scrapes_total{board=~"$board"}'
        self.assertEqual(findings(with_expr(expr)), "")


class PrivacyTest(unittest.TestCase):
    def test_addresses_macs_and_host_paths(self):
        for text, expected in (("192.0.2.7", "an IPv4 address"), ("02:00:00:00:00:01", "a MAC"),
                               ("2001:db8::1", "an IPv6 address"), ("fe80:0:0:0:200:ff:1:2", "an IPv6 address"),
                               ("/" + "home/someone/x", "a host path")):
            with self.subTest(text=text):
                dashboard = copy.deepcopy(TEMPLATE)
                dashboard["description"] = f"see {text}"
                self.assertIn(expected, findings(dashboard))

    def test_times_and_versions_are_not_addresses(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["description"] = "10:30, 1.25 GHz, 13.4.1, 0.000125 s, ratio 1:2"
        self.assertEqual(findings(dashboard), "")


class GridTest(unittest.TestCase):
    def test_overlap_and_width(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][1]["gridPos"] = {"x": 6, "y": 0, "w": 12, "h": 8}
        self.assertIn("overlap", findings(dashboard))
        dashboard["panels"][1]["gridPos"] = {"x": 20, "y": 100, "w": 12, "h": 8}
        self.assertIn("leaves the 24-column grid", findings(dashboard))
        del dashboard["panels"][1]["gridPos"]
        self.assertIn("no whole gridPos", findings(dashboard))

    def test_two_panels_with_one_id(self):
        dashboard = copy.deepcopy(TEMPLATE)
        dashboard["panels"][1]["id"] = dashboard["panels"][0]["id"]
        self.assertIn("two panels share an id", findings(dashboard))


class FamiliesTest(unittest.TestCase):
    """The families are those a page of the merged exporter declares: what it serves, not what its sources mention."""

    def page(self, text):
        handle = tempfile.NamedTemporaryFile("w", suffix=".prom", delete=False)
        self.addCleanup(Path(handle.name).unlink)
        with handle:
            handle.write(text)
        return handle.name

    def test_names_are_the_pages_type_lines(self):
        page = ("# HELP milan_one_total One.\n# TYPE milan_one_total counter\nmilan_one_total 1\n"
                "# HELP board_two_bytes only helped, never typed\nboard_two_bytes 2\n"
                "# TYPE board_three_bytes gauge\nboard_three_bytes{x=\"milan_four\"} 3\n")
        self.assertEqual(set(cd.page_families(page)), {"milan_one_total", "board_three_bytes"})
        self.assertEqual(cd.page_families(page)["board_three_bytes"],
                         {"x": {"milan_four"}, **dict.fromkeys(cd.TARGET_LABELS)})

    def test_a_family_the_page_lacks_fails(self):
        # every family exporter.json shows but one: its panel is named
        page = self.page(page_of(set(FAMILIES) - {"milan_exporter_scrapes_total"}))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "exporter.json").write_text(json.dumps(TEMPLATE))
            self.assertEqual(cd.main(["--page", page, folder]), 1)

    def test_the_whole_page_passes(self):
        page = self.page(page_of(FAMILIES))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "exporter.json").write_text(json.dumps(TEMPLATE))
            self.assertEqual(cd.main(["--page", page, folder]), 0)

    def test_a_label_the_page_never_shows_fails_through_the_command(self):
        # the reviewers' cases: each once passed with 0 findings
        page = self.page(page_of(FAMILIES))
        for expr in ('nonexistent_metric{board=~"$board",nonsense="x"}',
                     'milan_exporter_scrape_bytes{board=~"$board",nonsense="x"}',
                     '{__name__ = "milan_nonexistent",board=~"$board"}'):
            with self.subTest(expr=expr), tempfile.TemporaryDirectory() as folder:
                Path(folder, "exporter.json").write_text(json.dumps(with_expr(expr)))
                self.assertEqual(cd.main(["--page", page, folder]), 1)

    def test_a_page_with_no_family_is_a_usage_error(self):
        self.assertEqual(cd.main(["--page", self.page("not a page\n"), str(HERE)]), 2)


if __name__ == "__main__":
    unittest.main()
