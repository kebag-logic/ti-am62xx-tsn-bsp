# The telemetry dashboards

**Level: Developer**

Grafana loads every `.json` file of this folder at start and every 30 s, into the folder "Milan board". They are read-only in Grafana: change them here.

## The data path

```text
 board                               USB host, loopback only
 milan-telemetryd --usb0--> relay --> Prometheus --> Grafana --> these dashboards
   families                  board label   5 s scrape   datasource      $board
   (milan-linux/telemetry)   (targets.json)              milan-prometheus
```

The launcher's file gives each board its alias as the `board` label. Every query selects `board=~"$board"`, so one set of files serves any number of boards.

## The dashboards

| File | uid | Shows |
|---|---|---|
| `overview.json` | `milan-overview` | one row per board: reporting, in time, time error, audio inputs, interruptions, missing readings, CPU 0 and 1, usb0, heat, firmware |
| `system.json` | `milan-system` | CPUs by mode, the loops, threads, memory, cgroups, heat, clock, throttling, interrupts, SD writes, free space, boot stages |
| `gptp.json` | `milan-gptp` | port state, offset, path delay, rate ratios, tuning, the grandmaster as a token, link and lock, messages lost |
| `streams.json` | `milan-streams` | each STREAM_INPUT and STREAM_OUTPUT: Milan counters, binding, declarations, formats, lock, timing, FIFOs |
| `network.json` | `milan-network` | eth0 and usb0 traffic, packets, drops and errors, carrier, usb0 against its cap, the class A idle slope |
| `exporter.json` | `milan-exporter` | the exporter itself: page build time, page size, CPU and memory against its caps, sources, rejections |

The USB audio and control-plane dashboards come with the daemons' publications they need.

## Rules every dashboard follows

| Rule | Why |
|---|---|
| datasource uid `milan-prometheus` | the one datasource of `../provisioning/datasources/milan.yaml` |
| a `$board` variable, from `label_values(milan_exporter_build_info, board)` | several boards on one computer; no board fixed in a file |
| `board=~"$board"` in every selector, no fixed `instance` | a board is its alias; its relay port may change |
| no address, MAC, entity or stream ID in a title, query or link | the files are public; the board writes entity and stream IDs as short tokens unless started with `-I` |
| a family missing on the board shows "No data", never zero | a stale source is left out by the exporter on purpose |
| rates over `$__rate_interval`, or a window of 20 s or more | a shorter window holds under four 5 s scrapes |
| each time series, stat or gauge draws its threshold, or its description says "No limit:" and why | there is no alerting in this version: the line is the only warning |
| `editable` false, `refresh` 5s, the tag `milan-board` | the files are the source; the tag fills the links bar |
| a coloured table cell with no reading shows `unknown`, in no colour | a missing reading must not look normal |

Every query reads only families the board's exporter publishes, with the labels it gives them. The one exception is Prometheus's `up`, in the Overview's reporting query only.

Only Prometheus knows a scrape failed, so the Overview's reporting column reads `up`. Prometheus's other scrape series are not used.

`up` ends with the target of a board gone from the network. So the query also reads `max_over_time(up[$__range])`, and the gone board keeps its row as "down or gone".

## The check

`check_dashboards.py` checks each rule on every file of this folder. Its families are those a page of the merged exporter declares, one `# TYPE` line each.

`exporter_page.py` makes that page. It builds the exporter's test daemon, serves the fixtures of the exporter's own tests on loopback, and saves `/metrics`.

It reads each query as Prometheus evaluates it, operand by operand. Each selector names one family on the page: by its name, or by one `__name__="..."`.

A label must be one its operand carries: in a selector, `by`, `without`, `on`, `ignoring`, `group_left` or a `label_replace` source. A legend names only labels the result keeps.

The sample lines give a family's labels; the scrape adds `board`, `instance` and `job`. A selector with no family name, or a pattern or negation on `__name__`, fails.

Variables and annotations are read as panel queries are. `$board` must list a family and label the page has.

`host/telemetry/check.sh` runs both, and `test_check_dashboards.py`; it needs a C compiler. `tools/local-ci.sh` runs `check.sh`.

With `--prometheus URL` it also runs every query on that Prometheus. A refused query fails; an empty answer is listed, since some panels are empty on a healthy board.

## How to change one

The kit's Grafana only shows dashboards: its anonymous viewer cannot save one. Edit the JSON file here, or use a Grafana of your own where you can edit.

There, import the file, edit it, and export it as JSON with "Export for sharing externally" off. Replace its file here. Keep its `uid`: links between dashboards use it.

Then set `editable` back to false and run `sh host/telemetry/check.sh`.

The Overview's "How to read this" link names the release branch. Change it with each new release branch, or it keeps pointing at the old release's page.

A panel for a family the board does not publish yet waits for the exporter change that adds it: the check fails on it until then.

Impact: a renamed `uid` breaks links to it. A renamed family on the board breaks every panel that queries it, and the check names each one.
