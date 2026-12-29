# USB network

**Level: Medium**

The board's USB cable carries sound and a small network link, `usb0`. This page explains the link's addresses, an optional IPv4 address and the choice of USB network function.

## How it works

```mermaid
flowchart LR
    PC[PC USB interface] <-->|"IPv6 link-local,<br/>or IPv4 if set"| USB[board usb0]
    USB --> SSH[SSH on the board]
    USB <-->|filtered copies| Relay[Control relay] <--> LAN[Ethernet network]
    Kit[Linux host kit] -->|IPv4 off, IPv6 link-local| PC
```

*One cable: the board answers on `usb0`, and the relay copies control frames between the PC and the Ethernet network.*

`usb0` comes up with an IPv6 link-local address only, and the board serves no DHCP. A link-local address is valid on one cable and needs no server ([glossary](../glossary.md#usb-and-the-pc)).

A link-local address needs the PC's interface name after a `%`, as in `fe80::...%bosphorus`. [Linux PC](../linux-hosts.md#the-boards-address) shows how the address is built.

The relay copies AVDECC control, and also IPv4, ARP and IPv6, between the PC and the board's Ethernet. It never routes.

Each direction is limited to 1000 frames/s and 2 Mbit/s ([USB control bridge](../control-relay.md)).

So DHCP offers and router advertisements from the Ethernet network can reach the PC over USB. The [Linux host kit](../linux-hosts.md#make-the-link-permanent-the-host-kit) makes Linux ignore them.

`usb0` is capped at 50 Mbit/s each way (`TDM8_NCM_BULK_MBPS`). A large file copy over USB is slow by design.

## Optional IPv4 on usb0

The board can also take a fixed IPv4 address on `usb0`, for a PC that cannot use IPv6 link-local.

Pick a private subnet that no other network of the PC or the board uses.

First note what `usb0` has now, on the **board**: `ip -br addr show usb0`. The undo must give that back.

Then set the address in `local.env` with its prefix length, using `env_set` from [Settings files](settings.md#change-one-value). Reboot only after `SET OK`. Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_set TDM8_USB0_IP=USB0_ADDRESS/PREFIX && reboot
```

Use digits, dots and one `/`. A character outside letters, digits and `_ . / : + -` stops Ethernet and the AVB stack at the next boot, in both slots ([Owner provisioning](../owner-provisioning.md#identity)); `env_set` refuses it.

A value made of those characters that `ip` still cannot take is ignored: `usb0` then keeps only IPv6. Check after the reboot, on the **board**:

```sh
ip -br addr show usb0
```

On the **PC**, give the USB interface a fixed address in the same subnet, with no gateway.

Do not let the PC take DHCP on that interface: the relay would pass the Ethernet network's offers to it.

The Linux host kit's profile turns IPv4 off on the USB link. With the kit, keep IPv6; use IPv4 only on a PC without it.

## The USB network function

The function is how the link presents itself to the PC. NCM, the default, works on Linux, macOS and Windows 11; on Windows 10 it is not promised ([Windows PC](../windows-hosts.md)).

RNDIS is the fallback for a Windows PC whose NCM adapter does not work. It goes in `/data/etc/avb/usb-net.env`, never in `local.env`: [USB network on Windows: RNDIS](../integrator/usb-rndis.md).

## What can break

The USB network shares its cable with the sound card. A change that stops the USB gadget, such as a wrong `TDM8_NET_FUNCTION`, stops USB audio too.

A gadget that fails at boot also keeps the Ethernet port down. So a wrong `local.env` or `usb-net.env` can take every network away.

Plan an SK's serial console or the [card repair](settings.md#fix-a-file-from-another-pc) first. A PB2 has only the card ([No network left](settings.md#no-network-left)).

An IPv4 subnet that overlaps the PC's other networks sends the PC's traffic the wrong way. Keep the USB subnet unique.

Retest after each change: log in over the new address, then play and record as [First sound](../entry/first-sound.md) does. The audio must still work after you undo, too.

Once the retests pass and you keep the address, run `env_keep` ([Keep a change](settings.md#keep-a-change)).

## Undo

On the **board**. A new login has none of the commands: paste the block of [Change one value](settings.md#change-one-value) again first. Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_undo && reboot
```

On the **PC**, remove only the fixed address you gave the USB interface. Leave the Linux host kit installed: it never used that address.

Then check that `ip -br addr show usb0` shows what you noted before the change, and that sound plays both ways.
