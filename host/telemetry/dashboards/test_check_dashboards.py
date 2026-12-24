#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_dashboards.py: each rule is broken once in a copy of exporter.json, and must be found.

usage: python3 -I test_check_dashboards.py    (host/telemetry/check.sh runs it)
Exit 0 = pass, 1 = fail.
"""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_dashboards as cd  # noqa: E402

TEMPLATE = json.loads((HERE / "exporter.json").read_text())
FAMILIES = {
    "milan_exporter_scrape_duration_seconds", "milan_exporter_scrape_bytes", "milan_exporter_cpu_seconds_total",
    "board_cgroup_memory_bytes", "milan_exporter_resident_bytes", "milan_exporter_restarts_total",
    "milan_exporter_source_up", "milan_exporter_source_age_seconds", "milan_exporter_read_retries_total",
    "milan_exporter_rejected_total", "milan_exporter_scrapes_total", "milan_exporter_accept_pauses_total",
    "milan_exporter_read_overflows_total", "milan_exporter_snapshot_age_seconds",
    "milan_talker_underruns_total", "milan_listener_underruns_total", "board_cpu_seconds_total",
}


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

    def test_several_names_inside_a_function_that_drops_the_name(self):
        expr = 'sum(increase({__name__=~"milan_(talker|listener)_underruns_total", board=~"$board"}[1h]))'
        self.assertIn("two families with one label set collide", findings(with_expr(expr)))
        expr = 'sum by (board) ({__name__=~"milan_(talker|listener)_underruns_total", board=~"$board"})'
        self.assertEqual(findings(with_expr(expr)), "")

    def test_a_name_match_beyond_names_and_groups(self):
        expr = 'sum({__name__=~"milan_.*_underruns_total", board=~"$board"})'
        self.assertIn("is more than names, groups and |", findings(with_expr(expr)))
        self.assertEqual(cd.expand("a_(b|c)_d|e"), {"a_b_d", "a_c_d", "e"})

    def test_label_lists_and_label_values_are_not_families(self):
        expr = ('sum by (board, milan_label) (rate(board_cpu_seconds_total{mode="milan_mode", board=~"$board"}'
                '[$__rate_interval])) * on (board) group_left (board_thing) milan_exporter_restarts_total'
                '{board=~"$board"}')
        self.assertEqual(findings(with_expr(expr)), "")

    def test_prometheus_series_need_the_board_but_exist(self):
        self.assertEqual(findings(with_expr('up{job="milan-board", board=~"$board"}')), "")
        self.assertEqual(findings(with_expr('scrape_samples_scraped{board=~"$board"}')), "")


class PlannedTest(unittest.TestCase):
    def test_a_planned_family_needs_the_note(self):
        expr = 'milan_media_mode_info{board=~"$board"}'
        self.assertIn("without saying it needs the next firmware", findings(with_expr(expr, "The mode.")))
        self.assertEqual(findings(with_expr(expr, "The mode. It needs the next firmware.")), "")

    def test_a_note_without_a_planned_family_is_stale(self):
        expr = 'milan_exporter_scrape_bytes{board=~"$board"}'
        self.assertIn("but every family it shows exists", findings(with_expr(expr, "It needs the next firmware.")))

    def test_a_planned_family_the_exporter_now_publishes_is_still_planned(self):
        # PLANNED must shrink when the exporter publishes one: the note would then be wrong
        expr = 'milan_media_mode_info{board=~"$board"}'
        families = FAMILIES | {"milan_media_mode_info"}
        self.assertEqual(findings(with_expr(expr, "It needs the next firmware."), families=families), "")
        self.assertIn("milan_media_mode_info", cd.PLANNED)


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
        self.assertEqual(cd.page_families(page), {"milan_one_total", "board_three_bytes"})

    def test_a_family_the_page_lacks_fails(self):
        # every family exporter.json shows but one: its panel is named
        served = sorted(FAMILIES - {"milan_exporter_scrapes_total"})
        page = self.page("".join(f"# TYPE {name} gauge\n{name} 0\n" for name in served))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "exporter.json").write_text(json.dumps(TEMPLATE))
            self.assertEqual(cd.main(["--page", page, folder]), 1)

    def test_the_whole_page_passes(self):
        page = self.page("".join(f"# TYPE {name} gauge\n{name} 0\n" for name in sorted(FAMILIES)))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "exporter.json").write_text(json.dumps(TEMPLATE))
            self.assertEqual(cd.main(["--page", page, folder]), 0)

    def test_a_planned_family_the_page_serves_fails(self):
        # the board publishes it now: PLANNED and the panels' note must go
        served = sorted(FAMILIES | {"milan_media_mode_info"})
        page = self.page("".join(f"# TYPE {name} gauge\n{name} 0\n" for name in served))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "exporter.json").write_text(json.dumps(TEMPLATE))
            self.assertEqual(cd.main(["--page", page, folder]), 1)
        self.assertIn("milan_media_mode_info", cd.planned_but_served(set(served))[0])

    def test_a_page_with_no_family_is_a_usage_error(self):
        self.assertEqual(cd.main(["--page", self.page("not a page\n"), str(HERE)]), 2)


if __name__ == "__main__":
    unittest.main()
