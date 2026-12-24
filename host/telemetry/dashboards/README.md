# The telemetry dashboards

**Level: Developer**

Grafana loads every `.json` file of this folder at start and every 30 s, into the folder "Milan board". They are read-only in Grafana: change them here.

The dashboards come with their own change; this folder holds their rules until then.

## Rules every dashboard follows

| Rule | Why |
|---|---|
| datasource uid `milan-prometheus` | the one datasource of `../provisioning/datasources/milan.yaml` |
| a `$board` variable, from `label_values(milan_exporter_build_info, board)` | several boards on one computer; no board fixed in a file |
| no address, MAC, entity or stream ID in a title, query or link | the files are public; the board writes entity and stream IDs as short tokens unless started with `-I` |
| a family missing on the board shows "No data", never zero | a stale source is left out by the exporter on purpose |
| thresholds drawn on the panels | there is no alerting in this version |

A panel that needs a metric the firmware does not publish yet says "needs the next firmware" in its description.

## How to change one

The kit's Grafana only shows dashboards: its anonymous viewer cannot save one. Edit the JSON file here, or use a Grafana of your own where you can edit.

There, import the file, edit it, and export it as JSON with "Export for sharing externally" off. Replace its file here. Keep its `uid`: links between dashboards use it.

Then check the file holds no address or identity, and that every query names a family the exporter publishes (`milan-linux/telemetry/README.md`).

Impact: a renamed `uid` breaks links to it, and a renamed family breaks every panel that queries it.
