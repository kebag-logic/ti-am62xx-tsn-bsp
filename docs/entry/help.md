# Help

**Level: Entry**

Start from what you see, and run the least disruptive check first. Do not reboot or reflash before you know which step fails.

## Where silence starts

```mermaid
flowchart LR
    Boot{Board boots} -->|No| Console[Serial console and card]
    Boot -->|Yes| USB{PC sees the sound card}
    USB -->|No| Cable[Data cable and USB port]
    USB -->|Yes| Seen{Controller lists both devices}
    Seen -->|No| Adapter[Adapter, Npcap, Ethernet link]
    Seen -->|Yes| Frames{Frames grow}
    Frames -->|No| Binding[Connection, reservation, clock]
    Frames -->|Yes| Map[Peer routing, mute and volume]
```

*Follow the arrows from the left. The first "No" is where to look.*

| Symptom | Check first | Then |
|---|---|---|
| The board does not boot | the serial console shows a `BOOTCHOOSER:` line | [Recover: no slot starts](recover.md#no-slot-starts) |
| `/run/bootgood` says `unhealthy` | `cat /run/bootgood.why` | [Recover: unhealthy boot](recover.md#unhealthy-boot) |
| The PC sees no sound card | another USB-C cable: it must carry data | a USB port on the PC itself, not a hub |
| The PC sees no network adapter | [Windows PC](../windows-hosts.md#2-check-the-network-adapter) or [Linux PC](../linux-hosts.md#check-the-usb-link-now) | Windows 10: switch to RNDIS |
| The controller lists nothing | the controller uses the board's USB adapter; Npcap on Windows | unplug and replug USB to identify the adapter |
| The bridge is listed, the peer is not | the Ethernet cable and link; `milan-dp -g` shows `link_up=1` | on the PB2, the [Ethernet Cap](../network/pb2-ethcap.md) |
| The connection is refused | wait a few seconds after boot and connect again | the peer's input format: 8 channels, 48 kHz |
| Connected, but `talker_frames_tx` does not grow | a plain switch on the path reserves nothing | `source0` in `milan-dp` shows `declared:1` and `licensed:1` |
| Frames grow, nothing heard | the peer routes channels 1 and 2 to its output, unmuted | the PC application plays to channels 1 and 2 of the bridge |
| Clicks or gaps | `milan-dp` twice, a minute apart: underrun and missed counts grow | [Live numbers](../manager/live-numbers.md) |
| Linux: ping over USB stops after minutes | the host kit is installed | [Linux troubleshooting](../linux-hosts.md#troubleshooting) |

The detailed checks are in [Debug audio](../developer/audio-debug.md). Fault reproductions in [Classic issues](../developer/classic-issues.md) disturb a working setup: use them only on a bench.

## Known issues

Each release page lists its known issues under **Known issues**. The [changelog](../../CHANGELOG.md) records what changed in each version.

Compare the issue with your `BUILD_ID` first. [Findings](../findings/README.md) explain past failures that are fixed; they are history, not current problems.

## Report a problem

Search the [issue list](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues) first: your problem may be known. If not, open a new issue with the facts below.

| Include | Example |
|---|---|
| Board | PB2 with Ethernet Cap rev B, or SK |
| Build | the `BUILD_ID` line of `/etc/os-release` |
| PC | operating system and version, audio application, controller and version |
| Topology | direct cable or switch model, the peer's model and stream format |
| Steps | what you did, in order, from a fresh boot if you can |
| Expected and seen | what should happen, and what happened instead |
| Last good version | the newest `BUILD_ID` that worked, if any |
| Numbers | two `milan-dp` readings a minute apart, filtered as below |

The filter drops the lines that carry device identifiers. On the **board**:

```sh
milan-dp | grep -v -e '^entity_id=' -e '^mac=' -e '^gm_id=' -e 'stream_id' -e 'dest_mac'
```

**Never post** private keys, passwords, `/data/etc/avb/local.env` or other identity files, serial numbers, MAC addresses, host names, IP addresses, raw packet captures or private audio.

> **To be verified on hardware:** a private reporting route for sensitive findings is not set up yet. Until it is, report only what is safe to make public.
