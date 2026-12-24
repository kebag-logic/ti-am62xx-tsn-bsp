#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_dashboards.py: each rule is broken once in a copy of exporter.json, and must be found.

usage: python3 -I test_check_dashboards.py    (host/telemetry/check.sh runs it)
Exit 0 = pass, 1 = fail.
"""

import copy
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
    "board_cgroup_memory_bytes": ("group",),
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
    "milan_media_locked": ("descriptor", "index"), "milan_playout_underruns_total": (),
    "milan_stream_input_bound": ("index",),
}
FAMILIES = {name: set(labels) | cd.TARGET_LABELS for name, labels in LABELS.items()}


def page_of(names):
    """A page declaring these families, each with one sample carrying its labels."""
    lines = []
    for name in sorted(names):
        labels = ",".join(f'{label}="x"' for label in LABELS[name])
        lines.append(f"# TYPE {name} gauge\n{name}{{{labels}}} 0\n" if labels else f"# TYPE {name} gauge\n{name} 0\n")
    return "".join(lines)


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
                '[$__rate_interval])) * on (board) group_left (instance) milan_exporter_restarts_total'
                '{board=~"$board"}')
        self.assertEqual(findings(with_expr(expr)), "")

    def test_up_is_read_by_the_overviews_reporting_query_only(self):
        reporting = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "A")
        self.assertEqual(findings(OVERVIEW), "")
        # A's round-2 cases, in the Exporter dashboard: each passed
        for expr in (reporting, '{__name__="up",board=~"$board"}'):
            with self.subTest(expr=expr):
                self.assertIn("up is not a family the exporter publishes (up only in the Overview's reporting",
                              findings(with_expr(expr)))
        overview = copy.deepcopy(OVERVIEW)
        next(t for t in boards(overview)["targets"] if t["refId"] == "C")["expr"] = reporting
        self.assertIn("'Boards' C: up is not a family", findings(overview))
        for name in ("scrape_samples_scraped", "scrape_duration_seconds"):
            with self.subTest(name=name):
                self.assertIn(f"{name} is not a family", findings(with_expr(f'{name}{{board=~"$board"}}')))

    def test_up_keeps_the_boards_that_stopped_answering(self):
        # up of a board gone from the network ends with its target; over the time range it is still there, as 0
        overview = copy.deepcopy(OVERVIEW)
        next(t for t in boards(overview)["targets"] if t["refId"] == "A")["expr"] = \
            'max by (board) (up{job="milan-board", board=~"$board"})'
        self.assertIn("a board that stops answering loses its row", findings(overview))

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
        annotations[-1]["expr"] = 'changes(milan_exporter_restarts_total{board=~"$board"}[5m]) > 0'
        self.assertEqual(findings(dashboard), "")


class OverviewTest(unittest.TestCase):
    """What the Overview's cells show a manager, read from its own file."""

    def test_a_missing_reading_is_unknown_not_normal(self):
        # A's round-2 case: a missing source and a failed scrape left solid green blank cells
        table = boards(OVERVIEW)
        coloured = cd.coloured_columns(table)
        self.assertEqual(len(coloured), 9)
        for override in coloured:
            with self.subTest(column=override["matcher"]["options"]):
                self.assertEqual(cell(override["properties"], None), ("unknown", "transparent"))
                self.assertEqual(cell(override["properties"], float("nan")), ("unknown", "transparent"))
        overview = copy.deepcopy(OVERVIEW)
        column(boards(overview), "time error").remove(next(p for p in column(boards(overview), "time error")
                                                           if p["id"] == "mappings"))
        self.assertIn("column 'time error' colours a missing reading", findings(overview))

    def test_in_time_says_a_grandmaster_provides_time(self):
        # A and B's round-2 case: a grandmaster's own lock stays 0, and was shown as a red no
        query = next(t["expr"] for t in boards(OVERVIEW)["targets"] if t["refId"] == "D")
        self.assertEqual(re.sub(r"\s+", " ", query), 'max by (board) (milan_gptp_locked{board=~"$board"} + 2 * '
                                                      'milan_gptp_gm_is_self{board=~"$board"})')
        in_time = column(boards(OVERVIEW), "in time")
        for locked, gm_is_self, shown in ((0, 1, ("provides time", "green")), (1, 0, ("yes", "green")),
                                          (0, 0, ("no", "red")), (None, None, ("unknown", "transparent"))):
            with self.subTest(locked=locked, gm_is_self=gm_is_self):
                value = None if locked is None else locked + 2 * gm_is_self
                self.assertEqual(cell(in_time, value), shown)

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
        self.assertEqual(said, 3)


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
        expr = 'increase(milan_exporter_scrapes_total{board=~"$board"}[1h])'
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
        self.assertEqual(cd.page_families(page)["board_three_bytes"], {"x"} | cd.TARGET_LABELS)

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
