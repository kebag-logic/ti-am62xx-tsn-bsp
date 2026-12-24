# The AVB stream-port loopback: internals

**Level: Developer**

This page holds the loopback's timing rules, its update history and its tests. To use the loopback, read [The AVB stream-port loopback](../avb-loopback.md).

## Map timing and silence

When a stream unlocks, what the loopback held of it is dropped before its `MEDIA_UNLOCKED` counter shows it.

That happens before the next packet is received, so the next 125 us slot is already silent.

The talker looks for a new map after each slot. Its first slot with the new map is the one after it has taken it.

The listener looks for a new map about every 10 ms.

While neither has the new map, a "Loopback Out" that was already mapped can still carry the old source. In tests that was one packet after the command's `SUCCESS`, rarely two.

A "Loopback In" whose source the map changes is silent from the first slot in which one of them has the map.

Once both have it, only the new source plays. A removed source stays silent.

So a newly mapped "Loopback Out" never carries a source removed before it.

A map change that leaves a "Loopback In" source as it was does not interrupt it.

A media clock restart (`mr` toggled) unlocks the stream at the packet that carries it, also when that packet is not played: too early, or another format.

A frame is never sent twice. After a step back, the frames already sent are silent until the talker is past them, or until the feeding stream locks again.

## Delay

The 96 frames are counted on the bridge's media clock, from the frame the sample's presentation time falls on.

The talker stamps a slot at its media clock time, less its send lead (milan-mediad `-w`), plus its fixed delay (`-F`). At their defaults, 125 us each, the two cancel.

With other values the delay is still the same every time, longer or shorter by their difference.

## Updating to 4.0.4

Updating to 4.0.4 resets the controller settings (names, bindings, formats, maps) once, to factory defaults, because the entity model changes.

The previous settings stay in the earlier model's journal, which 4.0.4 never writes, for a rollback.

| Board | 4.0.2 | 4.0.3 | 4.0.4 |
|---|---|---|---|
| PocketBeagle 2 | `0x024B4C4250420202` | `0x024B4C4250420203` | `0x024B4C4250420205` |
| SK-AM62B-P1 | `0x024B4C534B000102` | `0x024B4C534B000103` | `0x024B4C534B000105` |

The first 4.0.4 release candidate had `0x024B4C4250420204` and `0x024B4C534B000104`, with four stream ports each way. Updating from it resets the settings too.

What changes for a controller and a computer:

