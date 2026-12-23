# First sound

**Level: Entry**

You play a quiet test signal on the PC and hear it on a second Milan device, the peer. Then you record audio from the peer.

You need a board that passed [First boot](first-boot.md), and a PC that sees the bridge's sound card and network link ([Windows](../windows-hosts.md) or [Linux](../linux-hosts.md)).

> **To be verified on hardware:** this page has not been run end to end. Still needed: the tested peer and its firmware, Hive version, topology and controller labels.

## The path of the sound

```mermaid
flowchart LR
    Clock[Network time, gPTP] --> Bridge
    Clock --> Peer
    PC[PC playback channels 1 and 2] --> Bridge
    Bridge --> Out[Stream AVB Out 01-08]
    Out -->|connect in the controller| In[Peer audio input]
    In --> Peer --> Monitor[Peer output to speakers]
```

*Both devices share one network time. The controller connects the bridge's stream to the peer's input.*

Discovery and sound are separate steps. The controller can list both devices while no audio flows yet.

## 1. Connect the network

Connect the bridge's Ethernet to the peer, directly or through an AVB switch set up for Milan. A plain office switch can show both devices yet pass no audio.

The bridge reserves its streams by default (**SRP**, see the [glossary](../glossary.md)). An AVB switch on the path takes part in the reservation.

## 2. Find both devices

Start the controller on the bridge's USB network adapter. With Ethernet unplugged it lists one entity, `Kebag-logic - Bosphorus bridge`: the bridge, seen over USB.

Plug in Ethernet and refresh. The peer appears next to the bridge.

## 3. Check the clock

Every device must follow the same network time. The network elects one **grandmaster** on its own; it can be the bridge.

On the **board**:

```sh
milan-dp -g
```

`as_capable=1` means the Ethernet link carries network time. `port_state` reads `SLAVE` when the bridge follows another device, or `MASTER` when it is the grandmaster.

By default the bridge's **media clock**, its 48 kHz sample timeline, is its internal one, derived from network time. Choose the peer's clock source in the controller.

> **To be verified on hardware:** the peer clock setting that was tested with the bridge.

## 4. Connect the stream

In the controller's connection matrix, connect the bridge's output stream `AVB Out 01-08` to an audio input of the peer. That stream carries PC playback channels 1 to 8, at 48 kHz.

The peer's input must accept an 8-channel 48 kHz stream. Choose such a format on the peer if the controller offers one.

On the **board**, check that the stream is reserved and sending:

```sh
milan-dp | grep -e '^maap_valid=' -e '^source0=' -e '^talker_active=' -e '^talker_frames_tx='
```

`maap_valid=1` means the bridge holds a stream address. `source0` shows `declared:1` and `licensed:1`. Run the command twice: `talker_frames_tx` grows.

The bridge can refuse a connection in the first seconds after boot, before it holds an address. Wait a few seconds and connect again.

## 5. Listen

Route the peer's input channels 1 and 2 to its speaker or headphone output. Turn its volume **low** first.

On the PC, play a quiet stereo test signal to the bridge's playback device, channels 1 and 2. A signal that says or plays "left" and "right" separately is best.

You hear left on the peer's channel 1 and right on channel 2. Stop playback: the sound stops.

Nothing heard while `talker_frames_tx` grows? Check the peer's routing and volume, then go to [Help](help.md#where-silence-starts).

## 6. The other way: record from the peer

```mermaid
flowchart LR
    Peer[Peer output stream] -->|connect in the controller| In[Bridge stream AVB In 01-08]
    In --> Rec[PC recording channels 1 to 8]
```

Connect a peer output stream to the bridge's input stream `AVB In 01-08`. Its channels arrive on PC recording channels 1 to 8.

Record from the bridge's recording device on the PC, and play a signal on the peer. On the board, `listener_frames_rx` grows in `milan-dp`.

## 7. Undo

Disconnect both streams in the controller. With no listener left, the bridge stops sending: `talker_frames_tx` stops growing.

A listening device saves its connections. The bridge keeps its input connections on `/data` and restores them at boot, until you disconnect them.

## Next

[How it works](../integrator/product.md) follows one sample through the bridge. The SK's headphone jack is an optional route for later.
