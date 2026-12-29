# Glossary

**Level: Entry**

Short meanings for the words these guides use. Each guide links here the first time a word appears.

## The product

| Word | Meaning |
|---|---|
| Bosphorus bridge | the board running this software: a USB audio interface on one side, a Milan network device on the other |
| PB2 | BeagleBoard.org PocketBeagle 2 rev A1, the small board |
| Ethernet Cap | the plug-on board that gives the PB2 its Ethernet port (rev B) |
| SK | TI SK-AM62B-P1, the starter kit board with two RJ45 jacks and a headphone jack |
| BSP | board support package: the software and build files for a board, this repository |
| Image | a copy of a whole memory card, partitions included, in one file |
| Flash | write an image to a card, which erases the card |
| Build ID | the version plus the commit it was built from, for example `4.0.4+c30c7a6968e1`, in `/etc/os-release` |

## Audio over the network

| Word | Meaning |
|---|---|
| AVB | Audio Video Bridging: Ethernet rules for timed audio with reserved bandwidth |
| Milan | the strict AVB profile that makes devices from different makers work together |
| TSN | Time-Sensitive Networking, the wider family of Ethernet timing rules AVB belongs to |
| Entity | one device as the network sees it; the bridge is one entity |
| AVDECC, ATDECC | the protocol that finds entities, reads and changes their settings and connects their streams |
| Controller | the PC program that lists entities and connects them, for example Hive |
| Stream | a group of audio channels, or a clock, sent from one entity to others |
| Talker, listener | the sender of a stream; its receiver |
| AAF | the stream format for audio samples |
| CRF | the clock reference stream format: timestamps only, no audio |
| Connection, binding | a listener attached to a talker's stream |
| Map | which stream channel feeds which local channel, inside one entity |
| Cluster | one local channel object in the entity model; its offset counts from 0 |
| gPTP | the protocol that gives every device on the network the same time |
| Grandmaster | the device whose clock the whole network follows |
| Media clock | the 48 kHz sample timeline each entity plays and records by |
| Lock | a clock following its reference within its limit |
| SRP, MSRP | stream reservation: talker and listeners declare a stream, and AVB switches reserve its bandwidth |
| MAAP | how a talker claims a multicast address for its stream |
| Class A | the fastest AVB traffic class, used for every audio stream here |

## USB and the PC

| Word | Meaning |
|---|---|
| Gadget | the board acting as a USB device for the PC |
| UAC2 | USB Audio Class 2: the board's sound card function; no driver install |
| NCM | the default USB network function, `usb0` on the board |
| RNDIS | an older USB network function, an option for Windows without NCM |
| `usb0`, `eth0` | the board's USB network link; its Ethernet port |
| Link-local address | an IPv6 address starting `fe80::`, valid on one cable only; it needs the interface name after `%` |
| WASAPI | the Windows audio interface the bridge works with; there is no ASIO driver |
| Npcap | the Windows packet driver a controller needs to see AVDECC |
| ALSA | the Linux sound system |
| Frame | two meanings. In audio: one sample on every channel at one instant, 48,000 per second. On a network: one Ethernet packet, as in `talker_frames_tx` |
| Underrun | audio arriving too late to play, heard as a click or a gap |
| VID, PID, bcdDevice | the USB vendor number, product number and device revision a PC sees |

## Updates and boot

| Word | Meaning |
|---|---|
| Slot | one of two copies of the system on the card, A and B |
| A/B update | installing into the slot not running, so the other stays as a fallback |
| RAUC | the program that installs updates |
| Bundle | a signed update file, `bosphorus-X.Y.Z.raucb` |
| Mark good | accepting a healthy boot, so the boot loader keeps that slot |
| Watchdog | a timer that resets the board when the system stops answering |
| Boot loader, U-Boot | the programs that start before Linux and choose the slot |
| `/data` | the card's last partition: identity, keys and settings that every slot shares |
| Serial console | a text login over a three-wire serial cable, independent of any network |
| DIAG | the optional diagnostics mode, off in a release |

## Building

| Word | Meaning |
|---|---|
| Buildroot | the tool that builds the board's root file system |
| Root file system | everything Linux runs from, one slot's content |
| Device tree, DTB | the board's hardware description, compiled for the kernel |
| Overlay | files copied over the root file system at build time |
| Pin | a fixed revision of an outside source, checked by hash |
| Loader | the first boot programs: `tiboot3.bin`, `tispl.bin`, `u-boot.img` |

The [documentation index](README.md) lists the guides by reading level.
