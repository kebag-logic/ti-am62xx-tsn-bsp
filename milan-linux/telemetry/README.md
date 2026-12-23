# milan-telemetryd, the board's telemetry exporter

**Level: Developer**

`milan-telemetryd` serves the board's state as one Prometheus page, `GET /metrics`, on usb0 only. The USB host's Prometheus scrapes it; Grafana shows it there, never on the board.

It runs only with DIAG on. A release image carries the binary but never starts it unless `/data/etc/avb/diag.env` turns DIAG on.

It is read-only. It never signals, waits for or reconfigures a Milan daemon, and it adds nothing to their threads.

## The data path

```text
 milan-mediad main thread --> /dev/shm/milan-media    --+
 milan-ctrld              --> /dev/shm/milan-datapath --+  copied, checked,
 flexptpd                 --> /dev/shm/flexptpd.eth0  --+  closed at each build
                                                         |
 /proc, /sys, /run, /etc  ------------------------------+--> tm_snap --> collectors --> page
                                                                                          |
 USB host: Prometheus <-- usb0 (IPv6 link-local, port 9101) <-- one answer at a time <---+
```

Each block is opened, copied under its sequence counter and closed again. No mapping is kept, so a restarted daemon is seen at the next build.

A writer never waits for the exporter. A copy that meets an update is retried after 1 ms, four tries at most, and counted in `milan_exporter_read_retries_total`.

## Sources and freshness

| Source | Up while | Left out when stale |
|---|---|---|
| `gptp` | flexptpd's update counter moved in the last 15 s | every `milan_gptp_*` family but the PHC model |
| `media` | its writer is milan-mediad and its report is under 2 s old | counters, talkers, listeners, playout, events, PHC model |
| `datapath` | its writer is milan-ctrld | binding, format, SRP, MAAP, clock source |
| `system` | `/proc/stat` reads | nothing: each file is optional |
| `net` | one interface statistic reads | nothing |

A stale source's families are absent, never zero. Prometheus then marks them stale at once, so a dashboard shows a gap instead of a flat line.

## The answers

| Request | Answer |
|---|---|
| `GET /metrics`, page under 1 s old | that page, with its age as the last line |
| `GET /metrics`, page older | a new build, then the page |
| `GET /metrics` inside the limiter's wait | 429, no body |
| a ninth connection | 503 at once, no body |
| no whole request in 2 s | closed |
| a request over 1 kB | 400, then closed |
| an answer not taken in its paced time plus 1 s | reset |
| another path, method or no token | 404, 405 or 401, no body |

Every page ends with `milan_exporter_snapshot_age_seconds`. A body shorter than its `Content-Length`, or one that does not end with that line, is not whole.

After a build that cost c seconds of CPU, the next build waits 50 x c. The exporter's own work stays under 2 % of CPU 0, whatever clients ask.

## Files

| File | What it holds |
|---|---|
| `milan_telemetryd.c` | options, the token file, the privilege check |
| `tm_server.c` | the poll loop, the table of 8, pacing and deadlines |
| `tm_listen.c` | usb0's addresses and the bound sockets |
| `tm_request.c`, `tm_limit.c` | the request parser and the limiter, both pure |
| `tm_snap.c` | the shared-memory snapshot and the freshness rules |
| `tm_sys.c`, `tm_boot.c`, `tm_daemons.c` | the board's system families |
| `tm_gptp.c`, `tm_streams.c`, `tm_media.c`, `tm_net.c` | the Milan and network families |
| `tm_self.c`, `tm_page.c` | the exporter's own families and the per-answer tail |
| `tm_body.c`, `tm_token.c`, `tm_read.c` | the page writer, identity tokens, file reads |

## Build and test on a host

```sh
make -C milan-linux/telemetry check
```

The check builds the daemon under the address and undefined-behaviour sanitizers. It writes fixture blocks and a fixture `/proc` tree, then runs the daemon on `lo`.

To see one page from the fixtures without the server:

```sh
sh milan-linux/telemetry/tests/make-fixture-root.sh /tmp/tm-root
milan-linux/telemetry/build/fixture-blocks /tm- fresh
milan-linux/telemetry/build/milan-telemetryd-test -P -r /tmp/tm-root -s /tm-
```

`-r`, `-s` and `-F` exist for host tests only. On the board the root is `/`, the names are the daemons' own and the factor is 50.

## How to add a family

Add it to the collector of its area, with `tm_family()` and one sample call per series. Keep its unit in the name: `_seconds`, `_bytes`, `_total` for a counter.

Then extend `tests/make-fixture-root.sh` or `tests/fixture_blocks.c` with a known value, and assert it in `tests/test_exporter.py`.

Impact to check before merging:

- The page cap is 256 kB and 2000 lines. Today's page is about 30 kB and 540 lines; a capped page is a 503, never a cut page.
- Each file read costs CPU 0 time at every build. The limiter absorbs it, but the scrape rate it allows falls.
- A new label must hold no identity. Use `tm_identity_text()`: a token by default, the full value only with `-I`.
- A dashboard query names the family. Renaming one breaks the USB host's dashboards.

Never read a Milan daemon's `maps`, `smaps`, `cmdline` or `environ`: they take its memory-map lock. Never add code to a media thread for a metric.

## Limits

| Limit | Value | Where |
|---|---|---|
| connections waiting | 8 | `TM_CONN_SLOTS` |
| request | 2 s, 1 kB | `TM_REQUEST_NS`, `TM_REQUEST_MAX` |
| pacing | 2 Mbit/s, 4 % of usb0's cap | `TM_PACE_BYTES_PER_S` |
| builds | one a second, then 50 x their CPU cost | `tm_limit.h` |
| page | 256 kB, 2000 lines | `tm_page.h` |
| log | one line a minute | `tm_log.c` |
