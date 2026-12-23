# Channel routing

**Level: Medium**

This page moves a PC channel to another stream channel, or a stream channel to another PC channel. A controller app makes the change; nothing on the board is edited.

A map is the table that joins USB channels and stream channels ([glossary](../glossary.md#audio-over-the-network)).

## How it works

The board has 32 USB channels each way and four 8-channel streams each way. A map joins them: one map for the streams it sends, one for those it receives.

```mermaid
flowchart LR
    PC["PC playback<br/>channel 1"] --> C["cluster offset 0<br/>AVB Out 01"]
    C --> S["STREAM_OUTPUT 0<br/>channel 0"]
    S --> Peer[Milan peer]
```

*PC channels count from 1; clusters and stream channels count from 0. PC channel c + 1 is cluster offset c.*

A cluster is one named channel on the Milan side, such as "AVB Out 01".

Each map row is four numbers: {stream, stream channel, cluster offset, cluster channel}. The cluster channel is always 0 here.

By default, row {s, j, 8s + j, 0} joins channel j of stream s to PC channel 8s + j + 1. So stream 1 channel 0 is PC channel 9.

## The rules

| Direction | Rule |
|---|---|
| Sent: PC playback to a stream | a stream channel has one source; a stream channel no row names sends silence |
| Received: a stream to PC capture | a PC channel takes one stream channel; one stream channel may feed several PC channels |
| Both | the stream channel must exist in the stream's format; the whole edit is taken, or none of it |

Each stream keeps one format: AAF, 8 channels, 48 kHz, 32-bit. Routing changes which channels carry what, never the number of channels in a stream.

The streams keep running during an edit. The board takes a new map within about 10 ms, and saves it for the next boot.

## Move one pair

The example sends PC playback channels 3 and 4 in channels 0 and 1 of STREAM_OUTPUT 0, in place of PC channels 1 and 2.

In a controller with a mapping matrix, such as Hive, this is two crossings moved on the output map. In AVDECC commands, on STREAM_PORT_OUTPUT 0:

| Step | Command | Rows |
|---|---|---|
| 1. Free the two stream channels | `REMOVE_AUDIO_MAPPINGS` | {0, 0, 0, 0} and {0, 1, 1, 0} |
| 2. Remove the old rows of PC channels 3 and 4 | `REMOVE_AUDIO_MAPPINGS` | {0, 2, 2, 0} and {0, 3, 3, 0} |
| 3. Add the new rows | `ADD_AUDIO_MAPPINGS` | {0, 0, 2, 0} and {0, 1, 3, 0} |

Step 1 comes first because a stream channel takes one source. After all three steps, stream channels 2 and 3 send silence, as no row names them.

Step 2 is optional. Without it, PC channels 3 and 4 are sent twice: in channels 0 and 1, and in channels 2 and 3.

> **To be verified on hardware:** the Hive version and its matrix steps for this edit ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

## Read it back

On the **board**:

```sh
milan-dp | grep -e '^input_map0=' -e '^output_map0='
```

Each line gives the row count, then each row as `stream.channel>cluster.cluster_channel`. After the example, `output_map0` holds `0.0>2.0` and `0.1>3.0`, and no longer `0.0>0.0`.

A controller reads the same with `GET_AUDIO_MAP`. Save the two lines before a change: they are your undo list.

## What can break

A wrong row sends the wrong PC channel, or silence, to every listener of that stream. A peer playing those channels hears the change at once.

Retest: play a test tone on each moved PC channel and listen on the peer, as [First sound](../entry/first-sound.md#5-listen) does. Then compare the map lines with the ones you saved.

A model change resets the maps to defaults, once, as the update to 4.0.4 did ([updating](../avb-loopback.md#updating-to-404)).

## Undo

Reverse the steps: remove the rows you added, then add back the rows you removed. For the example:

| Step | Command | Rows |
|---|---|---|
| 1 | `REMOVE_AUDIO_MAPPINGS` | {0, 0, 2, 0} and {0, 1, 3, 0} |
| 2 | `ADD_AUDIO_MAPPINGS` | {0, 0, 0, 0}, {0, 1, 1, 0}, {0, 2, 2, 0} and {0, 3, 3, 0} |

The default rows are {s, j, 8s + j, 0} for streams 0 to 3 and channels 0 to 7, both ways.

## Related

| Page | For |
|---|---|
| [The AVB stream-port loopback](../avb-loopback.md) | sending a received channel back to the network |
| [SK headphone jack](sk-jack.md) | the SK's extra clusters, 32 and up |
| [USB audio names](../usb-names.md) | the cluster names a PC shows |
| [Dynamic maps](../../milan-linux/README.md#dynamic-maps) | the rules, with their sources |