| Item | 4.0.3 | 4.0.4 |
|---|---|---|
| USB input channels | 34: the last two "Loopback 01", "Loopback 02" | 32 |
| Loopback | USB output channels 1 and 2, back to the computer and onto STREAM_PORT_OUTPUT 3 | any stream input channel, onto any stream output channel |
| Stream ports | four STREAM_PORT_INPUT and four STREAM_PORT_OUTPUT, one per stream | one each way: every cluster of a direction in one dynamic map |
| Clusters per port | inputs 8 (SK input 3: 10); outputs 8, the last 10 (SK: 11) | input 34 (SK: 36); output 34 (SK: 35), see [Clusters per board](../avb-loopback.md#clusters-per-board) |
| Cluster offset of USB channel n | n - 1 - 8p, on port p | n - 1, on port 0 |
| USB device revision (`bcdDevice`) | `0x4003` | `0x4004`: it differs from 4.0.3's, so a computer that knew 4.0.3 should read the descriptors afresh (not yet seen on a real computer). Every 4.0.4 release candidate has `0x4004`: a computer that knew another 4.0.4 candidate keeps its cached descriptors until the device is removed on it |

At its first start on the new model, milan-ctrld starts on the model's defaults in a new journal of its own, and saves as usual from then on.

It logs one warning naming each earlier model's journal. It never changes, renames or deletes those files, so a rollback to the other slot finds its settings.

A provisioned bridge's journals are treated the same way: the new model saves to `journal-soc-<id>-<model>.bin` beside the earlier ones.

On a board first started on the new model, milan-ctrld creates blank journals for the three earlier models, so a rollback to any of them starts there on its defaults.

A journal of a 24-channel model is no longer imported: it is named in the warning and left as it is, as the others are.

Other models' journals never stop milan-ctrld: it names them and starts on this model's defaults.

A journal of this model that milan-ctrld cannot open stops it, and the log says why ([README](../../milan-linux/README.md)).

The first boot after the update has no names file for the new model, so USB shows the default names until a controller renames them.

## What does not change

- The streams, their formats, and the default routing: channel j of stream s is USB channel 8s + j + 1, both ways.
- The USB channels, 32 each way, their names and their order.
- Stream priority and class A traffic, USB visibility without an Ethernet link, and the usb0 rate cap.

## For integrators

| Item | Value | Source |
|---|---|---|
| Model | `stream_ports: single` and `port_clusters` (34 and 34; the SK's 36 and 35); `cluster_names` lists every cluster in order | [`endstation_pb2_bridge.yaml`](../../milan-linux/config/endstation_pb2_bridge.yaml), [`endstation_sk_am62b_bridge.yaml`](../../milan-linux/config/sk-am62b/endstation_sk_am62b_bridge.yaml) |
| Data path | one line per loopback channel, indexed by media clock frame. The listener writes each received frame at its presentation time; the talker reads the frame 96 earlier in every 125 us slot. Neither waits for the other, and neither takes a lock | [`loopback.h`](../../milan-linux/src/loopback.h) |
| Placement | a talker tap anchored at the last two clusters of STREAM_PORT_OUTPUT 0; milan-ctrld publishes each port's cluster count and its run of USB channels in the datapath block | [`talker_tap.h`](../../milan-linux/src/talker_tap.h) `from_end`; [`datapath.h`](../../milan-linux/src/datapath.h) |
| One source | the AECP map rules: an input cluster channel takes one stream channel; the command is refused before any map changes | the AECP core in milan-fpga |
| CPU | about 85 ns per received PDU with both channels mapped, and about 20 ns per 125 us talker slot that carries both channels (15 ns one that carries none), under 0.1 % of a slot, measured on an x86 build host, not on a board | [the loopback line test](../../milan-linux/tests/test_loopback.c) |
| Counters | milan-mediad logs, per loopback channel, the frames written, those written after the talker read their place (`late`, a lower bound: a read during the write is not always counted), the cuts and the frames sent | [`loopback.h`](../../milan-linux/src/loopback.h) |
| Gadget names | `TDM8_CHANNEL_NAMES_PORT_CHANNELS=32`, `TDM8_CHANNEL_NAMES_PORT_EXTRA=2`: after the 32 names of a direction, the names file has 2 lines no USB channel takes | [`uac2-milan.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env), [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) |
| Gadget names, SK | 4 input lines and 3 output lines no USB channel takes: the jack's are added (`TDM8_CHANNEL_NAMES_EXTRA_INPUTS=2`, `TDM8_CHANNEL_NAMES_EXTRA_OUTPUTS=1`) | [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) |
| Journal | a new model starts on its defaults; the earlier models' journals are named in a warning and left as they are | [`model_update.c`](../../milan-linux/src/model_update.c) |

Tested on a host:

| Target | Checks |
|---|---|
| `make -C milan-linux check` | [the loopback map test](../../milan-linux/tests/run-netns-loopback-map.sh) `pb2`: the loopback fed from every STREAM_INPUT in turn and sent on every STREAM_OUTPUT; the samples bit-exact, 96 frames and one presentation time offset late, on all 16 pairs |
| `make -C milan-linux check` | the loopback map test, `pb2`: silence while unmapped; a second source refused; Loopback In moved within a stream: silence between, nothing of the first after |
| `make -C milan-linux check` | the loopback map test, `pb2`: the feeding stream dropped and back at the same delay; Loopback In 01 and 02 fed from two streams |
| `make -C milan-linux check` | the loopback map test, `pb2`: the whole input port in one `ADD_AUDIO_MAPPINGS` within 250 ms, 34 rows (36 on the SK, `make -C milan-linux check-sk-jack`); the maps kept across a restart |
| `make -C milan-linux check` | the loopback map test, `pb2-mic`: the same with a microphone tap configured |
| `make -C milan-linux check` | [the loopback line test](../../milan-linux/tests/test_loopback.c): the line alone, written and read by two threads at once; a talker step back sends nothing twice; the generation wrap brings no old frame back |
| `make -C milan-linux check` | [the listener test](../../milan-linux/tests/test_listener_rx.c): the listener's own code; nothing written before the input locks; the old source silent in the very next slot after the listener takes a map that removes or moves it, its stream's mr toggle, a timestamp jump, an unbind or an interruption; the other loopback channel plays on |
| `make -C milan-linux check` | [the model change test](../../milan-linux/tests/run-netns-model-change.sh): beside the first 4.0.4 release candidate's journal, milan-ctrld starts on defaults, warns once, saves a renamed entity across a restart, and leaves the previous files byte for byte; that candidate's milan-ctrld then starts on them |
| `make -C milan-linux check-sk-jack` | the same on the SK model, without and with the "Jack In" tap |
| `make -C milan-linux check` | [the AECP test](../../milan-linux/tests/aecp.py): one stream port each way with a dynamic map, the cluster counts and names, `SET_NAME` and `GET_NAME`, the maps, an offset past the last cluster refused |

> **To be verified on hardware:** the loopback's CPU on the Cortex-A53, and the delay on real streams ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).
