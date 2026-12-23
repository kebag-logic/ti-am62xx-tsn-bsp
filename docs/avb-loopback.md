# The AVB stream-port loopback

**Level: Medium**

This page sends a received stream channel back to the network, so a peer can check that stream channel by channel.

## What it does

The bridge has a two-channel loopback between its Listener side and its Talker side.

| Side | Clusters | Where |
|---|---|---|
| Listener | "Loopback In 01", "Loopback In 02" | the last two AUDIO_CLUSTERs of STREAM_PORT_INPUT 0 |
| Talker | "Loopback Out 01", "Loopback Out 02" | the last two AUDIO_CLUSTERs of STREAM_PORT_OUTPUT 0 |

A controller maps a channel of a received stream onto "Loopback In 01".

The same samples then come out of "Loopback Out 01", which it maps onto a channel of any stream the bridge sends.

So any channel of any received stream can be sent back, to check that stream channel by channel. 02 works the same way, independently of 01.

The samples are bit for bit those received: nothing is mixed, converted or resampled.

The loopback is not a USB channel. The computer has 32 input channels and 32 output channels, and still receives every stream channel mapped onto its "AVB In" clusters.

```mermaid
flowchart LR
    RX["STREAM_INPUT 1<br/>channel 0"] --> PC[USB capture 9]
    RX --> L[Loopback In 01]
    L -->|96 frames| R[Loopback Out 01]
    R --> TX["STREAM_OUTPUT 2<br/>channel 7"]
```

*The PB2 example below: the received channel still reaches the PC, and also goes back out.*

## Clusters per board

The bridge has one stream port per direction: every cluster of a direction in one dynamic map, the loopback's clusters once.

A row of either map may name any AAF stream of its direction, 0 to 3 (IEEE 1722.1-2021 7.2.19).

Stream 4, CRF, carries no audio and takes no row.

| Board | Model ID | Port | Clusters | Loopback 01 | Loopback 02 |
|---|---|---|---|---|---|
| PocketBeagle 2 | `0x024B4C4250420205` | STREAM_PORT_INPUT 0 | 34: "AVB In 01" to "AVB In 32", "Loopback In 01", "Loopback In 02" | cluster offset 32, AUDIO_CLUSTER 32 | cluster offset 33, AUDIO_CLUSTER 33 |
| PocketBeagle 2 | | STREAM_PORT_OUTPUT 0 | 34: "AVB Out 01" to "AVB Out 32", "Loopback Out 01", "Loopback Out 02" | cluster offset 32, AUDIO_CLUSTER 66 | cluster offset 33, AUDIO_CLUSTER 67 |
| SK-AM62B-P1 | `0x024B4C534B000105` | STREAM_PORT_INPUT 0 | 36: 32 "AVB In", "Jack Out L", "Jack Out R", "Loopback In 01", "Loopback In 02" | cluster offset 34, AUDIO_CLUSTER 34 | cluster offset 35, AUDIO_CLUSTER 35 |
| SK-AM62B-P1 | | STREAM_PORT_OUTPUT 0 | 35: 32 "AVB Out", "Jack In", "Loopback Out 01", "Loopback Out 02" | cluster offset 33, AUDIO_CLUSTER 69 | cluster offset 34, AUDIO_CLUSTER 70 |

On both ports, cluster offset n is USB channel n + 1 for the first 32 clusters. The SK's jack clusters follow, and the loopback's two are last.

On factory defaults nothing is mapped onto or from the loopback. Each default map has the 32 stream channels only: channel j of stream s on offset 8s + j.

Factory defaults are a first start, and the one reset of the update to 4.0.4. The mappings a controller makes are saved and kept across restarts.

## Map it from a controller

The example sends channel 0 of STREAM_INPUT 1 back in channel 7 of STREAM_OUTPUT 2, on a PocketBeagle 2.

| # | Step | AVDECC command | Clause |
|---|---|---|---|
| 1 | Feed the loopback: on STREAM_PORT_INPUT 0, add {stream_index = 1, stream_channel = 0, cluster_offset = 32, cluster_channel = 0} | AECP `ADD_AUDIO_MAPPINGS` | IEEE 1722.1-2021 7.4.45; Milan v1.2 5.4.2.27 |
| 2 | Free channel 7 of STREAM_OUTPUT 2: on STREAM_PORT_OUTPUT 0, remove {2, 7, 23, 0} | AECP `REMOVE_AUDIO_MAPPINGS` | IEEE 1722.1-2021 7.4.46; Milan v1.2 5.4.2.28 |
| 3 | Send the loopback there: on STREAM_PORT_OUTPUT 0, add {2, 7, 32, 0} | AECP `ADD_AUDIO_MAPPINGS` | as step 1 |
| 4 | Check it: STREAM_PORT_INPUT 0 map_index 4 (clusters 32 and 33, or 32 to 35 on the SK), STREAM_PORT_OUTPUT 0 map_index 0 | AECP `GET_AUDIO_MAP` | IEEE 1722.1-2021 7.4.44; Milan v1.2 5.4.2.26 |
| 5 | Undo | `REMOVE_AUDIO_MAPPINGS` of the two added mappings, then `ADD_AUDIO_MAPPINGS` of {2, 7, 23, 0} | as above |

