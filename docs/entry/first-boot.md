# First boot

**Level: Entry**

You connect the board, boot the new card, log in, change the password and check the boot. You need a card made with [Flash the card](../FLASH.md).

## 1. Connect the board

Do the part for your board, with everything unplugged. Then go on with step 2.

### PB2

On the PB2 the USB-C cable is the power: the board starts as soon as it is plugged in, and stops when it is unplugged.

```mermaid
flowchart LR
    Card[microSD card] --> PB2
    Cap[Ethernet Cap rev B] --- PB2
    Cap -->|Ethernet cable| Net[Switch or peer]
    PC -->|USB-C data cable: power, audio, network| PB2
    Serial[3.3 V USB-serial adapter, optional] ---|ground while off; TX and a pulled-up RX only once the boot is good| PB2
```

*PB2 connections. The cap sits on the PB2 headers.*

Check the cap's orientation before you seat it. Unsure, or the cap does not slide on without force? Stop: a cap on the wrong pins can damage both boards.

Seat the cap, insert the card and plug in the Ethernet cable. Using a serial adapter? Read its part below before you wire anything. Plug USB-C in last.

> **To be verified on hardware:** a drawing of the cap on the PB2 rev A1 with pin 1 marked, the power a PC port must supply, and the LEDs.

#### The serial adapter, optional

**Read this before wiring.** A header pin must never see a voltage while the PB2 is off or still in reset: that damages the processor.

BeagleBoard's [PB2 expansion header page](https://docs.beagleboard.org/boards/pocketbeagle-2/04-expansion.html) gives this warning and the pin tables.

So connect only ground while the board is off. A confirmed passive RX may also stay on from power-on.

| Adapter wire | PB2 pin | When |
|---|---|---|
| Ground | P1.15 or P1.16, ground | while the board is off, before USB-C; keep it on until the board is off again |
| RX, its input | P1.30, the board's console output (UART0 TX) | a passive RX: at any time; a pulled-up RX: only once this boot is marked good |
| TX, its output | P1.32, the board's console input (UART0 RX) | only once this boot is marked good, and only while you type |
| Power (VCC) | none | never connect it |

Treat every adapter's RX as pulled up to 3.3 V, a voltage on P1.30, unless its maker says it is passive.

Use a 3.3 V adapter, never a 5 V one.

