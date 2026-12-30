# The board's live numbers

**Level: Medium**

Six numbers tell you if a board is healthy. Read them before and after every change, and compare the two readings.

Commands run on the board, logged in as root.

## How the clocks fit

```mermaid
flowchart LR
    GM[Grandmaster] --> Sync[gPTP network time]
    Internal[Internal clock] --> Choice[Selected media clock source]
    AAF[AAF input stream] --> Choice
    CRF[CRF input stream] --> Choice
    Choice --> Domain[Clock domain lock]
    Sync --> Schedule[Presentation times]
    Domain --> Schedule
```

*Two clocks: gPTP gives every device the same time; the media clock gives the sample rate. Both must hold for sound on time.*

gPTP is the network time ([glossary](../glossary.md#audio-over-the-network)). The media clock source is internal by default; a controller can pick a CRF or AAF input instead.

`milan-dp` prints the selected source as `clock_source_set`: 0 internal, 1 CRF, 2 + k for AAF input k.

## At a glance

| Number | One-line meaning | Where to read | Normal | Bad means | Call |
|---|---|---|---|---|---|
| Entity visible time | seconds from power-on until a controller app lists the board | controller app and a stopwatch | under 20 s; the release page gives the measured median of that release | over 20 s or never: boot or cabling problem | integrator, then network administrator |
| gPTP lock | `1` when the board's clock follows the network clock | `milan-dp -g`, field `locked` | with `port_state=SLAVE`: `1` about 14 s after the link comes up. With `MASTER` the board is the grandmaster and `locked` stays `0` | `0` for minutes as `SLAVE`: no usable grandmaster | network administrator |
| Time error | distance to the grandmaster's clock, in ns | `milan-dp -g`, field `time_error_ns` | between -100 and 100 | hundreds, steadily | developer |
| Audio health | stream counters that should stay still | `milan-dp`, fields below | counts do not grow | a count grows during playback | developer |
| CPU load | how busy the four processor cores are | `htop` | the release page gives the load measured for that release, with its test load | near 100 % for minutes | developer |
| usb0 traffic | bytes over the USB control link | `ip -s link show usb0` | far below 50 Mbit/s | near 50 Mbit/s: usb0 used for bulk data | integrator |

Sources: [latest release](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases/latest), [milan-dp source](../../milan-linux/src/milan_dp.c), [usb0 cap](../integrator/invariants.md).

## In Grafana: the Overview

The telemetry kit on the USB computer shows these numbers for every board at once ([the kit](../../host/telemetry/README.md)). Its first dashboard, "Overview", has one row per board.

A cell shows only a reading from the board's last two scrapes. With none, it says `unknown`, in no colour. A coloured cell is green when normal.

Read a row from the left: the first columns say whether the board works, the last ones whether it is near a limit.

| Column | One-line meaning | Normal | Bad means | Call |
|---|---|---|---|---|
| reporting | the computer still reads the board | `reporting` | `down or gone`: the board stopped answering, or was unplugged | integrator |
| in time | the board follows the network clock, or provides it | `yes`: a follower locked to the grandmaster; `provides time`: the grandmaster, serving a gPTP neighbour | `no` for minutes, and why: link down, no gPTP neighbour, no grandmaster, or not in sync | network administrator |
| time error | a follower's distance to the network clock; `unknown` on the grandmaster, which has no reference | between -100 and 100 ns | hundreds, steadily | developer |
| audio inputs connected, locked | audio inputs bound to a talker, and those of them whose clock holds; the clock stream is not counted | equal counts | locked below connected: a stream without its clock | integrator |
| audio interruptions 1 h | sound lost or late in the last hour | 0 | any count | developer |
| missing readings | parts of the board the computer cannot read now | 0 | a count: the panel below lists them | developer |
| CPU 0, CPU 1 busy | how busy the two system cores are | under 70 % | over 70 % for minutes | developer |
| USB link of its cap | traffic on the USB link against its limit | far below 100 % | near 100 %: bulk data on the control link | integrator |
| hottest zone | the warmest temperature sensor | under 95 °C | 95 °C or more | integrator |
| firmware | the release the board runs | the release installed | `unknown`: the board gives no build line, or stopped answering | integrator |

A board that was never seen in the chosen time range has no row. Widen the time range, or check the cable and the kit's log.

## gPTP: worked example

Run `milan-dp -g`.

The values below are made up but realistic.

```text
port_state=SLAVE
link_up=1
as_capable=1
gm_present=1
locked=1
gm_identity=0200aafffe000001
gm_changes=1
time_error_ns=-23
sync_timeouts=0
announce_timeouts=0
```

| Field | Meaning | This example |
|---|---|---|
| `port_state` | `SLAVE`: following a grandmaster | good |
| `link_up`, `as_capable` | the cable works; the neighbour speaks gPTP | good |
| `locked` | `1`: within 100 ns after filtering | good |
| `gm_identity` | which device is the grandmaster | note it; it should not change often |
| `gm_changes` | how many times the grandmaster changed | `1` since start: good |
| `time_error_ns` | the current distance, signed | 23 ns: good |
| `sync_timeouts`, `announce_timeouts` | missed time messages | `0`: good |

After every grandmaster change, `locked` drops to `0` first. It returns to `1` once the clock settles, when the board follows another grandmaster.

See [finding 5](../findings/05-lock-across-gm-change.md).

## Audio health: worked example

Run `milan-dp` and look at these lines.

```text
listener_locked=1
listener_seq_mismatch=0
listener_stream_interrupted=0
listener_underruns=0
talker_locked=1
talker_underruns=0
crf_locked=1
usb_in_missed=0
usb_out_missed=0
```

| Field | Meaning | Normal |
|---|---|---|
| `listener_locked`, `crf_locked` | the incoming stream follows its media clock | `1` on a stream that runs; an idle one is not a fault |
| `talker_locked` | USB side of the output: it sends, audio from the computer flows, and the board's rate servo has settled | `1` once the computer plays into a sending output, even silence; sending alone does not make it `1` |
| `listener_seq_mismatch` | packets missing or out of order | does not grow |
| `listener_stream_interrupted` | the incoming stream paused | does not grow |
| `listener_underruns`, `talker_underruns` | audio arrived too late to play | does not grow |
| `usb_in_missed` | USB audio requests to the computer that missed their time slot: late on the board, or skipped by the computer | does not grow while the computer records; some 40 more each time it closes a recording |
| `usb_out_missed` | USB audio requests from the computer that missed their time slot | does not grow |
| `talker_late`, `talker_late_worst_ns` | with diagnostics on: slots sent over 50 us late, and the worst delay since start, in ns | does not grow; worst under 50 000 |

Streams 1 to 3 use `listener1_`, `listener2_`, `listener3_` prefixes.

Check only the directions that stream. A playback-only setup has idle listeners, and an all-ones reading is not expected then.

After a grandmaster change the inputs stay locked and show `hold` in `listener_hold` and `crf_hold`, for about 7 s. `lost` means longer than 15 s: call the network administrator.

These are stream and USB locks. The clock domain's own lock is `clock_locked` in `milan-dp`: a state, `1` or `0`, with no count.

A lost AAF clock source keeps the domain locked for 5.5 s after the loss is seen: a 5 s holdover plus 0.5 s to follow it again.

A lost CRF source has no such wait: the host test reads it unlocked after 0.7 s.

Read the numbers twice, a minute apart.

A count that grows during playback is the signal.

## usb0 traffic: worked example

Run `ip -s link show usb0` twice, 10 s apart.

| Reading | RX bytes | TX bytes |
|---|---|---|
| first | 1 200 000 | 900 000 |
| 10 s later | 1 450 000 | 1 100 000 |
| difference | 250 000 | 200 000 |
| rate | 0.2 Mbit/s | 0.16 Mbit/s |

Rate: the byte difference times 8, over 10 s.

Both are far below the 50 Mbit/s cap: normal.

## References

| Source |
|---|
| [milan-dp source: gPTP fields](../../milan-linux/src/milan_dp.c#L65) |
| [milan-dp source: stream fields](../../milan-linux/src/milan_dp.c#L298) |
| [flexPTP lock limit, 100 ns](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/src/flexptp/ptp_defs.h#L144) |
| [Lock rule after a grandmaster change, flexPTP](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/src/flexptp/stats.c#L62) |
| [NCM bandwidth cap, patch 0004](../../res/tdm8-pb2/ncm-patches/0004-usb-gadget-ncm-pace-bulk-requests.patch) |
| [Latest release page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases/latest): boot times, CPU, known issues |
| IEEE 802.1AS-2011 10.2.3 and 10.2.12: grandmaster and slave synchronization, cited in the flexPTP lock reset |
