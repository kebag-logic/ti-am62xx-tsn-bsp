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
    "board_cpu_seconds_total": ("cpu", "mode"),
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

    def test_names_in_a_name_match_are_checked_too(self):
        expr = 'sum({__name__=~"milan_(talker|listener|tipo)_underruns_total", board=~"$board"})'
        text = findings(with_expr(expr))
        self.assertIn("milan_tipo_underruns_total is not a family", text)
        self.assertNotIn("milan_talker_underruns_total is not", text)
        self.assertIn("without board", findings(with_expr('{__name__=~"milan_talker_underruns_total"}')))

    def test_several_names_in_one_selector(self):
        # their label sets collide once a function drops the name; one selector per family reads the same
        for expr in ('sum(increase({__name__=~"milan_(talker|listener)_underruns_total", board=~"$board"}[1h]))',
                     'sum by (board) ({__name__=~"milan_(talker|listener)_underruns_total", board=~"$board"})'):
            with self.subTest(expr=expr):
                self.assertIn("reads several families in one selector", findings(with_expr(expr)))
        expr = 'sum by (board) ({__name__="milan_talker_underruns_total", board=~"$board"})'
        self.assertEqual(findings(with_expr(expr)), "")

    def test_a_name_match_beyond_names_and_groups(self):
        expr = 'sum({__name__=~"milan_.*_underruns_total", board=~"$board"})'
        self.assertIn("is more than names, groups and |", findings(with_expr(expr)))
        self.assertEqual(cd.expand("a_(b|c)_d|e"), {"a_b_d", "a_c_d", "e"})

    def test_label_lists_and_label_values_are_not_families(self):
        expr = ('sum by (board, mode) (rate(board_cpu_seconds_total{mode="milan_mode", board=~"$board"}'
                '[$__rate_interval])) * on (board) group_left (instance) milan_exporter_restarts_total'
                '{board=~"$board"}')
        self.assertEqual(findings(with_expr(expr)), "")

    def test_up_is_the_one_series_of_prometheus_a_query_may_read(self):
        up = 'up{job="milan-board", board=~"$board"}'
        self.assertEqual(findings(with_expr(f"{up} or 0 * max_over_time({up}[$__range])")), "")
        for name in ("scrape_samples_scraped", "scrape_duration_seconds"):
            with self.subTest(name=name):
                self.assertIn(f"{name} is not a family", findings(with_expr(f'{name}{{board=~"$board"}}')))

    def test_up_keeps_the_boards_that_stopped_answering(self):
        # up of a board gone from the network ends with its target; over the time range it is still there, as 0
        bare = 'max by (board) (up{job="milan-board", board=~"$board"})'
        kept = bare + ' or max by (board) (0 * max_over_time(up{job="milan-board", board=~"$board"}[$__range]))'
        self.assertIn("a board that stops answering loses its row", findings(with_expr(bare)))
        self.assertEqual(findings(with_expr(kept)), "")

    def test_the_overview_shows_a_gone_board_as_down(self):
        dashboard = json.loads((HERE / "overview.json").read_text())
        boards = next(panel for panel in dashboard["panels"] if panel.get("title") == "Boards")
        reporting = [target["expr"] for target in boards["targets"] if re.search(r"\bup\{", target["expr"])]
        self.assertEqual(len(reporting), 1)
        self.assertEqual(findings(with_expr(reporting[0])), "")
        column = next(override for override in boards["fieldConfig"]["overrides"]
                      if override["matcher"] == {"id": "byName", "options": "reporting"})
        mappings = next(prop["value"] for prop in column["properties"] if prop["id"] == "mappings")
        by_value = next(mapping for mapping in mappings if mapping["type"] == "value")
        self.assertEqual(by_value["options"]["0"], {"text": "down or gone", "color": "red"})

    def test_a_family_the_page_does_not_declare_is_never_exempt(self):
        self.assertIn("milan_media_mode_info is not a family",
                      findings(with_expr('milan_media_mode_info{board=~"$board"}', "It needs the next firmware.")))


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
        self.assertIn("reads by nonsense", findings(with_expr(expr)))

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
