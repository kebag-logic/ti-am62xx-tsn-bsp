# Linux PC

**Level: Entry**

The board shows up on Linux as two USB devices: a sound card and a network link. Check both now, then make the network link permanent with the host kit.

```mermaid
flowchart LR
    USB[One USB cable] --> Sound[Sound card: ALSA playback and capture]
    USB --> Net[Network link: cdc_ncm]
    Net --> Kit{Host kit installed}
    Kit -->|Yes| Stable[Interface bosphorus, IPv6 link-local, stable]
    Kit -->|No| Drop[Link-local address can vanish after minutes]
    Stable --> App[Controller and ssh]
```

*Sound needs no setup. The network link needs the kit to stay up.*

## Check the USB link now

Plug in the board and wait for it to boot. On the **PC**:

```sh
lsusb -d 1d6b:0104
aplay -l
arecord -l
cat /proc/asound/card*/stream0
```

`lsusb` prints one line for the board. `aplay -l` and `arecord -l` each list one card from it. The bridge's `stream0` shows 32 channels at 48000 Hz, both ways.

Then list the network interfaces. A new one appears when the board is plugged in, driven by `cdc_ncm`.

```sh
ip -br link
```

> **To be verified on hardware:** the ALSA card name the bridge gets, and a tested Linux audio application for channels 1 and 2 of 32.

## Log in over USB

The USB link has no IPv4 address. The board answers on its IPv6 link-local address, which `check.sh` from this repository finds without installing anything.

Without a checkout, download the release's "Source code" archive from [Releases](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases) and unpack it.

Do not unplug a PB2 to restart it: its USB cable is also its power. [Restart, do not unplug](#restart-do-not-unplug) gives the safe way.

Before the host kit is installed, `check.sh` notes that the interface is not named `bosphorus`. You can log in all the same.

In the unpacked folder, on the **PC**:

```sh
sh host/linux/check.sh --ping
```

It prints a line `board's address:  fe80::...%IFACE` and whether the ping got a reply. Use that whole address, with its `%` part, as `USB0_ADDRESS`:

```sh
ssh root@USB0_ADDRESS
```

Until the host kit below is installed, NetworkManager can remove the link-local address after a few minutes. Log in again after installing the kit if that happens.

## Give the board its date

The board has no battery clock and starts in 1970. Send it the computer's date, with the same address, and the log gets the right dates from then on:

```sh
curl -f -X PUT "http://[USB0_ADDRESS]:9102/clock/$(date +%s)"
```

No output means that it worked. The same line works on macOS, where the part after `%` is the interface's name there, such as `en5`.

If the board has a token file, add `-H "Authorization: Bearer TOKEN"`. An error 403 means that the computer's own date is wrong ([all answers](../milan-linux/board-clock/README.md#the-request)).

The audio and the network's time do not depend on this date.

## The controller on Linux

A controller lists the entities and connects their streams. Hive's [releases page](https://github.com/christophe-calmejane/Hive/releases) has installers for Windows and macOS only. On Linux, build Hive from source.

Hive's README lists the [build steps](https://github.com/christophe-calmejane/Hive#compilation): CMake, Qt 6, and its `gen_cmake.sh` script, then `cmake --build .`. The build makes a program file named `Hive`.

Hive sends raw Ethernet frames. Its README's [Linux runtime steps](https://github.com/christophe-calmejane/Hive#linux-runtime-specificities) give it that right once, with the path to your build:

```sh
sudo setcap cap_net_raw+ep path/to/Hive
```

Select the board's USB network interface in the controller, `bosphorus` once the kit below is installed. Then go on to [First sound](entry/first-sound.md).

> **To be verified on hardware:** a Hive build from source on Linux, its version, and the `setcap` step for it.

## Make the link permanent: the host kit

The board's USB network is CDC-NCM. Linux binds the in-box `cdc_ncm` driver.

Without the kit, NetworkManager treats the board like a wired port. It asks DHCP, gets no answer, and drops the link-local address after a few minutes (troubleshooting, cause 1).

The kit is in `host/linux/` of a checkout of this repository. It changes nothing on the board.

### The kit's files

| File | Installed as | Does |
|---|---|---|
| `70-bosphorus-usb.rules` | `/etc/udev/rules.d/` | names our gadget's interface "bosphorus"; sets `BOSPHORUS_USB=1`; tells NetworkManager its automatic profile is link-local only |
| `bosphorus-usb.nmconnection.in` | `/etc/NetworkManager/system-connections/` as `bosphorus-usb-<MAC>.nmconnection` (mode 0600) | one profile per enrolled board, tied to its MAC and the USB network drivers: IPv4 off, IPv6 link-local only, no DHCP, no router advertisements, never a default route |
| `70-bosphorus-usb.network` | `/etc/systemd/network/` | the same for systemd-networkd, for every device with `BOSPHORUS_USB=1`; installed only when NetworkManager is not running |
| `install.sh` | - | installs the above for the manager that runs; `--board`, `--enroll`, `--uninstall`, `--root DIR` for a package (profiles only with `--enroll`) |
| `check.sh` | - | read-only: lists each board, its interface, its address and the computer's state; `--list` for scripts |

Only a USB device with vendor `1d6b`, product `0104` and manufacturer `Kebag-Logic` matches. The rule sets `BOSPHORUS_USB=1` on it.

Profiles are tied to the verified board (by its MAC or `BOSPHORUS_USB`), never by name, so an interface merely named `bosphorus` is not configured. Other adapters keep their existing handling.

### Install

Run it from a checkout of this repository or the release's "Source code" archive, with the board plugged in. `install.sh` enrols every board plugged in at install time.

```sh
sudo host/linux/install.sh
```

A board plugged in later: run `sudo host/linux/install.sh --enroll`.

Enrolment warns when the computer changed the board's MAC (a cloned or random address): the profile follows the MAC it saw.

Until then, NetworkManager's automatic profile serves it, link-local only: IPv6 and also IPv4 (`169.254.x.x`). The enrolled profile gives IPv6 only.

Then restart the board as below. The interface comes back as `bosphorus`.

### Restart, do not unplug

Stop playback first: the restart stops sound.

On the **board**, over SSH or on the SK's J15 console, then on the **PC**. On a PB2, no TX or pulled-up RX may be on the header ([why](entry/first-boot.md#the-serial-adapter-optional)):

```sh
reboot
```

```sh
host/linux/check.sh --ping
```

`check.sh` prints the new interface name and the board's address. Put that name after the `%` in your ssh alias, as `%%bosphorus`, then log in again.

To take the board away, run `poweroff` on the board first and wait a few seconds before you unplug it.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before `poweroff`.

Keep ground connected until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)).

