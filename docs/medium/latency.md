# Latency

**Level: Medium**

This page shows where the board's delay comes from, and the one latency setting an owner may change: the USB request depth: 4, 6 or 8.

Latency is the delay from a sample's arrival to its departure. The board counts it in frames: one frame is one sample on every channel, 1/48000 s.

## How it works

Sound from the PC waits in the board's buffer, travels the network, then waits for its presentation time.

The presentation time is the moment, set by the talker, at which every listener plays the sample.

```mermaid
flowchart LR
    Play[PC playback] -->|144 frames, 3 ms| Talker[Talker sends]
    Talker -->|2 ms offset| Pres[Presentation time]
    Pres --> Queue[0.5 ms playout queue]
    Queue --> USB[0.5 ms of USB IN requests]
    USB --> Capture[PC capture]
```

*Nominal delays of one bridge, from PC to network and back to a PC. The PC's own audio buffers come on top.*

| Stage | Setting | Default |
|---|---|---|
| PC to network: the board's buffer | `AVB_TALKER_LEVEL` | 144 frames, 3 ms |
| Network: presentation time offset | `AVB_PTO_NS` | 2 ms |
| Network to PC: playout queue | `AVB_PLAYOUT_QUEUE_NS` | 0.5 ms |
| Network to PC: USB IN requests | `TDM8_REQ_NUMBER` × 125 µs | 4, 0.5 ms |

From the PC to the network, a sample is presented at most about 5 ms after the PC sent it: 3 ms of buffer plus the 2 ms offset.

From the network to the PC, a sample reaches the PC 1 ms after its presentation time with 4 requests: 1.25 ms with 6, 1.5 ms with 8.

## Why the defaults

The 3 ms buffer rides a PC that stops sending for 2 ms; a 1 ms buffer did not.

Busy PCs stop longer: one Windows 11 PC once paused for about 7 ms in 10 minutes. Keep such a PC from stalling.

The USB requests are queued ahead of the PC's polls. 4 requests leave the board about 375 µs to refill one.

The board's network requests are queued on the USB controller's own CPU. This is meant to keep a refill from waiting for network work on the other CPU.

Before, 4 requests gave empty packets under load. With the thread, 4 (the default) and 4.0.4's 8 gave no empty packet, underrun or USB slip on one board.

usb0 carried about half its 50 Mbit/s cap in that run.

Without that queueing, the board picks 8: with `TDM8_NCM_SUBMIT_CPU=-1`, with ECM, or with the thread on a CPU other than `AVB_USB_IRQ_CPU`. A `TDM8_REQ_NUMBER` you set is kept.

6 and 8 requests are the other supported depths, 250 and 500 µs later at the PC, with 625 and 875 µs of margin.

Choose 8 on a board where programs of your own write much memory while USB audio runs.

That depth rides out short bursts of it. Long bursts, such as those of `dd bs=16M`, still leave gaps ([#305](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/305)).

The other values in the table are set for every release. Change them only as a developer, with the comments in `/etc/avb/avb.env` in front of you.

## Compare 4 and 8 requests

Do this on a bench, not on a show system. Use the same PC, the same streams and the same load for both runs.

Record a continuous signal from a peer on the PC for 10 minutes, such as a steady tone, with capture running the whole time.

A gap in that recording is the real test.

The counters help, but they miss some gaps. `usb_in_missed` counts requests that missed their slot; a slot with no request queued at all is not counted.

First save a baseline with 4, as in [Change one setting](README.md#save-a-baseline). On the **board**, at the start and the end of the 10 minutes:

```sh
milan-dp | grep -e '^usb_in_missed=' -e 'underruns='
tdm8-uac2.sh status | grep 'req_number'
```

Take both readings while the PC records, and compare the two. Closing a recording adds some 40 to `usb_in_missed`, though [no audio is lost](../media-diagnostics.md#missed-usb-packets-in-every-image).

The `usb_in_missed` line must be there: without it, the kernel does not count, and only the recording can judge. `uac2.req_number = 4` is the depth in use.

Then set 8. On the **board**, with `env_set` from [Settings files](settings.md#change-one-value). Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_set TDM8_REQ_NUMBER=8 && reboot
```

The gadget takes the depth when it starts, so the reboot is needed. After it, `tdm8-uac2.sh status` must show `uac2.req_number = 8`. Then repeat the 10 minutes.

`milan-dp` prints `playout_usb_latency_ns`, 1000000 with 4 and 1500000 with 8. It is the configured sum of the two network-to-PC stages, not a measurement.

## What can break

Fewer requests leave the board less time to refill one. A late refill gives the PC an empty packet: a gap in the recording.

Keep 8 only if the run with 4 had a gap or counter growth that the run with 8 did not have. Then report the PC and the load.

Without such a difference, go back to 4: it is 500 µs sooner.

The change touches capture only, network to PC. Playback from the PC keeps its own 16 requests, which add no delay.

To keep 8 after such a run, run `env_keep` ([Keep a change](settings.md#keep-a-change)).

## Undo

On the **board**. A new login has none of the commands: paste the block of [Change one value](settings.md#change-one-value) again first. Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_undo && reboot
```

Retest: `tdm8-uac2.sh status` shows `uac2.req_number = 4` again, then [First sound](../entry/first-sound.md).

The numbers come from the comments in [`avb.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env) and [`uac2-milan.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env).
