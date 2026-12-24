# Help

**Level: Entry**

Start from what you see, and run the least disruptive check first. Do not reboot or reflash before you know which step fails.

## Where silence starts

```mermaid
flowchart LR
    Boot{Board boots} -->|No| Console["Serial console: PB2 passive RX only; card"]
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
| The board does not boot | the serial console shows a `BOOTCHOOSER:` line; on a PB2 watch it only through a passive RX | [Recover: no slot starts](recover.md#no-slot-starts) |
| `/run/bootgood` says `unhealthy` | `cat /run/bootgood.why` | [Recover: unhealthy boot](recover.md#unhealthy-boot) |
| The PC sees no sound card | another USB-C cable: it must carry data | a USB port on the PC itself, not a hub |
| The PC sees no network adapter | [Windows PC](../windows-hosts.md#2-check-the-network-adapter) or [Linux PC](../linux-hosts.md#check-the-usb-link-now) | Windows 10: switch to RNDIS |
| The controller lists nothing | the controller uses the board's USB adapter; Npcap on Windows | find the adapter by its hardware ID, as in [Windows PC](../windows-hosts.md#2-check-the-network-adapter) |
| The bridge is listed, the peer is not | the Ethernet cable and link; `milan-dp -g` shows `link_up=1` | on the PB2, the [Ethernet Cap](../network/pb2-ethcap.md) |
| The connection is refused | wait a few seconds after boot and connect again | the peer's input format: AAF, 8 channels, 48 kHz, 32-bit |
| Connected, but `talker_frames_tx` does not grow | a plain switch on the path reserves nothing | `source0` in `milan-dp` shows `declared:1` and `licensed:1` |
| Frames grow, nothing heard | the peer routes channels 1 and 2 to its output, unmuted; growing frames can carry silence | the PC application plays to channels 1 and 2 of the bridge; on Windows, in exclusive mode |
| Clicks or gaps | `milan-dp` twice, a minute apart: underrun and missed counts grow | [Live numbers](../manager/live-numbers.md) |
| Linux: ping over USB stops after minutes | the host kit is installed | [Linux troubleshooting](../linux-hosts.md#troubleshooting) |

The detailed checks are in [Debug audio](../developer/audio-debug.md). Fault reproductions in [Classic issues](../developer/classic-issues.md) disturb a working setup: use them only on a bench.

## Known issues

Each page on [Releases](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases) lists its known issues under **Known issues**. The [changelog](../../CHANGELOG.md) records what changed in each version.

Compare the issue with your build first: `grep '^BUILD_ID=' /etc/os-release` on the board prints it. [Findings](../findings/README.md) explain past failures that are fixed; they are history, not current problems.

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
| Numbers | two readings a minute apart, filtered as below |
| Errors | the error lines only, with any address or identifier replaced by `xxx` |

The full `milan-dp` output carries identifiers of the board and its peers. These filters keep only named counters, one per line. On the **board**:

```sh
milan-dp | grep -E '^(link_up|maap_valid|clock_locked|talker_active|talker_frames_tx|listener_frames_rx|talker_underruns|listener_underruns|usb_in_missed|usb_out_missed)=[0-9]+$'
milan-dp -g | grep -E '^(port_state=[A-Za-z_]+|(link_up|as_capable|gm_present|locked|gm_changes|sync_timeouts|announce_timeouts)=[0-9]+|time_error_ns=-?[0-9]+)$'
```

Read the result before you post it. Console output and logs can also hold identifiers: post only the lines that matter, edited as above.

**Never post** private keys, passwords, `/data/etc/avb/local.env` or other identity files, serial numbers, MAC addresses, host names, IP addresses, raw packet captures or private audio.

**Private reports: not available yet.** There is no private contact for sensitive findings so far. Until there is, report only what is safe to make public.
