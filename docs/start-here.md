# Start here

**Level: Entry**

This page gets you from a box of parts to the right files. At the end of the Entry guides, you hear your PC's audio on another Milan device.

```mermaid
flowchart LR
    PC[PC] <-->|USB data cable| B[Bosphorus bridge]
    B <-->|Ethernet| S[AVB switch or direct cable]
    S <--> P[Milan peer]
    P --> Speakers[Speakers or headphones]
```

*The bench. Sound leaves the PC over USB, crosses the network and comes out of the peer.*

The PB2 has no speaker output. You hear the sound on the peer, a second Milan device with a monitored output.

Words in **bold** below are in the [glossary](glossary.md).

## What you need

| Item | PB2 | SK |
|---|---|---|
| Board | PocketBeagle 2 rev A1 with the Ethernet Cap rev B | TI SK-AM62B-P1 |
| Card | microSD, 8 GB or more, and a card reader for the PC | the same |
| USB to the PC | a USB-C **data** cable to the board's USB-C port | a USB-C data cable to J13 |
| Power | from the same USB-C cable | a separate USB-C PD supply, 5 V to 15 V and 3 A, on J11 |
| Ethernet | a cable from the cap's RJ45 to the network | a cable from RJ45 J4 to the network |
| Console, optional; needed for a Windows PC with the peer cabled directly | a 3.3 V USB-serial adapter, wired as in [First boot](entry/first-boot.md#the-serial-adapter-optional) | a micro-USB cable to J15, the console port |
| Peer | a Milan device with an audio output you can listen to | the same |
| PC | Windows 11 or Linux | the same |
| PC programs | an ssh client (on Windows, the "OpenSSH Client" feature), a controller such as Hive, and Npcap on Windows | the same |
| First login | a network with DHCP, such as a home router; or USB from a Linux PC; or the serial console | the same |

A charge-only cable gives power but no data. The board needs a USB high-speed link: 32 channels each way do not fit a full-speed link.

> **To be verified on hardware:** photos of both boards with each connector marked, and the PB2 power budget with the cap.

Windows 10 has the USB audio driver from version 1703, but its USB network link is not promised. See [Windows PC](windows-hosts.md) for the fallback.

## Pick your files

Open the [Releases page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases) and use the release marked **Latest**. Download two files that match your board and job.

| Board and job | Image or bundle | Checksum |
|---|---|---|
| PB2, new or blank card | `sdcard-X.Y.Z.img.xz` | `sdcard-X.Y.Z.img.xz.sha256` |
| SK, new or blank card | `sdcard-sk-am62b-p1-X.Y.Z.img.xz` | `sdcard-sk-am62b-p1-X.Y.Z.img.xz.sha256` |
| Either board, already running Bosphorus | `bosphorus-X.Y.Z.raucb` | `bosphorus-X.Y.Z.raucb.sha256` |

`X.Y.Z` is the version, for example `4.0.4`. The PB2 and SK cards differ; one update **bundle** serves both boards.

A bundle cannot start a blank card. It holds one system copy, without the boot loader, the two **slots** or the `/data` partition. Start a new card from an image.

## Read the release page

The **Status** line says what was checked and where. A build-host check is not a board test.

Read every line of **Known issues** before you start. Each line names its effect and the boards it affects.

Tags ending in `-rc` and a number are test candidates. Use one only when you are asked to test it.

## Next

[Flash the card](FLASH.md). Already running Bosphorus? [Update safely](build/safe-update.md) instead. No board yet? A developer can [simulate the audio path on a PC](developer/simulation.md).