Several boards: the generic name fits one board; a second board keeps its kernel name. Each `--board` line takes that board's own serial, which `check.sh` prints:

```sh
sudo host/linux/install.sh --board bosphorus-a USB_SERIAL
sudo host/linux/install.sh --board bosphorus-b USB_SERIAL
```

Names are `bosphorus-` plus 1 to 5 lowercase letters or digits. Restart the board after naming it, as above. `USB_SERIAL` is a placeholder; see [README placeholders](README.md#placeholders).

Remove: `sudo host/linux/install.sh --uninstall`

It removes only the profiles enrolment wrote, recognised by file name and uuid. Hand-made profiles stay, even with a similar name.

### Which profile is active

NetworkManager picks one profile per device. Check which one:

```sh
nmcli -f name,device,autoconnect-priority connection show
nmcli -g general.connection device show bosphorus
```

Competing older hand-made profiles for the same board, bound to its MAC or name, should be deleted or given lower priority.

On systemd-networkd, `networkctl status bosphorus` shows the `.network` file in use; an earlier-sorting file for the same device wins.

## The board's address

The board's USB MAC ends in `:00`, the computer's in `:01`. Both come from the SoC's identifier and survive updates.

Each link-local address is built from its MAC: `fe80::xxxx:xxff:fexx:xx00` for the board, `fe80::xxxx:xxff:fexx:xx01` for the computer. `check.sh` works the board's out from this default pair; an owner can set other MACs.

To confirm it, run `ip -6 neigh show dev bosphorus` after a ping, or `ip -6 addr show dev usb0` on the board.

Only the board's `usb0` address answers over USB. Its `eth0` link-local address also shows on the USB link, as the relay copies `eth0` traffic, but never answers there.

A link-local address needs the interface:

```sh
ping -6 fe80::xxxx:xxff:fexx:xx00%bosphorus
```

No IPv4 unless the owner sets one (see [owner provisioning](owner-provisioning.md)). No mDNS name: the board runs no responder.

## An ssh alias

```text
Host bosphorus
    HostName fe80::xxxx:xxff:fexx:xx00%%bosphorus
    User root
```

`ssh_config` expands % tokens, so the zone separator is written `%%`. Then `ssh bosphorus` needs no address.

## Troubleshooting

When ping fails, check these causes in this order. The commands use the name `bosphorus`; use the name `check.sh` prints, such as `bosphorus-a` or a kernel name.

### 1. NetworkManager removed the link-local address

Without the kit, NetworkManager asks DHCP, gets no answer, and removes every address, including the IPv6 link-local.

Observed on a test computer (NetworkManager 1.58): it retried four times in about three minutes, then waited five minutes. Ping worked, then failed, repeatedly.

Errors "Network is unreachable" or "Cannot assign requested address" point here; silent timeouts do not.

Confirm (at a moment ping fails):

```sh
ip -6 addr show dev bosphorus
nmcli device status
journalctl -u NetworkManager -b | grep -E 'bosphorus|ip-config-unavailable'
```

No `fe80::` address on the interface means this cause. Fix: the kit. The fixes are host-side; a 10-minute idle ping and reconnect measurements on boards are still pending.

### 2. A new interface after each board reboot

Every board reboot, update included, removes the computer's interface and makes a new one. Manual settings are lost.

Without the kit, the name follows the USB port and can change. A ping started before keeps the old interface: start a fresh one.

Confirm:

```sh
ip -br link
udevadm info /sys/class/net/bosphorus
```

Run both before and after a board reboot; `ID_NET_NAME` in the output shows the port-derived name.

### 3. The address pinged is the board's eth0 address

The neighbour entry for the `eth0` address shows `FAILED`. Use the address `check.sh` prints.

Confirm:

```sh
ip -6 neigh show dev bosphorus
```

### 4. Settings from the Ethernet network through the relay

Router advertisements and DHCP from the board's Ethernet network reach the computer through the [control relay](control-relay.md).

Without the kit, the computer can take an address and a default route over USB.

Confirm:

```sh
ip -6 route show dev bosphorus
ip -4 addr show dev bosphorus
```

### 5. Address still tentative, duplicate, or no neighbour answer

The address may stay `tentative` or `dadfailed`; the neighbour may stay `INCOMPLETE` or `FAILED`.

Confirm:

```sh
ip -6 addr show dev bosphorus
ip -6 neigh show dev bosphorus
```

### 6. Heavy USB traffic

Ping shares the USB link's second band with file copies. Under load it can be late or lost, and recovers when the load ends.

Confirm, on the board:

```sh
tc -s qdisc show dev usb0
```

### 7. The board side

On the board, read-only:

```sh
cat /sys/class/net/usb0/ifindex
ip -6 addr show dev usb0
grep control-relay /var/log/messages
```

After the board's `usb0` dropped or was made again, expect a line `usb0 back (...): the relay attached to it again`. Without such a drop there is none.

### 8. The board vanished from USB after a reset of the port

A computer resets the port when a program asks for it, or when a device does not answer.

The board can then lose the computer: sound, network and controls are all gone ([#341](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/341)).

The board notices this within 0.3 s, disconnects and connects again. The computer then finds it anew. Look for it on the board:

```sh
dmesg | grep 'erratic errors'
```

If USB stays away, do the same by hand, over Ethernet:

```sh
for step in disconnect connect; do echo $step > /sys/class/udc/*/soft_connect; done
```

## Board telemetry

With the board's diagnostics switch on, its telemetry shows in Grafana on this PC. See [Board telemetry on the USB host](../host/telemetry/README.md).

The launcher needs the host kit above, and Linux 5.7 or later.

## Other computers

Windows 10 and 11: see [Windows PC](windows-hosts.md).