Until a boot is marked good, the board can restart on its own. The watchdog restarts a boot that fails its checks, even while USB and the console work ([Recover](recover.md#unhealthy-boot)).

So connect TX or a pulled-up RX only after one of these: a passive RX shows this boot's `bootgood: slot A healthy:` or `bootgood: slot B healthy:` line, or `cat /run/bootgood` prints `good` over SSH.

A line with `not healthy` means: leave TX and any pulled-up RX off.

Without either, log in over Ethernet instead, on a network with DHCP for that time. You see the console from the moment you connect RX, not the early boot log.

Take TX and a pulled-up RX off before any change that can restart the board: `reboot`, `poweroff`, an update, or a setting applied by a reboot.

Give that command over SSH, not on the console. Keep ground on until the board is off.

> **To be verified on hardware:** P1.15 and P1.16 with the cap seated, and adapters with a passive RX ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

### SK

The SK boots from the card only when its boot switches SW1 and SW2 select microSD. Set them first, as TI's [user's guide](https://www.ti.com/lit/ug/spruj40/spruj40.pdf#page=15) shows in figures 2-9 and 2-10.

| Connector | Job |
|---|---|
| J11, USB-C | power only, from a USB-C supply of 5 V to 15 V |
| J13, USB-C | data to the PC: sound card and network link. It can also power the board |
| J15, micro-USB | the serial console, through an on-board USB-serial chip (FT4232HL) |
| J16, micro-USB | the debug probe (XDS110), not needed here |
| J7, USB Type-A | a host port for USB devices, not used here |
| J4, RJ45 | the bridge's Ethernet: CPSW port 2, PHY at address 1 |
| J6, RJ45 | CPSW port 1, switched off in this image |

```mermaid
flowchart LR
    Switch[SW1 and SW2 set to microSD] --> SK
    Card[microSD card] --> SK
    Console[PC: micro-USB cable to J15] --- SK
    Power[USB-C supply on J11] --> SK
    PC <-->|USB-C data cable on J13| SK
    SK -->|Ethernet cable on J4| Net[Switch or peer]
```

*SK connections. Only J4 carries the bridge's Ethernet.*

Set the boot switches and insert the card first. Then connect Ethernet to J4 and the console to J15. Plug in the supply on J11, then the PC on J13.

Either USB-C connector can power the board. With both plugged in, the port with the higher power contract does.

The J15 console chip is powered by the PC, so the console stays open while the board is off.

> **To be verified on hardware:** the SW1 and SW2 positions on your board revision, the J4 link light, whether a PC port alone powers the board, and the LEDs.

The connector names come from TI's [SK-AM62B-P1 design files](https://www.ti.com/lit/zip/sprm860), schematic and netlist, and the [SK device tree](../../res/tdm8-sk/k3-am625-sk-usb.dts).

TI's [user's guide](https://www.ti.com/lit/ug/spruj40/spruj40.pdf) covers power in section 2.1.6.15.1 and the console in 2.1.6.9.

## 2. What the first boot does

The first boot creates the board's identity and SSH host keys on `/data`. It also grows `/data` to the end of the card, so it takes longer than later boots.

A health check then runs for at most 90 s. A healthy boot is marked good, and the board keeps this slot.

## 3. Log in

```mermaid
flowchart LR
    Boot[Board booted] --> Way{How to reach it}
    Way --> Eth[Ethernet: a DHCP address]
    Way --> USB[USB: IPv6 link-local, Linux PC]
    Way --> Serial[Serial console]
    Eth --> SSH[ssh as root]
    USB --> SSH
    Serial --> Pw[Change the password]
    SSH --> Pw
    Pw --> Check[Check build and slot]
```

*Three ways in. The serial console needs no network at all.*

The login is `root`, password `root`. Change it at once (step 4). Pick the way that fits your bench:

| Your bench | Way in |
|---|---|
| Ethernet on a network with a DHCP server, such as a home router | Ethernet |
| Linux PC, any network or none | USB |
| Windows PC and no DHCP server, for example a direct cable to the peer | an SK: its serial console; a PB2: a network with DHCP for that time, or the serial console once its boot is good |

**Ethernet.** The board asks for an address by DHCP on `eth0`. Find the new address in your router's list of DHCP clients, then on the **PC**:

```sh
ssh root@ETH0_ADDRESS
```

Check and accept the host key on the first connection. Windows 10 and 11 include this `ssh` command in PowerShell as the optional feature "OpenSSH Client".

**USB, on a Linux PC.** The USB link has an IPv6 link-local address and no IPv4 address. [Linux PC: log in over USB](../linux-hosts.md#log-in-over-usb) finds the board's address without installing anything.

**USB, on a Windows PC.** No USB login route is documented for Windows yet. Use Ethernet or the serial console.

**Serial console.** Both boards use 115200 baud, 8 data bits, no parity, 1 stop bit (115200 8N1).

| Board | Board side | PC side |
|---|---|---|
| PB2 | `ttyS3`: P1.30 is the board's TX, P1.32 its RX | a 3.3 V USB-serial adapter, wired as in [step 1](#the-serial-adapter-optional) |
| SK | `ttyS2`, the SoC's UART0, on J15 | the first of the four serial ports the J15 cable adds |

On Linux, open the port with a terminal program such as picocom:

```sh
picocom -b 115200 /dev/ttyUSB0
```

On Windows, use a terminal program such as PuTTY on that COM port at 115200. The port numbers vary from PC to PC.

> **To be verified on hardware:** the port name the SK console gets on Linux and Windows.

### A shortcut for later

Later guides use `ssh bosphorus`. Save the board's address once in the file `.ssh/config` in your home folder, on Linux and Windows alike:

```text
Host bosphorus
    HostName ETH0_ADDRESS
    User root
```

Over USB, put the USB address in place of `ETH0_ADDRESS`, and write its `%` as `%%` in this file.

With no network at all, use the serial console to log in: on a PB2 only as [the serial adapter part](#the-serial-adapter-optional) allows.

To copy files to the board, connect its Ethernet to a private network with DHCP for that time.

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
ip -br link show eth0
```

| Command | Healthy result |
|---|---|
| `os-release` | `VERSION_ID` is the release you flashed; `BUILD_ID` adds its commit |
| `/run/bootgood` | `good`. The file appears when the health check ends, at most 90 s after it starts |
| `rauc status` | two root slots, one booted and marked good |
| `df -h /data` | much larger than the 256 MiB it shipped with |
| `.growrootfs.done` | the file exists: `/data` has grown |
| `ip -br link show eth0` | `UP` with `LOWER_UP`: the Ethernet cable has a link |

`unhealthy` names its reason in `/run/bootgood.why`. Go to [Recover](recover.md) or [Help](help.md) with that line.

## Next

Set up the PC: [Windows PC](../windows-hosts.md) or [Linux PC](../linux-hosts.md).
