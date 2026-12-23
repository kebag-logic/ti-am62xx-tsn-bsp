# Board telemetry on the USB host

**Level: Developer**

This kit shows a board's telemetry on the computer at the other end of its USB cable. Prometheus and Grafana run there, never on the board.

The kit finds each board by itself: nobody types an address.

The board's side is `milan-telemetryd`, which runs only with the diagnostics switch on. This kit only reads it.

## The data path

```text
 board: milan-telemetryd on usb0, [fe80::<from MAC>%adapter]:9101
            ^
            | GET /metrics every 5 s, over the USB cable only
            |
 computer:  relay 127.0.0.1:19101 (one per board) <-- Prometheus 127.0.0.1:9090 <-- Grafana 127.0.0.1:3000 <-- browser
            ^
            | every 5 s: adapters with USB IDs 1d6b:0104, probe, alias, targets.json
            |
           milan-telemetry (the launcher), which starts and stops the other two
```

The launcher computes each board's address from its adapter's MAC: the board's USB MAC ends in `:00`, the computer's in `:01`.

It accepts the adapter only if that address answers with `milan_exporter_build_info`.

Every listener is on 127.0.0.1. The USB adapter is a layer 2 view of the board's Milan Ethernet: a service listening there is reachable from it.

The launcher checks where both programs listen, and stops them if either listens anywhere else.

## Start on Linux

Install the Linux host kit first (`host/linux/install.sh`). Without it, NetworkManager removes the USB link's link-local address after a few minutes.

Build the launcher with Go 1.22 or later, then download the two programs and start:

```sh
go build -C host/telemetry/launcher -o ../milan-telemetry .
host/telemetry/milan-telemetry setup
host/telemetry/milan-telemetry
```

Then open `http://127.0.0.1:3000/`. Ctrl-C stops the launcher, Prometheus and Grafana together. Turn the board's diagnostics switch on first, or nothing answers.

`setup` downloads the archives `versions.txt` names, from the projects' own servers. Each must match its sha256, or nothing is installed.

We never ship either program. Grafana OSS is AGPL-3.0; its download by the user keeps it out of every image, bundle and release asset of ours.

## Files

| File | What it holds |
|---|---|
| `launcher/` | the launcher's source, Go's standard library only |
| `versions.txt` | the two programs' versions, URLs and sha256 per OS and CPU |
| `prometheus.yml` | one job, 5 s interval, 4 s timeout, targets from `targets.json` |
| `grafana.ini` | loopback only, an anonymous viewer, no login, no sign-up, nothing sent out |
| `provisioning/` | the one datasource and the dashboard folder, read-only |
| `dashboards/` | the dashboards, as Grafana JSON |

## The data folder

Everything the launcher writes goes to `~/.local/share/milan-telemetry` on Linux (`-data` changes it). Nothing goes to the kit or the repository.

| File | What it holds |
|---|---|
| `opt/` | Prometheus and Grafana, as `setup` unpacked them |
| `tsdb/`, `grafana/` | their data |
| `logs/` | `prometheus.log`, `grafana.log` and Grafana's own |
| `aliases.json` | each board's alias by adapter MAC; edit it to rename a board |
| `targets.json` | the boards Prometheus scrapes, rewritten by the launcher |
| `settings.json` | optional, below |

These files hold MACs and addresses. Keep them out of tickets and screenshots.

`settings.json` may set these keys:

| Key | Default | Effect |
|---|---|---|
| `retention_time` | `"30d"` | Prometheus keeps samples this long |
| `retention_size` | `"2GB"` | or until its data reaches this size, whichever comes first |
| `token` | none | the board's bearer token, when it has `/data/etc/avb/telemetry.token` |
| `boards` | none | addresses the search cannot find: a board whose owner set other MACs, or usb0's provisioned IPv4 address |

The launcher refuses to start when the data folder's disk is over 87 % full.

## Several boards

Each board is its own USB adapter, so each gets its own scope, relay port and alias: `pocketbeagle2-1`, `sk-am62b-1` and so on. The alias is both labels `board` and `instance` in Prometheus.

The launcher looks again every 5 s. A board plugged in later appears; an unplugged one goes stale and its relay closes.

## How to modify

To move to a newer Prometheus or Grafana, change its lines in `versions.txt`. Take the sha256 from the project's own list, check it against the downloaded archive, and run `setup` again.

Check `grafana.ini` against the new version's `conf/defaults.ini`. Grafana ignores a key it does not know, so a renamed key silently turns a setting back on.

Run the launcher's tests after any change:

```sh
cd host/telemetry/launcher && go vet ./... && go test ./...
```

Impact to check before merging:

- A listener off loopback exposes the computer to the Milan Ethernet. Keep every address `127.0.0.1`.
- A new download must have a pinned sha256 in `versions.txt`. The launcher installs nothing else.
- A dashboard names families by their names. Renaming a family on the board breaks it here.

## Limits

| Limit | Value |
|---|---|
| systems | Linux; Windows and macOS need their adapter search |
| scrape | every 5 s, 4 s timeout, one connection per board at a time |
| relay | loopback ports from 19101, 5 s per connection |
| memory | Go soft limits of 48 MiB for Prometheus and 96 MiB for Grafana |
| retention | 30 days or 2 GB by default |
| disk | no start above 87 % full |
