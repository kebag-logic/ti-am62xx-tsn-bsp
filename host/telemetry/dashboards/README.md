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
| `system.json` | `milan-system` | CPUs by mode, the loops, threads, memory, cgroups and their limits met, heat, clock, throttling, interrupts, SD writes, free space, boot stages, how the streams run |
| `gptp.json` | `milan-gptp` | port state, offset, path delay, rate ratios, tuning, the grandmaster as a token, link and lock, messages lost |
| `streams.json` | `milan-streams` | each STREAM_INPUT and STREAM_OUTPUT: Milan counters, binding, declarations, formats, lock, timing, FIFOs, the board's parts of the latency, a late or lost packet seen from talker and listener |
| `timing.json` | `milan-timing` | with the media telemetry on: the time left at the talker and at each input, wakes, loop work, late packets by the listener's own delay, losses, the first and last faults |
| `network.json` | `milan-network` | eth0 and usb0 traffic, packets, drops and errors, carrier, usb0 against its cap, class A reserved in bits a second and as a share of the link, frames and drops by priority, frames lost in the switch |
| `exporter.json` | `milan-exporter` | the exporter itself: page build time, page size, CPU and memory against its caps, sources, rejections, memory limit met |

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
| a table cell with no reading shows `unknown`, in no colour: the table's default value mappings, and each column's own, start with it | a missing reading must not look normal, nor be a blank read as no news |
| a reading only from a sample of now: the datasource sends `lookback_delta=10s`, two scrape intervals | Prometheus's default 5 min showed a failed board's last reading for 5 min |
| a family read over a window (`rate`, `increase`, `max_over_time`) or at a past time (`offset`, `@`) is also `and` its very selector, as it is now, before any aggregation; nothing else counts, but for the Timing dashboard's form below | the window keeps the samples of before a failed scrape, or a withdrawn reading, for its whole length |

Every query reads only families the board's exporter publishes, with the labels it gives them. The one exception is Prometheus's `up`, in the Overview's reporting and firmware queries only.

Only Prometheus knows a scrape failed, so the Overview's reporting column reads `up`. Prometheus's other scrape series are not used.

The firmware column reads `up` only to keep its own column: a board with no build line now gets the version `unknown`. Grafana's table drops a column no row has.

`up` ends with the target of a board gone from the network. So the query also reads `max_over_time(up[$__range])`, and the gone board keeps its row as "down or gone".

## The check

`check_dashboards.py` checks each rule on every file of this folder. Its families are those a page of the merged exporter declares, one `# TYPE` line each.

`exporter_page.py` makes that page. It builds the exporter's test daemon, serves the fixtures of the exporter's own tests on loopback, and saves `/metrics`.

It saves one page for each fixture state in `MODES`, one after the other. A label value only another state shows needs that state there.

It reads each query as Prometheus evaluates it, operand by operand. Each selector names one family on the page: by its name, or by one `__name__="..."`.

A value a selector names must be on the page too, each alternative of a pattern by itself: a misspelled one leaves the panel empty for good.

A label must be one its operand carries: in a selector, `by`, `without`, `on`, `ignoring`, `group_left` or a `label_replace` source. A legend names only labels the result keeps.

The sample lines give a family's labels; the scrape adds `board`, `instance` and `job`. A selector with no family name, or a pattern or negation on `__name__`, fails.

Variables and annotations are read as panel queries are. `$board` must list a family and label the page has.

Each query is read where Grafana reads it. An annotation sends `target.expr`, else `expr`: two that differ fail, and both are read.

`builtIn` alone exempts nothing. Only Grafana's own annotation, on its own datasource with no query, runs none.

An operand that reads a selector over a window carries it until `and` that selector as it is now. Only a bare selector, same matchers, matched on all labels, counts.

The Timing dashboard's form counts too, and is stricter: `X and (timestamp(X) == on (board) group_left () ...)`, with the time of the board's newest `milan_exporter_build_info`.

When a board's relay port changes, a series that only the old port had stays in reach for the lookback of 10 s.

By its own time it is left out at once.

Else an `on`, `ignoring` or group modifier, an `or` in the guard, an aggregation or a label function first: each ends that chance. A window carried to the end fails.

The right side of `and` or `unless` picks the series shown, so a window there needs its own guard inside it.

The `up` of those two queries is the one exception: its window keeps a gone board's row.

`host/telemetry/check.sh` runs both, and `test_check_dashboards.py`; it needs a C compiler. `tools/local-ci.sh` runs `check.sh`.

The Timing dashboard has a test of its own there: each panel's unit, stats, window and limit against its caption, and each column of its fault table against its family.

Its table `DRAWN` holds what each graph reads and the name it is drawn by. The test makes the whole query of it, in the form above, and wants just that.

With `--prometheus URL` it also runs every query on that Prometheus, with the datasource's `lookback_delta`. A refused query fails; an empty answer is listed, since some panels are empty on a healthy board.

`test_port_change.py PROMETHEUS` runs the Timing dashboard's queries on a real Prometheus while the relay port changes. No figure of the old port may show.

Then the listener's thread stands still: none of its rates may show, and the panel of the threads must say so.

It takes a minute and needs the kit's Prometheus, so no CI runs it. Run it by hand after a change of a query there.

## How to change one

The kit's Grafana only shows dashboards: its anonymous viewer cannot save one. Edit the JSON file here, or use a Grafana of your own where you can edit.

There, import the file, edit it, and export it as JSON with "Export for sharing externally" off. Replace its file here. Keep its `uid`: links between dashboards use it.

Then set `editable` back to false and run `sh host/telemetry/check.sh`.

The Overview's "How to read this" link names the release branch. Change it with each new release branch, or it keeps pointing at the old release's page.

A new scrape interval in `../prometheus.yml` needs a new `lookback_delta` in the datasource, twice the interval. The check holds the two together.

A panel for a family the board does not publish yet waits for the exporter change that adds it: the check fails on it until then.

Impact: a renamed `uid` breaks links to it. A renamed family on the board breaks every panel that queries it, and the check names each one.

Impact: a longer `lookback_delta` shows a failed board's last readings for that long. A shorter one than two intervals blanks cells between scrapes.
