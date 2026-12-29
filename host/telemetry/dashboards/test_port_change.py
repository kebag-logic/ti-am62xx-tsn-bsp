#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_port_change.py - timing.json's queries on a real Prometheus, while a board's relay port changes.

A board keeps its labels when its relay port changes (launcher/targets.go), so for the datasource's lookback a series
that only the old port had is in reach beside the new port's. No query may show it: a fault's row would join two faults,
and a graph would go on for a listener that has no tick any more.

The first port serves every family of the dashboard, each value 1. The second serves a few of them, each value 2, and
its fault is of another kind.

usage: test_port_change.py PROMETHEUS [TIMING_JSON]
"""

import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_dashboards as cd  # noqa: E402

SELECTOR = re.compile(r"(milan_\w+)\{([^{}]*)\}")
STAYS = ("milan_exporter_build_info", "milan_fault_kind", "milan_fault_age_seconds", "milan_fault_sequence",
         "milan_fault_time_sure", "milan_listener_missing_sequence_numbers_total")
KIND = {1: "skipped", 2: "late_send"}
START_S, WATCH_S = 60, 15               # the longest wait for all queries' first answer; past the lookback


def queries(timing):
    """{panel and query: (its family, its expression)}"""
    found = {}
    for panel in json.loads(timing.read_text())["panels"]:
        for target in panel["targets"]:
            expr = target["expr"].replace("$board", "alpha").replace("$__rate_interval", "20s")
            found[f"{panel['title']} {target['refId']}"] = SELECTOR.search(expr)[1], expr
    return found


def page(number, families):
    """The text of a port's page: one series for each value that a query names."""
    lines = set()
    for family, matchers in families:
        if number == 2 and family not in STAYS:
            continue
        labels = [{}]
        for label, op, value in re.findall(r'(\w+)(=~|!=|=)"([^"]*)"', matchers):
            if label != "board":
                values = ["left_out"] if op == "!=" else value.split("|")
                labels = [{**have, label: one} for have in labels for one in values]
        if family.startswith("milan_fault_") and not family.endswith("_total"):
            labels = [{"side": "talker", "rank": "last_1"}]
        if family == "milan_fault_kind":
            labels[0]["kind"] = KIND[number]
        for have in labels:
            text = ",".join(f'{label}="{value}"' for label, value in have.items())
            lines.add(f"{family}{{{text}}} {number}")
    return "\n".join(sorted(lines)) + "\n"


def serve(text):
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Prometheus:
    """The kit's, with its own configuration, in a folder of its own."""

    def __init__(self, program, folder):
        self.folder = folder
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.address = f"127.0.0.1:{s.getsockname()[1]}"
        (folder / "prometheus.yml").write_text((cd.KIT / "prometheus.yml").read_text())
        self.lookback = cd.lookback(cd.KIT)[1]
        self.program = program

    def target(self, server):
        """The board's target file, replaced whole as the launcher does."""
        new = self.folder / "targets.new"
        new.write_text(json.dumps([{"targets": [f"127.0.0.1:{server.server_port}"],
                                    "labels": {"board": "alpha", "instance": "alpha"}}]))
        new.rename(self.folder / "targets.json")

    def __enter__(self):
        with open(self.folder / "log.txt", "w") as log:
            self.process = subprocess.Popen(
                [self.program, f"--config.file={self.folder}/prometheus.yml", f"--storage.tsdb.path={self.folder}/data",
                 f"--web.listen-address={self.address}"], cwd=self.folder, stdout=log, stderr=log)
        return self

    def __exit__(self, *_):
        self.process.terminate()
        self.process.wait()

    def ask(self, expr, at):
        parameters = urllib.parse.urlencode({"query": expr, "time": f"{at:.3f}", "lookback_delta": self.lookback})
        with urllib.request.urlopen(f"http://{self.address}/api/v1/query?{parameters}", timeout=5) as answer:
            return [(r["metric"], float(r["value"][1])) for r in json.load(answer)["data"]["result"]]


def all_answer(prometheus, asked):
    """Waits until each query shows the first port's page; the names of those that never did."""
    end, silent = time.monotonic() + START_S, list(asked)
    while silent and time.monotonic() < end:
        time.sleep(0.5)
        try:
            silent = [name for name, (_, expr) in asked.items() if not prometheus.ask(expr, time.time())]
        except OSError:
            continue                    # it still starts
    return silent


def from_the_old_port(family, expr, answer):
    """What of a query's answer the second port never served."""
    counted = "rate(" in expr or "increase(" in expr
    return [f"{labels} {value:g}" for labels, value in answer
            if family not in STAYS or labels.get("kind") == KIND[1] or
            (not counted and family != "milan_fault_kind" and value != 2)]


def watch(prometheus, asked):
    """Reads every query until the lookback has passed: (old figures shown, readings with an old sample in reach)"""
    shown, in_reach, first = {}, 0, None
    gone = next(expr for family, expr in asked.values() if family == "milan_fault_slack_seconds")
    raw = SELECTOR.search(gone)[0]
    end = time.monotonic() + START_S
    while time.monotonic() < end and (first is None or time.monotonic() < first + WATCH_S):
        at = time.time()
        if not any(value == 2 for _, value in prometheus.ask('milan_fault_sequence{board="alpha"}', at)):
            time.sleep(0.05)
            continue
        first = first or time.monotonic()
        in_reach += bool(prometheus.ask(raw, at))
        for name, (family, expr) in asked.items():
            for old in from_the_old_port(family, expr, prometheus.ask(expr, at)):
                shown.setdefault(name, old)
        time.sleep(0.1)
    return shown, in_reach


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    asked = queries(Path(sys.argv[2]) if len(sys.argv) == 3 else HERE / "timing.json")
    families = {found for _, expr in asked.values() for found in SELECTOR.findall(expr)}
    old, new = serve(page(1, families)), serve(page(2, families))
    with tempfile.TemporaryDirectory() as folder, Prometheus(sys.argv[1], Path(folder)) as prometheus:
        prometheus.target(old)
        silent = all_answer(prometheus, asked)
        if silent:
            print(f"[FAIL] no answer on the first port, so nothing is tested: {silent}")
            return 1
        prometheus.target(new)
        shown, in_reach = watch(prometheus, asked)
    print(f"[{'PASS' if in_reach else 'FAIL'}] {in_reach} readings with the old port's samples still in reach")
    print(f"[{'FAIL' if shown else 'PASS'}] {len(asked)} queries, {len(shown)} show a figure that the new port never served")
    for name, figure in shown.items():
        print(f"    {name}: {figure}")
    return 1 if shown or not in_reach else 0


if __name__ == "__main__":
    sys.exit(main())
