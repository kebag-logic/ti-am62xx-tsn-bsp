# First sound

**Level: Entry**

You play a quiet test signal on the PC and hear it on a second Milan device, the peer. Then you record audio from the peer.

You need a board that passed [First boot](first-boot.md), and a PC that sees the bridge's sound card and network link ([Windows](../windows-hosts.md) or [Linux](../linux-hosts.md)).

> **To be verified on hardware:** this page has not been run end to end. Still needed: the tested peer and its firmware, Hive version, topology and controller labels.

| You need | Windows PC | Linux PC |
|---|---|---|
| Controller | Hive, see [Windows PC](../windows-hosts.md#3-install-the-controller) | Hive built from source, or Hive on a Windows PC; see [Linux PC](../linux-hosts.md#the-controller-on-linux) |
| Audio program | one that uses WASAPI exclusive mode, see [Windows PC](../windows-hosts.md#1-check-the-sound-card) | `speaker-test` and `arecord`, from alsa-utils |
| Peer | a Milan device whose input takes an AAF stream of 8 channels, 48 kHz, 32-bit, with an output you can hear | the same |
| Peer, for step 6 | an output stream the bridge's input accepts: AAF, 8 channels, 48 kHz, 32-bit | the same |

> **To be verified on hardware:** a named peer model and firmware that meets these needs, with its monitor route.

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

## 1. Optional: the bridge alone

Skip this step if the bridge's Ethernet is already connected. Otherwise, start the controller on the bridge's USB network adapter now, before any Ethernet cable.

It lists one entity, `Kebag-logic - Bosphorus bridge`: the bridge, seen over USB. If it lists nothing, fix that first with [Help](help.md).

## 2. Connect the network

Plan how you will reach the board's console before you move a cable. An Ethernet login ends when the cable moves to the peer.

| Your setup | Manage the board through |
|---|---|
| Linux PC | the USB link ([Linux PC](../linux-hosts.md#log-in-over-usb)) |
| Windows PC; bridge and peer on an AVB switch set up for Milan, with a DHCP server on that network | Ethernet, as before |
| Windows PC; peer cabled directly to the bridge | the serial console: wire it before you move the cable; on a PB2 only once its boot is good ([why](first-boot.md#the-serial-adapter-optional)) |

Connect the bridge's Ethernet to the peer, directly or through an AVB switch set up for Milan. If the bridge is already on such a network, leave it connected.

A plain office switch can show both devices yet pass no audio.

The bridge and the peer declare their streams (**SRP**, see the [glossary](../glossary.md)). AVB switches on the path reserve the bandwidth for them; the controller only connects.

Refresh the controller on the bridge's USB network adapter. The peer appears next to the bridge.

## 3. Check the clock

Every device must follow the same network time. The network elects one **grandmaster** on its own; it can be the bridge or the peer.

On the **board**:

```sh
milan-dp -g
```

First check `link_up=1`, `as_capable=1` and `gm_present=1`: the link carries network time and a grandmaster leads it. Then read `port_state`:

| `port_state` | The bridge | Go on when |
|---|---|---|
| `SLAVE` | follows another grandmaster | `locked=1` |
| `MASTER` | is the grandmaster itself; its own `locked` stays `0` | the peer follows it: the peer's controller page names the bridge as its grandmaster |

Both devices must name the same grandmaster. The bring-up checklist uses the same test ([SK bring-up](../integrator/bring-up-sk-am62b.md#on-the-board), item 14).

The bridge's **media clock**, its 48 kHz sample timeline, is by default its internal one, taken from network time. The peer's media clock is a separate choice.

> **To be verified on hardware:** the peer's media clock setting. Putting both devices on their internal media clock is untested and only a first thing to try.

## 4. Connect the stream

In the controller's connection matrix, connect the bridge's output stream `AVB Out 01-08` to an audio input of the peer. That stream carries PC playback channels 1 to 8, at 48 kHz.

The stream is AAF, 8 channels, 48 kHz, 32-bit samples. Choose that format for the peer's input if the controller offers a choice.

On the **board**, check that the stream is reserved and sending:

```sh
milan-dp | grep -e '^maap_valid=' -e '^source0=' -e '^talker_active=' -e '^talker_frames_tx='
```

`maap_valid=1` means the bridge holds a stream address. `source0` shows `declared:1` and `licensed:1`. Run the command twice: `talker_frames_tx` grows.

Growing frames prove the stream runs, not that it carries sound: they flow with silence too. Step 5 checks the sound itself.

The bridge can refuse a connection in the first seconds after boot, before it holds an address. Wait a few seconds and connect again.

## 5. Listen

Route the peer's input channels 1 and 2 to its speaker or headphone output. Turn its volume **low** first.

On the PC, play a test tone to the bridge's playback device, first on channel 1, then on channel 2.

On Linux, find the bridge's card number with `aplay -l`; here it is card 1. Each command plays a tone on one channel, then stops:

```sh
speaker-test -D hw:1 -c 32 -r 48000 -F S32_LE -t sine -f 440 -S 10 -s 1
speaker-test -D hw:1 -c 32 -r 48000 -F S32_LE -t sine -f 440 -S 10 -s 2
```

`-S 10` plays the tone at 10 % of full scale. An older `speaker-test` without `-S` plays it at 80 %: keep the peer's volume low.

On Windows, play a tone with your exclusive-mode program on channel 1, then channel 2.

You hear the first tone on the peer's channel 1 and the second on channel 2. Stop playback: the sound stops.

> **To be verified on hardware:** these `speaker-test` lines on the bridge, and a named Windows program and its settings.

Nothing heard while `talker_frames_tx` grows? Check the peer's routing and volume, then go to [Help](help.md#where-silence-starts).

## 6. The other way: record from the peer

```mermaid
flowchart LR
    Peer[Peer output stream] -->|connect in the controller| In[Bridge stream AVB In 01-08]
    In --> Rec[PC recording channels 1 to 8]
```

This step needs a peer with a matching output stream; skip it otherwise.

Connect that stream to the bridge's input stream `AVB In 01-08`. Its channels arrive on PC recording channels 1 to 8.

Play a signal on the peer, and record from the bridge's recording device on the PC. On the board, `listener_frames_rx` grows in `milan-dp`.

On Linux, this records 10 s and shows a level meter while it runs:

```sh
arecord -D hw:1 -c 32 -r 48000 -f S32_LE -d 10 -V mono peer-test.wav
```

With 32 channels the meter shows one peak for all channels together. It moves with the peer's signal; a meter that stays at zero means silence arrives.

To check channels 1 and 2 one by one, play the peer's signal on one channel at a time, or open the recording in an audio editor.

> **To be verified on hardware:** this `arecord` line on the bridge.

## 7. Undo

Disconnect both streams in the controller. With no listener left, the bridge stops sending: `talker_frames_tx` stops growing.

A listening device saves its connections. The bridge keeps its input connections on `/data` and restores them at boot, until you disconnect them.

## Next

[How it works](../integrator/product.md) follows one sample through the bridge. The SK's headphone jack is an optional route for later.
