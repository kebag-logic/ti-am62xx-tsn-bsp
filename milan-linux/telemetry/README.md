# milan-telemetryd, the board's telemetry exporter

**Level: Developer**

`milan-telemetryd` serves the board's state as one Prometheus page, `GET /metrics`, on usb0 only. The USB host's Prometheus scrapes it; Grafana shows it there, never on the board.

It is meant to run only with DIAG on. The board integration (design W3, `S98telemetry`) starts it then, and never otherwise. This directory holds the daemon alone.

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

A writer never waits for the exporter. A copy that meets an update is tried again after 1 ms, four outer tries at most.

`milan_exporter_read_retries_total` counts those outer tries. The shared readers (`shmblk_read`, `gptp_shm_read`) also retry inside each one, uncounted.

## Sources and freshness

| Source | Up while | Left out when stale |
|---|---|---|
| `gptp` | flexptpd's update counter moved in the last 15 s | every `milan_gptp_*` family but the PHC model |
| `media` | its writer is milan-mediad and its report is under 2 s old | counters, talkers, listeners, playout, events, PHC model |
| `datapath` | its writer is milan-ctrld | binding, format, SRP, MAAP, clock source |
| `system` | `/proc/stat` reads | nothing: each file is optional |
| `net` | one interface statistic reads | nothing |

A stale source's families are absent, never zero. Prometheus then marks them stale at once, so a dashboard shows a gap instead of a flat line.

A media report with no time (DIAG off in milan-mediad), or one dated after the build, is stale too.

`milan_gptp_phc_steps_total` is half the block's step counter. flexptpd can take a refused step back, so it may fall by one: Prometheus reads that as a counter reset.

## The answers

| Request | Answer |
|---|---|
| `GET /metrics`, page under 1 s old | that page, with its age as the last line |
| `GET /metrics`, page older | a new build, then the page |
| `GET /metrics` inside the limiter's wait | 429, no body |
| `GET /metrics` when the page hits its cap | 503, no body: never a cut page |
| a ninth connection | 503 at once from a spare slot, no body |
| no whole request in 2 s | closed |
| a request over 1 kB | 400, then closed |
| an answer not taken in its paced time plus 1 s | reset |
| a client that leaves before its answer is all taken | closed, counted as `gone` |
| another path, method or no token | 404, 405 or 401, no body |

Every page ends with `milan_exporter_snapshot_age_seconds`. A body shorter than its `Content-Length`, or one that does not end with that line, is not whole.

A client that shuts its sending side while its request waits its turn counts as gone. Once its answer has started, it is served to the end.

HTTP/1.x scrapers keep their side open. A test client that half-closes, as `nc -N` does, gets its page only when no other answer is in flight.

Each refusal is held in its connection's slot until the kernel has all of it. Four spare slots hold the refusals of a full table.

## Pacing and CPU

```text
 answers  --> pacer 225000 B/s --+
                                  +--> at most 2 Mbit/s on usb0, all clients together
 refusals --> pacer  25000 B/s --+
```

Every byte that leaves goes through a pacer, the HTTP head included. A new connection earns no burst of its own: the burst, 40 ms of the rate, is shared.

After a build that cost c seconds of CPU, the next build waits 50 x c. Builds alone thus stay under 2 % of CPU 0.

The whole process has its own budget: 2 % of CPU 0, the design's ceiling, with 50 ms of CPU at once. Accepts, refusals, cached pages and builds all count.

Over it, the loop pauses until it has earned 1 ms of CPU back. The pause's end is set when it starts: a wake-up cannot push it further.

```text
 in a pause:   accept  read  build  send        stopped
               a silent client's 2 s            kept: closed on time
               a draining answer                kept: the kernel sends it
               unread request, answer, refusal  their deadlines move by the pause
               new connections                  wait in the kernel's backlog; their 2 s start when taken
```

`milan_exporter_cpu_pauses_total` and `milan_exporter_cpu_paused_seconds_total` show when the budget binds. Under a flood the backlog's wait adds to a client's time.

At most four connections are taken per turn, all listeners together, and the first listener changes each turn. Out of memory or files, `accept` rests 100 ms, counted in `milan_exporter_accept_pauses_total`.

## Files

| File | What it holds |
|---|---|
| `milan_telemetryd.c` | options, the token file, the privilege check |
| `tm_server.c` | the poll loop, the table of 8 and its 4 spare slots, deadlines |
| `tm_pace.c` | the pacers of the bytes and of the CPU, pure |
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

A second build, `milan-telemetryd-short`, sends less than it is asked to (`tests/short_send.c`). It proves every answer arrives whole over a slow link.

The same build can script what a drain's reads find, read by read. A race between two reads then goes the same way each run.

One such test lands a client's last ACK and FIN between the drain's two reads: a clean close must not count as `gone`.

It can also give each socket a small send buffer (`TM_SHORT_SNDBUF`). An answer then stays in the middle of its sending while its client reads nothing.

The tests wait on the daemon's own sockets, as the kernel holds them: one `sock_diag` lookup per connection, by its four numbers, whatever else the host holds.

A setup that queues requests for one turn has one deadline, from its first connection. A host stall past it fails the test with `HARNESS TIMEOUT`: the daemon is not judged, and nothing is tried again.

`tests/test_listen_netns.py` runs the board's listening path between two network namespaces. Where none can be made, the check says it skipped it.

To see one page from the fixtures without the server:

```sh
sh milan-linux/telemetry/tests/make-fixture-root.sh /tmp/tm-root
milan-linux/telemetry/build/fixture-blocks /tm- fresh
milan-linux/telemetry/build/milan-telemetryd-test -P -r /tmp/tm-root -s /tm-
```

`-i`, `-r`, `-s`, `-F`, `-G`, `-M`, `-D` and `-C` exist only in the host test build. The board's binary lacks them: it reads `/`, listens on usb0 and refuses root.

## How to add a family

Add it to the collector of its area, with `tm_family()` and one sample call per series. Keep its unit in the name: `_seconds`, `_bytes`, `_total` for a counter.

Then extend `tests/make-fixture-root.sh` or `tests/fixture_blocks.c` with a known value, and assert it in `tests/test_exporter.py`.

Impact to check before merging:

- The page cap is 256 kB and 2000 lines, the tail's share kept free. Today's page is about 30 kB and 540 lines.
- A page over its cap is a 503, never a cut page.
- Each file read costs CPU 0 time at every build. The limiter absorbs it, but the scrape rate it allows falls.
- A new label must hold no identity. Use `tm_identity_text()`: a token by default, the full value only with `-I`.
- A dashboard query names the family. Renaming one breaks the USB host's dashboards.

Never read a Milan daemon's `maps`, `smaps`, `cmdline` or `environ`: they take its memory-map lock. Never add code to a media thread for a metric.

## Limits

| Limit | Value | Where |
|---|---|---|
| connections waiting | 8, and 4 spare slots for refusals | `TM_CONN_SLOTS`, `TM_SPARE_SLOTS` |
| request | 2 s, 1 kB | `TM_REQUEST_NS`, `TM_REQUEST_MAX` |
| pacing | 2 Mbit/s in all, 4 % of usb0's cap | `TM_PACE_*` |
| builds | one a second, then 50 x their CPU cost: 2 % | `tm_limit.h` |
| process CPU | 2 % of CPU 0, 50 ms at once | `TM_CPU_*` |
| page | 256 kB, 2000 lines, body and tail | `tm_page.h` |
| log | one line a minute, the last dropped one kept | `tm_log.c` |
