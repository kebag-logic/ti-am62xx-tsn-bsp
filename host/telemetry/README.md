# Board telemetry on the USB host

**Level: Developer**

This kit shows a board's telemetry on the computer at the other end of its USB cable. Prometheus and Grafana run there, never on the board.

The kit finds each board by itself: nobody types an address.

The board's side is `milan-telemetryd`. It runs with the diagnostics switch on, or with the [audio tracing](../../docs/audio-tracing.md) on.

This kit only reads it, and [sends the board the date](#the-boards-date).

## The data path

```text
 board: milan-telemetryd on usb0, [fe80::<from MAC>%adapter]:9101
            ^
            | a new GET /metrics per scrape, with the board's token,
            | on a socket bound to the board's own USB adapter
            |
 computer:  relay 127.0.0.1:19101 (one per board) <-- Prometheus 127.0.0.1:9090 <-(password)- Grafana 127.0.0.1:3000 <-- browser
            ^
            | every 5 s: adapters with USB IDs 1d6b:0104, probe, alias, targets.json
            |
           milan-telemetry (the launcher), which starts and stops the other two
```

The launcher computes each board's address from its adapter's MAC: the board's USB MAC ends in `:00`, the computer's in `:01`.

It accepts the adapter only if that address answers with `milan_exporter_build_info`.

Every listener is on 127.0.0.1. The USB adapter is a layer 2 view of the board's Milan Ethernet: a service listening there is reachable from it.

The launcher checks where both programs listen, at start and every 5 s. It stops everything when either listens anywhere else.

## What reaches the board

Each relay accepts one request: a `GET /metrics` with no body, no query and no upgrade, naming the host `127.0.0.1:<its port>`.

Anything else is refused at the relay, with a 4xx status.

The relay never forwards the client's request. It sends a new one, with only the board's token added, and copies back the status, type and page.

Every connection to a board is bound to that board's USB adapter: see [the table of systems](#windows-and-macos). No route, proxy or redirect can carry it, or the token, anywhere else.

A page over 4 MiB, or one cut short, gets 502: Prometheus counts a failed scrape, never half a page.

A second scrape while one is in flight gets 503 at once.

## Why the relay holds the token

Prometheus could send the token itself, from a `credentials_file`. Its targets file, though, gives each board no credential of its own.

So the relay adds each board's token: the one given for that board's adapter. A token never goes to another adapter's board.

The cost: a local program that reaches the relay port gets the board's page.

It could read the same samples from Grafana anyway: its viewer on 127.0.0.1 is anonymous.

What it cannot do: send the board anything but `GET /metrics`, or learn the token.

A web page in the user's browser can reach 127.0.0.1 by DNS rebinding: a name of its own that resolves there. Its requests then name that host.

Grafana and the relays refuse such a request. Prometheus has no such check, so it asks for a password: see [Prometheus's password](#prometheuss-password).

## Start on Linux

You need:

- Linux 5.7 or later, for a socket bound to an adapter without root.
- Go 1.22 or later, to build the launcher. Its checks take the pinned release in `go.pin`: see [The Go toolchain](#the-go-toolchain).
- The Linux host kit, see [Linux PC](../../docs/linux-hosts.md). Without it, NetworkManager removes the USB link's link-local address after a few minutes.
- A board firmware with the telemetry service, BSP 4.1.0 or later, and its [diagnostics switch](../../docs/developer/diag-switch.md) on, or the [audio tracing](../../docs/audio-tracing.md) for the [timing windows](../../milan-linux/telemetry/README.md#the-timing-windows).

The host kit's `sudo host/linux/install.sh` is the one step that needs root. It enrols the boards plugged in; restart each board after it.

Everything below runs as your own user, never with sudo.

Build the launcher, download the two programs, then start:

```sh
go build -C host/telemetry/launcher -o ../milan-telemetry .
host/telemetry/milan-telemetry setup
host/telemetry/milan-telemetry
```

Then open `http://127.0.0.1:3000/`. Ctrl-C stops the launcher, Prometheus and Grafana together. Turn the board's diagnostics switch or its audio tracing on first, or nothing answers.

`setup` downloads the archives `versions.txt` names, from the projects' own servers. Each must match its sha256.

It works in a new folder and moves the programs into place at the end.

It never replaces or deletes what is there. It names a folder that is not what `versions.txt` pins, for you to move away.

A computer with no internet takes them from a folder instead: `setup -from DIR`. Put there the archives `versions.txt` names, under their URLs' file names.

We never ship either program. Grafana OSS is AGPL-3.0; its download by the user keeps it out of every image, bundle and release asset of ours.

## Windows and macOS

Both are on trial: the kit builds for them and its parsers are tested, but nobody has run it there with a board.

The launcher refuses to start on them and says why. `-trial` starts it all the same: [the trial sheet](TRIAL.md) takes a user through it in 10 minutes.

```text
 per system: usbAdapters  dialAdapter  listeners  tieToParent  lockData  diskSpace
                  |            |           |           |          |            |
 common:     boards.go     relay.go      run.go     stack.go    main.go      run.go
```

| | Linux | Windows | macOS |
|---|---|---|---|
| State | supported | trial | trial |
| Adapters and their USB IDs | sysfs | the registry's `PnpInstanceID` | `ioreg` |
| A connection bound to its adapter | `SO_BINDTODEVICE` | `IP_UNICAST_IF`, `IPV6_UNICAST_IF` | `IP_BOUND_IF`, `IPV6_BOUND_IF` |
| Where a program listens | `/proc` | `GetExtendedTcpTable` | `lsof` |
| Window closed | both programs stop | both programs stop | both programs stop |
| Launcher killed | the kernel stops both programs | a job object stops them | both go on: end them by hand |
| Data folder, the user's own by | mode 0700 | the profile's rights | mode 0700 |
| Its place | `~/.local/share/milan-telemetry` | `%LOCALAPPDATA%\MilanTelemetry` | `~/Library/Application Support/MilanTelemetry` |

What a system prints or returns is parsed in files with no system in their name: `tcptable.go`, `pnp.go`, `lsof.go`, `ioreg.go`. Their tests run on Linux.

A trial also runs `setup`, in a folder of its own: `MilanTelemetryTrial`, beside the usual one. It refuses a folder that no trial made, since its user deletes it afterwards.

Each start writes a new `trial-report-DATE-TIME.txt` there, the one file that is sent.

The report takes numbers, USB IDs and the words of `trial.go`'s list, never a log line, a name or an error's text.

To make archives for computers without Go, run `pack.sh`. It adds the kit's files and our licences, never Prometheus or Grafana:

```sh
host/telemetry/pack.sh 4.1.0 /tmp/kits windows/amd64 darwin/arm64
```

Where a program listens is checked at its start and at each scan.

After three checks in a row that cannot tell, the launcher stops everything: a listener open to the network could go unseen.

To support a system, run the trial on a real computer first. Then add it to `supported` in `trial.go`, and change its state above.

## Files

| File | What it holds |
|---|---|
| `launcher/` | the launcher's source; its one dependency, x/crypto's bcrypt, in `launcher/vendor/` |
| `TRIAL.md` | the sheet for a first run on Windows or macOS |
| `pack.sh` | one archive per system and CPU, for computers without Go |
| `versions.txt` | the two programs' versions, URLs and sha256 per OS and CPU |
| `prometheus.yml` | one job, 5 s interval, 4 s timeout, no redirects, targets from `targets.json` |
| `grafana.ini` | loopback only, requests must name 127.0.0.1, an anonymous viewer, nothing sent out |
| `provisioning/` | the datasource and the dashboard folder; empty plugin and alerting files |
| `dashboards/` | the dashboards, as Grafana JSON |
| `check.sh` | gofmt, vet on Linux, macOS and Windows, then the tests, with the pinned Go |
| `go.pin` | the Go release the checks take, and the sha256 of its archives |
| `test-netns.sh` | optional: the whole kit against the exporter on fixtures, in two network namespaces |

## The Go toolchain

`check.sh` runs with one Go release, pinned in `go.pin`: go.mod's 1.22 at its last patch. Local CI, hosted CI and developers all take it.

```text
 check.sh --> tools/go-toolchain.sh --> cache entry, pinned version, with its gofmt? --> its GOROOT
                                    --> fetch, said on stderr --> CACHE/.kl-go-tmp/fetch.PID.* <-- go.dev archive
                                          --> sha256 = go.pin? --> unpack --> under the lock: rename --> its GOROOT
 check.sh --> env -i PATH GOROOT GOTOOLCHAIN=local GOENV=off GOFLAGS --> GOROOT/bin/gofmt, GOROOT/bin/go
 not cached with KL_GO_FETCH=0, offline, a stall, no archive for the platform, or sha256 mismatch --> fail
```

No Go on `PATH` is ever taken, even of the pinned version: only the official archive that the pin names.

`check.sh` runs its `go` and `gofmt` by path, in an environment of their own. No Go setting of the caller's applies, exported or saved by `go env -w`.

The cache is `KL_GO_CACHE`, else `kl-bsp-go` in `RUNNER_TOOL_CACHE`, else `kl-bsp/go` under `XDG_CACHE_HOME` or `~/.cache`.

Hosted runners set `RUNNER_TOOL_CACHE`, and so does a local runner that follows [its guide](../../docs/developer/ci.md#the-runners-tool-cache). A runner without one fetches once per job, into that job's home.

A fetch says so on stderr first. `KL_GO_FETCH=0` forbids it: with no pinned Go in the cache, the check then fails and names the pin.

A fetch has 20 s to connect and 5 minutes in all. Below 1 KB/s for 30 s, it is a stall and fails.

Each fetch works in a folder of its own in `.kl-go-tmp`, with no lock held. A stalled or killed fetch holds up no other job.

Only the final rename takes the lock. An entry another job placed meanwhile is kept, and the extra copy is removed.

A killed fetch's folder is removed by a later fetch once it is an hour old. Nothing else in the cache is ever removed.

To work offline, fill the cache once while online: `sh tools/go-toolchain.sh`. It prints the folder that the checks will use.

To move to another Go release, change `GO_VERSION` and both sha256 lines from the go.dev download page. Then run `python3 tools/test_go_toolchain.py`.

Impact: every cache fetches the new archive once. The sha256 is checked on each fetch: one that does not match go.dev fails every check that has to fetch.

To pass another setting to Go, add it to `pinned()` in `check.sh`. Impact: it applies to every go and gofmt call there, and nowhere else.

## How Grafana is provisioned

```text
 kit (read-only)                              Grafana
 provisioning/datasources/milan.yaml  ---->  datasource milan-prometheus -> http://127.0.0.1:9090, as milan
 provisioning/dashboards/milan.yaml   ---->  folder "Milan board" <---- dashboards/*.json, every 30 s
 provisioning/plugins/milan.yaml      ---->  no plugin app
 provisioning/alerting/milan.yaml     ---->  no alert rule
```

The launcher gives Grafana these folders through `GF_PATHS_PROVISIONING` and `MILAN_DASHBOARDS`. It drops every other `GF_*` variable of the user's environment.

The plugin and alerting files provision nothing. They exist so that Grafana logs no error at each start, which would hide a real one.

The folder "Milan board" holds the seven dashboards of [dashboards/README.md](dashboards/README.md), which also gives their rules and their check.

## Prometheus's password

```text
 launcher, at each start --> 32 random bytes --> prometheus.password (0600, data folder) --> you: curl -K -
                         --> its bcrypt hash --> prometheus-web.yml (0600) --> Prometheus --web.config.file
                         --> MILAN_PROMETHEUS_PASSWORD --> Grafana --> datasource milan-prometheus, user milan
```

Prometheus checks no `Host` header, so a web page using DNS rebinding could read its API. It asks for a password instead.

Each start of the launcher draws a new one: 32 random bytes, in base64url. Prometheus holds only its bcrypt hash.

Grafana gets the password in its environment, and its provisioned datasource sends it. Grafana never shows it.

Grafana stores it in `grafana/grafana.db` under its default secret key, which is public. So the data folder's mode 0700 protects it, as it protects `prometheus.password`.

To query Prometheus yourself, take the password from the data folder. It changes at each start:

```sh
printf 'user = "milan:%s"\n' "$(cat ~/.local/share/milan-telemetry/prometheus.password)" |
	curl -K - 'http://127.0.0.1:9090/api/v1/query?query=up'
```

curl reads its user from its input. `printf` is the shell's own command, so the password appears in no command line, which any user of the computer can read.

The hash comes from `golang.org/x/crypto/bcrypt`, vendored in `launcher/vendor/` with its BSD-3-Clause license. The build needs no network.

## The data folder

Everything the launcher writes goes to one folder, [per system](#windows-and-macos); `-data` changes it. Nothing goes to the kit or the repository.

The folder is mode 0700, its logs 0600. They hold MACs, addresses and tokens. Keep them out of tickets and screenshots.

| File | What it holds |
|---|---|
| `opt/` | Prometheus and Grafana, as `setup` unpacked them, each marked with its sha256 |
| `tsdb/`, `grafana/` | their data |
| `logs/` | `prometheus.log`, `grafana.log` and Grafana's own |
| `aliases.json` | each board's alias by adapter MAC; edit it to rename a board |
| `targets.json` | the boards Prometheus scrapes, rewritten by the launcher |
| `prometheus.password` | Prometheus's password, new at each start, mode 0600 |
| `prometheus-web.yml` | its bcrypt hash, Prometheus's `--web.config.file`, mode 0600 |
| `trial-report-*.txt` | in a trial's own folder, one for each start: its steps, in numbers and fixed words |
| `settings.json` | optional, below |
| `.lock` | held while a launcher or a `setup` runs |

One launcher uses a data folder at a time. A second one, or a `setup` during a run, stops before writing anything.

`settings.json` may set these keys:

| Key | Default | Effect |
|---|---|---|
| `retention_time` | `"30d"` | Prometheus keeps samples this long |
| `retention_size` | `"2GB"` | or until its data reaches this size, whichever comes first |
| `tokens` | none | `{"<adapter MAC>": "<token>"}`: the board's bearer token, when it has `/data/etc/avb/telemetry.token` |
| `boards` | none | `[{"adapter": "<adapter MAC>", "address": "<address>"}]`: a board the search cannot find |

The adapter MAC is the computer's side of the USB link: `ip -br link` shows it. A token goes only to the board behind that adapter.

A file with `tokens` must be mode 0600 (`chmod 600 settings.json`). The launcher refuses it when another user may read or change it.

A `boards` entry is for a board whose owner set other MACs, or for usb0's provisioned IPv4 address. Its adapter must be plugged in and carry the board's USB IDs.

The entry replaces the address computed for its adapter: a board answering at both stays one target, with one alias. One entry per adapter.

An IPv6 `boards` address is link-local, written without a zone: the adapter gives it. A host name, a loopback or a multicast address is refused.

The launcher refuses to start with less than 13 % of the data folder's disk free.

A trial's first start needs 3 GB more, since it installs the programs.

## What the launcher says

Why an adapter holds no board is logged once, and again only when the reason changes.

| Message | What to do |
|---|---|
| `no adapter with the board's USB IDs 1d6b:0104 yet` | plug the board in and wait for it to boot |
| `nothing answers on port 9101; is the board's diagnostics switch on?` | turn the switch (`/data/etc/avb/diag.env`) or the audio tracing on, or check the cable |
| `the board wants a token, or another one` | add that adapter's token to `tokens`, as the message shows |
| `the board has this computer's date` | told at each first contact: nothing to do |
| `the board wants a token for its date, or another one` | add that adapter's token to `tokens` |
| `the board refused this computer's date: is it right?` | the date is before the board's image was made: set the computer's clock |
| `something answers on port 9101, but not a board's exporter` | another gadget with the board's USB IDs: nothing to do |
| `the adapter changed during the probe; trying again` | a board's reboot remade its adapter: nothing to do |
| `its adapter came back as adapter ...` | a replug: the board keeps its alias and gets a new relay |
| `the board is back, its exporter not listening yet` | after a replug the exporter binds to the new adapter within seconds: nothing to do. Each new adapter gets this once. A refusal at the next scan on the same adapter, or after any answer, gives the diagnostics hint |
| `board ...: ... pages served, ... scrapes failed` | the count since the board was found, told when it goes or at the stop: nothing to do |
| `... no trial made it: ...` | the trial's folder holds something else: give a new one with `-data` |
| `where ... listens cannot be checked, 1 of 3` | the system did not tell it; after the third the kit stops |
| `... is on trial: ...` | this system has had no real run yet: see [Windows and macOS](#windows-and-macos) |
| `another milan-telemetry uses ...: stop it first` | one launcher per data folder |
| `... is not installed as versions.txt pins it: run setup first` | run `setup` again, after a change of `versions.txt` |
| `no ... in DIR: download it from ...` | `setup -from DIR` lacks that archive |
| `... listens beyond loopback` | everything stopped: check `grafana.ini` and the user's environment |
| `... holds tokens and is mode ...: chmod 600 it` | as it says |

## The board's date

The board has no battery clock and starts in 1970. The launcher sends it this computer's date, at the first contact and every 10 minutes after.

It asks each adapter with the board's USB IDs, at port 9102, whether or not the telemetry answers there. A board with its diagnostics switch off gets its date too.

The board decides what to do with it ([the rules](../../milan-linux/board-clock/README.md#the-rules)).

The launcher does not report a missing answer: the board still starts, takes its date from NTP, or runs an older release.

It asks again at the next look, 5 s later.

A board that `boards` names by an IPv4 address gets no date from here: its date service listens on the IPv6 link-local address alone.

## Several boards

Each board is its own USB adapter, so each gets its own scope, relay port and alias: `pocketbeagle2-1`, `sk-am62b-1` and so on. The alias is both labels `board` and `instance` in Prometheus.

The launcher looks again every 5 s. A board plugged in later appears; an unplugged one goes stale and its relay closes.

A board first seen without a model is `board-1`. It takes its model's alias when it is found again and its exporter names one.

Names of the form `board-` and a number are the launcher's own. Give yours any other form: it is never changed.

## How to modify

To move to a newer Prometheus or Grafana, change its lines in `versions.txt`. Take the sha256 from the project's own list, check it against the downloaded archive, and run `setup` again.

Check `grafana.ini` against the new version's `conf/defaults.ini`. Grafana ignores a key it does not know, so a renamed key silently turns a setting back on.

To move x/crypto to a newer version, run in `host/telemetry/launcher`, online:

```sh
VERSION=v0.34.0   # the version to take
go get "golang.org/x/crypto@$VERSION" && go mod tidy && go mod vendor
```

Review the diff of `vendor/`: it must hold only `bcrypt`, `blowfish`, `LICENSE` and `PATENTS`. Then run `check.sh`.

Impact: `check.sh` builds from `vendor/` with `-mod=vendor` and no network. A `vendor/modules.txt` that does not match `go.mod` fails it.

That check reads only the module list, not the code: an edited file in `vendor/` passes it.

So whoever reviews a change of `vendor/` regenerates it online, beside the committed one, from a clean checkout, and compares:

```sh
fresh=$(mktemp -d)
go mod download && go mod verify && go mod vendor -o "$fresh/vendor" && diff -ru vendor "$fresh/vendor"
```

`go mod download` checks each module it fetches against the hash `go.sum` records.

`go mod verify` then checks that the module cache still holds what was downloaded.

`diff -ru` must print nothing. It compares every file both ways, `vendor/modules.txt` included, so it shows an edited file, an added one and a removed one.

A regeneration in place with `git diff` would miss a removed file: it comes back untracked, and `git diff` does not show it.

Run the launcher's checks after any change:

```sh
host/telemetry/check.sh
```

After a change to discovery, the relay or the configuration, run the kit end to end too.

It needs user namespaces, `curl`, GNU `date`, `python3`, the exporter's host build and a data folder where `setup` ran:

```sh
make -C milan-linux/telemetry O=/tmp/tm /tmp/tm/milan-telemetryd-test /tmp/tm/fixture-blocks
host/telemetry/test-netns.sh /tmp/tm ~/.local/share/milan-telemetry
```

It writes only in a temporary folder. It checks, in order:

- its own checks: canned answers of Prometheus, a cut answer refused, and the freshness query `fresh_up` sends, on a fixed clock in the pinned `promtool`;
- the token hint, and a token file others may read refused;
- a late start, the relay's refusals, Prometheus's password, a scrape through Grafana;
- the exporter stopped: `up` 0 and its series gone;
- replugs, each with a scrape newer than a cutoff taken to the nanosecond;
- a settings address, and Grafana at the new start's password;
- an exporter of before 4.1.0: alias `board-1`, then its model's alias;
- the last start as a trial: what its report must tell, and what it must not;
- the stop. At the end of each start, no password in a `curl`'s or an `nsenter`'s arguments, nor in any log, Prometheus's and Grafana's included;
- at the end of each start that ran, no password in the environment of a process under the launcher, but its Grafana server's.

Impact to check before merging:

- A listener off loopback exposes the computer to the Milan Ethernet. Keep every address `127.0.0.1`.
- Prometheus without `--web.config.file` serves its API to any web page through DNS rebinding.
- A relay that forwards more than a bodyless `GET /metrics` lets a local program act on the board with its token.
- A connection not bound to the board's adapter can carry the token to another network.
- A new download must have a pinned sha256 in `versions.txt`. The launcher installs nothing else.
- A dashboard names families by their names. Renaming a family on the board breaks it here.

## Limits

| Limit | Value |
|---|---|
| systems | Linux 5.7 or later; Windows and macOS on trial |
| scrape | every 5 s, 4 s timeout, one at a time per board |
| relay | loopback ports 19101 to 19164, 5 s and 4 MiB per scrape |
| memory | Go soft limits of 48 MiB for Prometheus and 96 MiB for Grafana |
| retention | 30 days or 2 GB by default |
| disk | no start with less than 13 % free, plus 3 GB while the programs are not installed |
| first start | Grafana prepares its database for up to 3 minutes |
