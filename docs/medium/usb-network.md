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

On the **board**, set it in `local.env` with its prefix length, then reboot:

```sh
cp /data/etc/avb/local.env /data/etc/avb/local.env.before
echo 'TDM8_USB0_IP=USB0_ADDRESS/PREFIX' >> /data/etc/avb/local.env
reboot
```

On the **PC**, give the USB interface a fixed address in the same subnet, with no gateway.

Do not let the PC take DHCP on that interface: the relay would pass the Ethernet network's offers to it.

The Linux host kit's profile turns IPv4 off on the USB link. With the kit, keep IPv6; use IPv4 only on a PC without it.

A value `ip` cannot take is ignored: `usb0` keeps only IPv6. Check after the reboot, on the **board**:

```sh
ip -br addr show usb0
```

## The USB network function

The function is how the link presents itself to the PC. NCM is the default and works on Linux, macOS and Windows 10 or 11 with Microsoft's UsbNcm driver.

RNDIS is the fallback for a Windows PC whose NCM adapter does not work. It goes in `/data/etc/avb/usb-net.env`, never in `local.env`: [USB network on Windows: RNDIS](../integrator/usb-rndis.md).

## What can break

The USB network shares its cable with the sound card. A change that stops the USB gadget, such as a wrong `TDM8_NET_FUNCTION`, stops USB audio too.

An IPv4 subnet that overlaps the PC's other networks sends the PC's traffic the wrong way. Keep the USB subnet unique.

Keep Ethernet or the [serial console](../entry/first-boot.md#1-connect-the-board) as a second way in before you change the USB side.

Retest after each change: log in over the new address, then play and record as [First sound](../entry/first-sound.md) does. The audio must still work after you undo, too.

## Undo

On the **board**, put the saved `local.env` back and reboot:

```sh
cp /data/etc/avb/local.env.before /data/etc/avb/local.env
reboot
```

On the **PC**, remove the fixed address from the USB interface. On Linux, `sudo host/linux/install.sh --uninstall` removes the host kit.

Then check that `usb0` has its IPv6 link-local address again, and that sound plays both ways.
