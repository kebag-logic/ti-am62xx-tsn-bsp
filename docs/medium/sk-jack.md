# SK headphone jack

**Level: Medium**

The SK board has a 3.5 mm headset jack; the PB2 has none. This page plays a received stream on its headphones, or sends its microphone in a stream.

> **NOT validated on SK-AM62B-P1 hardware.** The jack's data path is tested on a PC only; nothing has played through the codec or been captured from it yet.

## How it works

The jack is three extra clusters on the SK. The jack is unmapped by default, so it is silent until a controller maps it.

```mermaid
flowchart LR
    Listener[Received stream] --> Map["input map<br/>offsets 32 and 33"]
    Map --> Convert[Rate converter] --> Phones[Headphones]
    Mic[Microphone] --> Adapt[Rate converter]
    Adapt --> Jack["output map<br/>offset 32"] --> Talker[Sent stream]
```

*The jack has its own clock, so a converter follows the network clock each way.*

| Cluster | Port | Cluster offset | Name |
|---|---|---|---|
| headphones left | STREAM_PORT_INPUT 0 | 32 | "Jack Out L" |
| headphones right | STREAM_PORT_INPUT 0 | 33 | "Jack Out R" |
| microphone | STREAM_PORT_OUTPUT 0 | 32 | "Jack In" |

The SK's loopback clusters follow the jack's: 34 and 35 on the input port, 33 and 34 on the output port.

The jack's codec runs on its own 12.288 MHz crystal. A rate converter follows the network's media clock, within ±1000 ppm, and locks in about 10 s.

## Play a stream on the headphones

The steps below assume the default rows. Save the rows first, as [Save and compare the rows](routing.md#save-and-compare-the-rows) shows.

Connect one of the SK's stream inputs 0 to 3 to a peer's talker, the direction [First sound](../entry/first-sound.md#6-the-other-way-record-from-the-peer) records from.

Start the peer at a low level. Put the headphones on only once you have heard that it is quiet.

Then, on STREAM_PORT_INPUT 0:

| Step | Command | Rows |
|---|---|---|
| Left | `ADD_AUDIO_MAPPINGS` | {stream, channel, 32, 0} |
| Right | `ADD_AUDIO_MAPPINGS` | {stream, channel, 33, 0} |

For channels 0 and 1 of STREAM_INPUT 0, the rows are {0, 0, 32, 0} and {0, 1, 33, 0}.

The same stream channels still play on the PC: a stream channel may feed several clusters.

The headphones play 4 ms after the presentation time, the time the talker set for each sample. The codec's own delay comes on top, not measured.

That is about 2.5 ms after the PC's capture with 8 USB requests, the default.

The jack's output is not in step with other listeners. Use it to listen, not to measure.

## Send the microphone

A stream channel has one source, so free one first. The example puts the microphone in channel 0 of STREAM_OUTPUT 3, in place of PC channel 25.

A peer hears it once it is connected to STREAM_OUTPUT 3, the direction [First sound](../entry/first-sound.md#4-connect-the-stream) connects.

On STREAM_PORT_OUTPUT 0:

| Step | Command | Rows |
|---|---|---|
| 1. Free the channel | `REMOVE_AUDIO_MAPPINGS` | {3, 0, 24, 0} |
| 2. Map the microphone | `ADD_AUDIO_MAPPINGS` | {3, 0, 32, 0} |

The microphone is the headset's mic ring, with the codec's mic bias. The codec adds a fixed +20 dB of gain.

## Read it back

On the **board**:

```sh
milan-dp | grep -e '^input_map0=' -e '^output_map0='
grep 'jack ' /var/log/messages | tail -n 3
grep -E "capture attached|capture lost its device|jack's capture" /var/log/messages | tail -n 3
```

The map lines should hold `0.0>32.0` and `0.1>33.0` for the headphones, `3.0>32.0` for the microphone.

The `jack ` lines should show `jack active, locked` once a mapped input listens. The last line shows the microphone's latest state.

The codec's card is `AM62xSKEVM`. `cat /proc/asound/cards` lists it.

## What can break

The jack's mixer is set once, at 0 dB, by `sk-jack-mixer.sh`. Do not change ALSA controls by hand while the stack runs: [Debug audio](../developer/audio-debug.md) says why.

If the codec loses its playback device, the headphones stay silent until the media daemon restarts; a reboot does that ([#80](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/80)). A lost microphone reopens by itself.

The microphone takes a stream channel from the PC. Listeners of that channel hear the microphone in place of PC channel 25.

A jack mapping kept across a reboot is not tested yet.

Retest: a tone from the talker in the headphones; the microphone heard on a peer that listens to STREAM_OUTPUT 3 channel 0.

## Undo

Remove the rows you added, and put back the row you freed. Then [compare the rows](routing.md#save-and-compare-the-rows) with the saved ones: they must print `SAME ROWS`. Play the original signal again.

| Step | Port | Command | Rows |
|---|---|---|---|
| 1 | STREAM_PORT_INPUT 0 | `REMOVE_AUDIO_MAPPINGS` | {0, 0, 32, 0} and {0, 1, 33, 0} |
| 2 | STREAM_PORT_OUTPUT 0 | `REMOVE_AUDIO_MAPPINGS` | {3, 0, 32, 0} |
| 3 | STREAM_PORT_OUTPUT 0 | `ADD_AUDIO_MAPPINGS` | {3, 0, 24, 0} |

> **To be verified on hardware:** sound on the headphones, the microphone level, the jack mapping across a reboot and the controller steps ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

The jack's internals and host tests are in the [SK bring-up checklist](../integrator/bring-up-sk-am62b.md#the-jack-output).