In a controller's matrix this is two crossings: the stream input channel with "Loopback In 01", and "Loopback Out 01" with the stream output channel.

The stream channel mapped onto "Loopback In 01" stays mapped onto its "AVB In" cluster too, so the computer still receives it.

"Loopback Out 01" can be mapped onto several stream output channels at once, of one stream or several.

A stream output channel takes one source, so the channel it takes must first be freed (step 2).

On the SK-AM62B-P1 the loopback's cluster offsets are 34 and 35 on the input port, 33 and 34 on the output port ([the table above](#clusters-per-board)).

## One source at a time

A loopback channel takes one stream channel at a time, as every input cluster does (IEEE 1722.1-2021 7.2.19).

| Case | Answer |
|---|---|
| "Loopback In 01" is free | `ADD_AUDIO_MAPPINGS` on STREAM_PORT_INPUT 0: `SUCCESS` |
| "Loopback In 01" is fed; a mapping of another stream channel onto it arrives | `BAD_ARGUMENTS`; no map changes, and no other mapping of that command is added |
| The same, onto "Loopback In 02", which is free | `SUCCESS`: 01 and 02 are independent |

To feed the loopback from another stream channel, remove the first mapping, then add the new one.

## Delay

A sample leaves "Loopback Out" 96 frames, 2 ms at 48 kHz, after the presentation time its own stream gave it.

The stream that carries it away then adds its presentation time offset, as it does for every channel.

With the default 2 ms offset, the sample is presented 4 ms after it was first due.

The delay is the same every time: for every stream, after a stream stops and starts again, and after a new mapping.

It does not drift, because both sides count frames of the same media clock.

A frame that reaches the bridge more than 2 ms after its presentation time is too late for the loopback: that frame is silent.

## Silence

"Loopback Out" carries silence, never old samples, in these cases:

| Case | Silent while |
|---|---|
| nothing is mapped onto "Loopback In" | it stays unmapped |
| the feeding stream is not bound, stopped, or not locked to the media clock | it stays so |
| the mapping onto "Loopback In" was removed or changed | from when the talker or the listener has the new map; a change plays the new source once both have it |
| the talker's timeline stepped back, a gPTP step | over the frames it had already sent |

A map edit takes effect within about 10 ms. A "Loopback Out" that was already mapped can still carry the old source for one packet after the command's `SUCCESS`, rarely two.

The exact rules are in [the internals page](developer/avb-loopback-internals.md#map-timing-and-silence).

## Names

A controller renames a loopback cluster with `SET_NAME` on its AUDIO_CLUSTER, as any cluster.

The names file `/var/lib/milan/cluster-names-<model>` has a line for each of them. No USB channel takes these lines ([the names file](usb-names.md#the-names-file)).

| Board | Lines | In order |
|---|---|---|
| PocketBeagle 2 | 68 | 32 input names, the two "Loopback In"; then 32 output names, the two "Loopback Out" |
| SK-AM62B-P1 | 71 | the same, with "Jack Out L" and "Jack Out R" before the "Loopback In", and "Jack In" before the "Loopback Out" |

## What can break

The loopback sends what it receives into a stream other devices listen to.

A wrong row puts the returned channel, or silence, in place of a PC channel for every listener of that stream.

Step 2 of the example takes channel 7 of STREAM_OUTPUT 2 from PC channel 24. Listeners of that channel hear the loopback until you undo.

Retest: the returned channel on a peer, at a constant delay, and PC channel 9 still in the recording. Then read back the maps:

```sh
milan-dp | grep -e '^input_map0=' -e '^output_map0='
```

After the example, `input_map0` holds `1.0>32.0` and `output_map0` holds `2.7>32.0`, no longer `2.7>23.0`.

## Undo

Remove the two added mappings, then add back the one you removed: step 5 of the [example](#map-it-from-a-controller). The maps are saved, so an undo also lasts across restarts.

## Updating to 4.0.4

This section moved to [the internals page](developer/avb-loopback-internals.md#updating-to-404).

## For integrators

The model, data path, CPU cost and host tests are on [the internals page](developer/avb-loopback-internals.md#for-integrators).
