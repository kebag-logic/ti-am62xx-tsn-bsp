# The board's date, from the computer

**Level: Developer**

The board has no battery clock: after each start its date is 1970. `board-clockd` takes the date from the computer at the USB cable, so the log and saved traces carry a date that says something.

It needs no setting and no internet. The [telemetry launcher](../../host/telemetry/README.md#the-boards-date) sends it by itself. Without it, one request by hand does: [Linux and macOS](../../docs/linux-hosts.md#give-the-board-its-date), [Windows](../../docs/windows-hosts.md#give-the-board-its-date).

```text
 computer                          board, CPU 0, below every other task
 PUT /clock/1766829420  --usb0-->  reader: no right at all        reads the request, checks the token
                                     |  a number          ^
                                     v                    |  a verdict
                                   setter: may set the clock      decides, sets, writes the log line
```

*Two processes: the one that reads the network cannot set the clock, and the one that sets it never sees the network.*

## The request

`PUT /clock/<UTC in seconds>` to port 9102 on usb0's IPv6 link-local address: ten digits, no body.

| Answer | Means |
|---|---|
| 200 | the date is set, or was right already |
| 400 | not this request |
| 401 | the board has a token file, and the token is missing or wrong |
| 403 | the date is before the image was made, or 2100 and later: the computer's own clock is wrong |
| 429 | another request came just before: ask again with a new time |
| 500 | the kernel refused the date; the log says why |

It is a `PUT` so that a web page open on the computer cannot send it unasked. A browser asks the board for leave first, and gets a 400, or a 401 when there is a token file.

## The rules

| Rule | Why |
|---|---|
| Only the wall clock is set | gPTP's clock is the port's own, and belongs to flexptpd |
| Only from usb0: the socket is bound to it and to its link-local address | nobody on the audio network can change the date |
| A token is asked for when `/data/etc/avb/telemetry.token` exists, the same as the telemetry's | one secret, not two |
| A token file that cannot be used stops the start | a token meant to be asked for is never dropped |
| No step of a second or less | see [What a step touches](#what-a-step-touches) |
| At most one request a second. One that had to wait gets a 429 | the time in it is old by then, and would set the board wrong |
| With `NTP_SERVERS` set the service stays off | one source of the date at a time |

The last computer to ask wins: two whose clocks differ move the date to and fro.

Each change is one line in the log: `date set by the computer: 2026-12-27T10:07:38Z, was 1970-01-01T00:03:12Z`. A refused date is one line too.

The request carries whole seconds, so the board is right to about half a second. The time the request takes to arrive and be read comes on top.

## What a step touches

Read in the sources. The step with audio running is **not yet shown on a board**.

| Program | Its waits | A step |
|---|---|---|
| `milan-mediad`, `milan-ctrld` | on the monotonic clock; the port's clock is measured against the raw monotonic one | not seen. A port without a hardware clock would follow the step; no board here has one |
| `flexptpd` | timers on the monotonic clock; Sync and Pdelay stamped by the port | see below |
| `telemetry-supervise` | bash's `read -t` ends by the wall clock | one wait of 30 s can end early; its last look of 6 s then sees the next beat |
| `avb-trace.sh` | none | saved recordings are ordered by number, not by the files' dates |
| RAUC, at an update | none; it checks a certificate at the bundle's signing time (`use-bundle-signing-time` in `system.conf`) | none, while that setting stays |
| the kernel | timers on the wall clock are told of the step | the same as a step by the NTP client |
| BusyBox's `syslogd`, `crond` | relative | later lines carry the new date; `crond` has no jobs here |

`flexptpd` works out how long an Announce or a Follow_Up lay in the socket from two readings of the wall clock. An age outside 0 to 1 s is dropped, and "now" taken.

A step of more than a second is therefore harmless to it. A smaller one between the two readings could shift that one message by up to a second. That is why the service never makes one.

## On the board

`S98board-clock` starts the service at the end of the boot: in the cgroup `system`, on CPU 0, in the idle class, at nice 19, like the NTP client.

It runs as user `clock`.

| Setting in `/data/etc/avb/local.env` | Default | Effect |
|---|---|---|
| `AVB_CLOCK_FROM_USB` | `yes` | `no` keeps the service off |
| `NTP_SERVERS` | empty | when set, the NTP client has the date and this service stays off |

After a change: `/etc/init.d/S98board-clock restart`. If the service ends by itself, the log says so and nothing starts it again before the next boot.

## How to modify

| To change | Edit | Mind |
|---|---|---|
| when a date is taken | `clock_rule.c` | keep the limit of a second, see above |
| the request | `clock_request.c` | the token check is the telemetry exporter's `tm_request.c`, unchanged |
| the port | `board_clockd.c`, the launcher's `clock.go` and the two host pages | all of them together |
| what each process may do | `clock_drop.c` | the reader keeps no right |

**Impact.** Always on, unlike the telemetry. With no computer asking, it wakes every 5 s to look whether usb0 is still the same, and every second while there is none.

**What to retest.** `make -C milan-linux/board-clock check`: the rules, the start script on stand-ins, and the service between two network namespaces, on a clock of its own. It cannot change the date of the computer it runs on.
