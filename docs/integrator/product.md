# How it works

**Level: Entry**

This page follows one sample from the PC to the network and back. It explains why a device can be visible and still silent. Words are explained in the [glossary](../glossary.md).

## One sample, out and back

```mermaid
flowchart LR
    subgraph Out[Out: PC to peer]
        Play[PC playback channel 9] --> OUT[USB OUT] --> Talker[Bridge talker]
        Talker --> S1[Stream AVB Out 09-16, channel 0] --> PeerIn[Peer listener]
    end
    subgraph Back[Back: peer to PC]
        PeerOut[Peer talker] --> S2[Stream AVB In 09-16, channel 0]
        S2 --> Listener[Bridge listener] --> IN[USB IN] --> Rec[PC recording channel 9]
    end
```

*Two separate paths. Directions are named from the PC: USB OUT carries playback to the board, USB IN carries recording back.*

The PC plays channel 9 to the bridge's sound card. The bridge's **talker** sends it in its second output stream, `AVB Out 09-16`, as that stream's channel 0.

A peer listening to that stream plays it.

The way back is its own connection. When a peer's stream is connected to the bridge's second input, its channel 0 reaches the PC as recording channel 9.

PC channels count from 1; stream channels and map offsets count from 0. By default, channel j of stream s is PC channel 8 × s + j + 1, both ways.

| Each way | Value |
|---|---|
| USB channels | 32, at 48 kHz, 32-bit |
| Audio streams | 4, of 8 channels each (`AVB Out 01-08` to `AVB Out 25-32`, `AVB In 01-08` to `AVB In 25-32`) |
| Clock streams | 1 CRF output, 1 CRF input |

## Four separate steps

Sound needs four separate steps. Each can work while the next fails, which is why a listed device can still be silent.

The controller does discovery, connection and the map. The reservation is done by the network: the devices declare their streams, and AVB switches on the path reserve bandwidth.

| Step | What it does | Example of a failure |
|---|---|---|
| Discovery | the controller finds the entity | the controller uses the wrong network adapter |
| Connection | a listener is attached to a talker's stream | the peer's input does not accept the format |
| Reservation | AVB switches reserve the stream's bandwidth | a plain switch on the path: listed, connected, silent |
| Map | which stream channel feeds which local channel | the right stream, but the peer routes another channel |

The bridge's map is dynamic: a controller can change it. [First sound](../entry/first-sound.md) uses the default map.

## The clock

Every device on a Milan network shares one network time, from **gPTP**. One device, the grandmaster, leads it; the network elects it automatically.

Each entity also has a **media clock**, its 48 kHz sample timeline. The bridge's comes from network time by default; it can follow an input stream instead.

Each stream packet carries a presentation time: by default 2 ms after its samples' own time. Listeners play it then, so all listeners of one stream play together.

The bridge's USB recording is 1.5 ms later than that presentation time, a fixed delay on top. [Live numbers](../manager/live-numbers.md) shows how to read it on the board.

## Control and media

| Path | What it carries | Where |
|---|---|---|
| USB sound card | 32 channels each way | the UAC2 function |
| USB network link, `usb0` | AVDECC control, and filtered IPv4, ARP and IPv6 copies | between the PC and `eth0` |
| Ethernet, `eth0` | audio and clock streams, network time, control | the network |

The PC's controller reaches the network through `usb0`. A filter copies control frames each way, up to 1,000 frames/s and 2 Mbit/s per direction, half kept for AVDECC.

Audio streams and network time never cross `usb0`. The [USB control bridge](../control-relay.md) explains the filter.

## Optional: what runs on the board

This part is for developers who want the names behind the picture.

```mermaid
flowchart LR
    Ctrl[milan-ctrld: control] --> DP[Shared state] --> Media[milan-mediad: media]
    Time[flexptpd: gPTP time] --> Media
    Media <--> USB[USB sound card]
    Media <--> Eth[Ethernet streams]
    Ctrl <--> Eth
    Ctrl <--> USBN[usb0 network link]
    USBN <-->|control relay: filtered copies| Eth
```

*Three daemons. Control and media meet in a shared state block.*

| Component | Role | Source |
|---|---|---|
| `milan-ctrld` | discovery, settings, connections, saved state | [milan-linux README](../../milan-linux/README.md) |
| `milan-mediad` | the talker and listener, on the media clock | [milan-linux README](../../milan-linux/README.md) |
| `flexptpd` | gPTP time for the board | [flexptpd README](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/linux/README.md) |
| Control relay | AVDECC and filtered IP between `usb0` and `eth0` | [`control-relay.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/control-relay.sh) |
| `S99bootgood` | marks a healthy boot good | [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) |
| RAUC | installs signed updates into the spare slot | [Image build](image-build.md) |

The four processor cores have fixed jobs. [Invariants](invariants.md#cpu-plan) lists them with their sources.

```mermaid
flowchart LR
    subgraph SoC[AM6254: four Cortex-A53 cores]
        C0[CPU 0: control, gPTP, interrupts, logins]
        C1[CPU 1: USB playout and capture]
        C2[CPU 2: listener, CRF input]
        C3[CPU 3: talker, CRF output]
    end
    USB[USB sound card] <--> C1
    Eth[Ethernet streams] --> C2
    C3 --> Eth
    Ctl[usb0 and AVDECC] <--> C0
```

*CPUs 1 to 3 are kept free of other work; everything else runs on CPU 0.*

| Hardware | PB2 | SK |
|---|---|---|
| Board | PocketBeagle 2 rev A1, AM6254 | SK-AM62B-P1, AM6254 |
| Processor | four Arm Cortex-A53 cores | the same |
| Memory | 512 MiB | 2 GB |
| Ethernet | Ethernet Cap rev B: DP83867 on CPSW port 2 | on-board DP83867 at address 1, on CPSW port 2 |
| USB | USB-C in device role | J13 |

[Porting to SK-AM62B-P1](porting-sk-am62b.md) compares the two boards in detail, with sources.
