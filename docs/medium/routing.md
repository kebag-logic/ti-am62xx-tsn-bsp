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

Routing never changes a stream's format. The board sends AAF, 8 channels, 48 kHz, 32-bit, on every output. An input may take a narrower format, set apart from routing: [below](#receive-a-2-channel-stream).

The streams keep running during an edit. The board takes a new map within about 10 ms, and saves it for the next boot.

## Move one pair

The example sends PC playback channels 3 and 4 in channels 0 and 1 of STREAM_OUTPUT 0, in place of PC channels 1 and 2.

It assumes the default rows. Save the rows first, as [Save and compare the rows](#save-and-compare-the-rows) shows.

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

A controller reads the same with `GET_AUDIO_MAP`.

### Save and compare the rows

On the **board**, paste this command once per login. It lists every row of both maps, one per line, sorted, so that the order a controller uses does not count:

```sh
maps() {  # maps: the rows of both stream-port maps, one per line, sorted
  milan-dp | awk -F'[= ]' '/^(input|output)_map0=/ { for (i = 2; i <= NF; i++) print $1, $i }' | sort
}
```

Before a change, save them; this list is your undo list. The file is in `/tmp`, lost at a reboot, and none of these edits needs one:

```sh
maps > /tmp/maps-before.txt
```

After the undo, compare. It prints `SAME ROWS`, or the rows that differ:

```sh
maps > /tmp/maps-after.txt && diff /tmp/maps-before.txt /tmp/maps-after.txt && echo "SAME ROWS"
```

## Receive a 2-channel stream

A peer that sends only 2 channels needs an input with a 2-channel format. Each input offers 8 channels and narrower formats of up to 8; outputs offer 8 only.

```mermaid
flowchart LR
    Save[Save format and map] --> Off[Disconnect input 0]
    Off --> Clear[Remove rows of channels 2 to 7]
    Clear --> Two[Set 2 channels]
    Two --> On[Connect the 2-channel talker]
    On --> Undo[Undo: disconnect, set 8, add the rows back, connect]
```

*The board refuses a narrower format while a row still uses a channel past it.*

The example narrows STREAM_INPUT 0 on the default rows. Save its format and the rows first, on the **board**, with `maps` from [above](#save-and-compare-the-rows):

```sh
milan-dp | grep '^sink0=' | grep -o 'format:[0-9a-f]*' > /tmp/format-before.txt
maps > /tmp/maps-before.txt
```

On a custom map, step 2 removes every `input_map0` row from `0.2>` to `0.7>`, not only the default ones.

Then, from the controller:

| Step | Command | On |
|---|---|---|
| 1. Disconnect the input | the controller's "disconnect", ACMP `DISCONNECT_RX` | STREAM_INPUT 0 |
| 2. Remove the rows of channels 2 to 7 | `REMOVE_AUDIO_MAPPINGS` of {0, 2, 2, 0} to {0, 7, 7, 0} | STREAM_PORT_INPUT 0 |
| 3. Set 2 channels | `SET_STREAM_FORMAT` to `0x0205022000806000` | STREAM_INPUT 0 |
| 4. Read it back | `GET_STREAM_FORMAT` and `GET_AUDIO_MAP` | STREAM_INPUT 0, STREAM_PORT_INPUT 0 |
| 5. Connect the 2-channel talker | the controller's "connect" | STREAM_INPUT 0 |

Step 3 fails with `BAD_ARGUMENTS` while a row still uses channels 2 to 7. The 8-channel format is `0x0205022002006000`.

After step 3, `milan-dp | grep '^sink0='` shows the new format. PC capture channels 3 to 8 then stay silent.

Undo, in this order: disconnect, `SET_STREAM_FORMAT` back to `0x0205022002006000`, add the six rows back, and connect again.

Rows of channels 2 to 7 are refused until the input is 8 channels wide again.

Retest after the undo: the rows compare as `SAME ROWS`, and the format matches, as below. Sound must play on PC channels 1 to 8.

```sh
milan-dp | grep '^sink0=' | grep -o 'format:[0-9a-f]*' > /tmp/format-after.txt
diff /tmp/format-before.txt /tmp/format-after.txt && echo "SAME FORMAT"
```

> **To be verified on hardware:** these steps in Hive, and which narrower formats it offers ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

## What can break

A wrong row sends the wrong PC channel, or silence, to every listener of that stream. A peer playing those channels hears the change at once.

Retest: play a test tone on PC channel 3 alone, then on channel 4 alone. The peer must hear them on stream channels 0 and 1.

[First sound](../entry/first-sound.md#5-listen) shows how to listen. After the undo, compare the rows with the saved ones ([Save and compare the rows](#save-and-compare-the-rows)).

A model change resets the maps to defaults, once, as the update to 4.0.4 did ([updating](../avb-loopback.md#updating-to-404)).

## Undo

Reverse the steps: remove the rows you added, then add back the rows you removed. For the example:

| Step | Command | Rows |
|---|---|---|
| 1 | `REMOVE_AUDIO_MAPPINGS` | {0, 0, 2, 0} and {0, 1, 3, 0} |
| 2 | `ADD_AUDIO_MAPPINGS` | {0, 0, 0, 0}, {0, 1, 1, 0}, {0, 2, 2, 0} and {0, 3, 3, 0} |

The default rows are {s, j, 8s + j, 0} for streams 0 to 3 and channels 0 to 7, both ways.

After the undo, the map lines must match the ones you saved. Then play the tones again.

## Related

| Page | For |
|---|---|
| [The AVB stream-port loopback](../avb-loopback.md) | sending a received channel back to the network |
| [SK headphone jack](sk-jack.md) | the SK's extra clusters, 32 and up |
| [USB audio names](../usb-names.md) | the cluster names a PC shows |
| [Dynamic maps](../../milan-linux/README.md#dynamic-maps) | the rules, with their sources |
