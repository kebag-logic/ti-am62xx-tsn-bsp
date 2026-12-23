# Latency

**Level: Medium**

This page shows where the board's delay comes from, and the one latency setting an owner may change: the USB request depth, 8 or 6.

Latency is the delay from a sample's arrival to its departure. The board counts it in frames: one frame is one sample on every channel, 1/48000 s.

## How it works

Sound from the PC waits in the board's buffer, travels the network, then waits for its presentation time.

The presentation time is the moment, set by the talker, at which every listener plays the sample.

```mermaid
flowchart LR
    Play[PC playback] -->|144 frames, 3 ms| Talker[Talker sends]
    Talker -->|2 ms offset| Pres[Presentation time]
    Pres --> Queue[0.5 ms playout queue]
    Queue --> USB[1 ms of USB IN requests]
    USB --> Capture[PC capture]
```

*Nominal delays of one bridge, from PC to network and back to a PC. The PC's own audio buffers come on top.*

| Stage | Setting | Default |
|---|---|---|
| PC to network: the board's buffer | `AVB_TALKER_LEVEL` | 144 frames, 3 ms |
| Network: presentation time offset | `AVB_PTO_NS` | 2 ms |
| Network to PC: playout queue | `AVB_PLAYOUT_QUEUE_NS` | 0.5 ms |
| Network to PC: USB IN requests | `TDM8_REQ_NUMBER` × 125 µs | 8, 1 ms |

From the PC to the network, a sample is presented at most about 5 ms after the PC sent it: 3 ms of buffer plus the 2 ms offset.

From the network to the PC, a sample reaches the PC 1.5 ms after its presentation time with 8 requests, 1.25 ms with 6.

## Why the defaults

The 3 ms buffer rides a PC that stops sending for 2 ms; a 1 ms buffer did not.

Busy PCs stop longer: one Windows 11 PC once paused for about 7 ms in 10 minutes. Keep such a PC from stalling.

The USB requests are queued ahead of the PC's polls. 4 requests gave empty packets on the board under load; 8 leave about 875 µs of margin.

6 requests is the other supported depth, 250 µs sooner at the PC. On the board it still had a rare 250 µs gap.

The other values in the table are set for every release. Change them only as a developer, with the comments in `/etc/avb/avb.env` in front of you.

## Compare 8 and 6 requests

Do this on a bench, not on a show system. Use the same PC, the same streams and the same load for both runs.

First save a baseline with 8, as in [Change one setting](README.md#save-a-baseline). On the **board**, during 10 minutes of playback and capture:

```sh
milan-dp | grep -e '^playout_usb_latency_ns=' -e '^usb_in_missed=' -e 'underruns='
```

Run it at the start and at the end. `playout_usb_latency_ns` should read about 1500000 with 8.

Then set 6. On the **board**:

```sh
cp /data/etc/avb/local.env /data/etc/avb/local.env.before
echo 'TDM8_REQ_NUMBER=6' >> /data/etc/avb/local.env
reboot
```

The gadget takes the depth when it starts, so the reboot is needed. Repeat the 10 minutes; `playout_usb_latency_ns` should now read about 1250000.

## What can break

Fewer requests leave the board less time to refill one. A late refill gives the PC an empty packet: a gap in the recording, and `usb_in_missed` grows.

Keep 6 only if `usb_in_missed` and the underrun counts grew no more than with 8. Any growth that 8 did not show means: go back to 8.

The change touches capture only, network to PC. Playback from the PC keeps its own 16 requests, which add no delay.

## Undo

On the **board**, put the saved file back and reboot:

```sh
cp /data/etc/avb/local.env.before /data/etc/avb/local.env
reboot
```

Retest: `playout_usb_latency_ns` reads about 1500000 again, then [First sound](../entry/first-sound.md).

The numbers come from the comments in [`avb.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env) and [`uac2-milan.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env).
