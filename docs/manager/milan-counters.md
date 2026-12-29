# Reading the Milan counters

**Level: Medium**

Every Milan device keeps standard counters.

A controller app reads them with the GET_COUNTERS command. They only count up, so one reading says little: compare two, taken in the same session.

Read them before and after a change. An input's counters restart at each new connection, and some output counters at each start. Compare within one connection or one run.

Switching the [audio tracing](../audio-tracing.md) starts the counters of streams again too, while the connection goes on. Do not compare across such a change.

[Live numbers](live-numbers.md#how-the-clocks-fit) shows how the clocks fit.

## Where to read them

| Counters | Controller app | On the board |
|---|---|---|
| Network interface: link and grandmaster | yes | no |
| Clock domain: lock counts | yes | no: `milan-dp` field `clock_locked` is only the state now, `1` or `0` |
| Stream inputs and outputs | yes | `milan-dp`, `milan_stream_input<k>` and `milan_stream_output<k>` lines |

Sources: [AECP status](../../milan-linux/AECP-STATUS.md), [milan-dp source](../../milan-linux/src/milan_dp.c#L382).

## Network interface and clock

| Counter | One-line meaning | Normal | Bad means | Call |
|---|---|---|---|---|
| `LINK_UP` | times the Ethernet link came up | equal to `LINK_DOWN`, or one more | grows often: cable or switch port flapping | network administrator |
| `LINK_DOWN` | times the link went down | stays still in service | grows: as above | network administrator |
| `GPTP_GM_CHANGED` | times the network changed grandmaster; the first one after boot, this device or another, is not counted | small, still in service | grows: the clock master is unstable | network administrator |
| `LOCKED` | times the media clock became locked | equal to `UNLOCKED`, or one more | | |
| `UNLOCKED` | times the media clock lost lock | still in service | grows: clock problems | developer |

A grandmaster lost and back adds 2 to `GPTP_GM_CHANGED`: the device is its own grandmaster meanwhile. That happens when the grandmaster's link is pulled, it reboots, or its gPTP stops.

A link flap while the device itself is the grandmaster adds nothing.

With the internal clock source the domain is always locked, the device making that clock itself: from the start `LOCKED` is `1` and `UNLOCKED` `0`.

Switching to a stream's clock that is already locked adds nothing. Switching to one not yet locked adds one `UNLOCKED`, then one `LOCKED` when it locks.

A lost AAF clock-source stream keeps the domain locked for 5.5 s after the loss is seen: a 5 s holdover plus 0.5 s to follow it again.

A shorter loss adds nothing.

Longer, it adds one `UNLOCKED`, and one `LOCKED` when the stream is back.

A CRF clock source has no such holdover: the host test reads it unlocked 0.7 s after the loss. The audio inputs' lock counts can stay unchanged.

## Stream inputs

On the board, values print in this fixed order.

| Position | Counter | One-line meaning | Normal while streaming |
|---|---|---|---|
| 0 | `MEDIA_LOCKED` | the stream's clock became locked | one per connection, also after a re-patch to another talker |
| 1 | `MEDIA_UNLOCKED` | the stream's clock lost lock | still |
| 2 | `STREAM_INTERRUPTED` | the stream paused | still |
| 3 | `SEQ_NUM_MISMATCH` | packets missing or out of order | still |
| 4 | `MEDIA_RESET` | the sender restarted its media | still |
| 5 | `TIMESTAMP_UNCERTAIN` | the sender's time was unsure | still |
| 8 | `UNSUPPORTED_FORMAT` | packets in a format not accepted | `0` |
| 9 | `LATE_TIMESTAMP` | packets whose play time had already passed | still |
| 10 | `EARLY_TIMESTAMP` | packets arrived far too early | still |
| 11 | `FRAMES_RX` | packets received | grows steadily |

Positions 6 and 7 are not used.

## Stream outputs

| Position | Counter | One-line meaning | Normal |
|---|---|---|---|
| 0 | `STREAM_START` | the output started sending | one per start |
| 1 | `STREAM_STOP` | the output stopped | one per stop |
| 2 | `MEDIA_RESET` | the media restarted | still |
| 3 | `TIMESTAMP_UNCERTAIN` | time was unsure when sending | still |
| 4 | `FRAMES_TX` | packets sent | grows steadily |

Positions 2 to 4 go back to `0` each time the output starts. Compare them within one run, between a start and the next stop.

## Worked example

The line below is made up but realistic.

```text
milan_stream_input0=valid:f3f binds:1 1 0 0 2 0 0 0 0 0 0 0 384000
```

| Part | Value | Reading |
|---|---|---|
| `milan_stream_input0` | input 0 | the first 8-channel audio input |
| `binds:1` | one connection | connected once since start |
| position 0 | `1` | locked once: good |
| position 3 | `2` | two packets missing or reordered |
| position 11 | `384000` | 48 s of packets at 8000 per second |

Two mismatches in 48 s needs a second reading.

If the count keeps growing, call the network administrator first.

Input counters restart at each new connection.

## References

| Source |
|---|
| Milan v1.2 Table 5.13: network interface counters, cited in [the AECP tests](../../milan-linux/tests/aecp.py) |
| Milan v1.2 Tables 5.16 and 5.17: stream counters, cited in [`media.h`](../../milan-linux/src/media.h#L63) |
| Milan v1.2 5.4.2.25, IEEE 1722.1-2021 Table 7-154: lock counters, cited in [the flexPTP lock reset](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/src/flexptp/stats.c#L62) |
| Milan v1.2 5.3.8.10 and Table 5.4: counter reset at binding, cited in [USB entity visibility](../usb-entity-visibility.md#protocol-references) |
| [AECP status](../../milan-linux/AECP-STATUS.md) |
| [milan-dp source](../../milan-linux/src/milan_dp.c#L382) |
