# First boot

**Level: Entry**

You connect the board, boot the new card, log in, change the password and check the boot. You need a card made with [Flash the card](../FLASH.md).

## 1. Connect the PB2

Do all wiring with the power off: on the PB2, the USB-C cable is the power.

```mermaid
flowchart LR
    Card[microSD card] --> PB2
    Cap[Ethernet Cap rev B] --- PB2
    Cap -->|Ethernet cable| Net[Switch or peer]
    PC -->|USB-C data cable: power, audio, network| PB2
    Serial[USB-serial adapter, optional] ---|P1.30 and P1.32| PB2
```

*PB2 connections. The cap sits on the PB2 headers.*

Seat the Ethernet Cap on the PB2 headers, insert the card and plug in the Ethernet cable. Plug the USB-C cable into the PC last: the board starts at once.

> **To be verified on hardware:** a photo or drawing of the cap orientation on the headers, with pin 1 marked, and the board LEDs to expect during the first boot.

## 1. Connect the SK

The SK has its own power supply. It must boot from the microSD card, which its boot-mode switches select.

```mermaid
flowchart LR
    Switch[Boot switches set to microSD] --> SK
    Card[microSD card] --> SK
    Power[USB-C supply, 5 V to 15 V] --> SK
    PC <-->|USB-C data cable to J13| SK
    PC ---|USB cable to XDS110: console| SK
    SK -->|Ethernet cable, active port| Net[Switch or peer]
```

*SK connections. Only one RJ45 is active: CPSW port 2, with the PHY at address 1.*

Set the boot switches for microSD, insert the card, then connect Ethernet, J13 and the XDS110 port to the PC. Connect the power supply last.

> **To be verified on hardware:** the exact SK boot switch positions for microSD, a photo marking the active RJ45, and the LEDs to expect.

TI's [SK-AM62B-P1 user's guide](https://www.ti.com/lit/ug/spruj40/spruj40.pdf), section 2.1.6.16.2, documents the boot switches.

## 2. What the first boot does

The first boot creates the board's identity and SSH host keys on `/data`. It also grows `/data` to the end of the card, so it takes longer than later boots.

A health check then runs for at most 90 s. A healthy boot is marked good, and the board keeps this slot.

## 3. Log in

```mermaid
flowchart LR
    Boot[Board booted] --> Way{How to reach it}
    Way --> Serial[Serial console]
    Way --> Eth[Ethernet: DHCP address]
    Way --> USB[USB: IPv6 link-local, Linux]
    Eth --> SSH[ssh as root]
    USB --> SSH
    Serial --> Pw[Change the password]
    SSH --> Pw
    Pw --> Check[Check build and slot]
```

*Three ways in. The serial console needs no network at all.*

The login is `root`, password `root`. Change it at once (step 4).

**Ethernet.** The board asks for an address by DHCP on `eth0`. Find the new address in your router's list of DHCP clients.

On the **PC**:

```sh
ssh root@ETH0_ADDRESS
```

Check and accept the host key on the first connection. Without a DHCP server on the cable, use the serial console or USB instead.

**USB, on Linux.** The USB link has no IPv4 address by default. Its IPv6 link-local address works at once; [Linux PC](../linux-hosts.md#check-the-usb-link-now) finds it.

**USB, on Windows.** Use Ethernet or the serial console for the first login. [Windows PC](../windows-hosts.md) explains the USB network link.

**Serial console.** Both boards use 115200 baud, 8 data bits, no parity, 1 stop bit (115200 8N1).

| Board | Board side | PC side |
|---|---|---|
| PB2 | `ttyS3`: P1.30 is the board's TX, P1.32 its RX | a 3.3 V USB-serial adapter: its RX to P1.30, its TX to P1.32, its ground to a board ground |
| SK | `ttyS2` on the XDS110 debug USB port | the XDS110's serial port |

Never use a 5 V adapter on the PB2 pins. On Linux, open the port with a terminal program such as picocom:

```sh
picocom -b 115200 /dev/ttyUSB0
```

On Windows, use a terminal program such as PuTTY on the adapter's COM port at 115200.

> **To be verified on hardware:** the PB2 ground pin to use, and which of the XDS110's serial ports carries the SK console.

## 4. Change the password

On the **board**:

```sh
passwd
```

SSH accepts the password on every network the board is on. Change it before the board joins a network you do not control.

Installing SSH keys does **not** replace this step: password login stays on. [Owner provisioning](../owner-provisioning.md) adds keys on `/data`.

The new password lives in the running slot only. After an [update](../build/safe-update.md) the new slot starts with `root` again: change it again there.

## 5. Check the boot

On the **board**:

```sh
grep -e '^VERSION_ID=' -e '^BUILD_ID=' /etc/os-release
cat /run/bootgood
rauc status
df -h /data
ls /data/.growrootfs.done
```

| Command | Healthy result |
|---|---|
| `os-release` | `VERSION_ID` is the release you flashed; `BUILD_ID` adds its commit |
| `/run/bootgood` | `good`. The file appears when the health check ends, at most 90 s after it starts |
| `rauc status` | two root slots, one booted and marked good |
| `df -h /data` | much larger than the 256 MiB it shipped with |
| `.growrootfs.done` | the file exists: `/data` has grown |

`unhealthy` names its reason in `/run/bootgood.why`. Go to [Recover](recover.md) or [Help](help.md) with that line.

## Next

Set up the PC: [Windows PC](../windows-hosts.md) or [Linux PC](../linux-hosts.md).
