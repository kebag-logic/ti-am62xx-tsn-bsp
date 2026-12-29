# Windows PC

**Level: Entry**

The board shows up on Windows as two separate USB devices: a sound card and a network adapter. You check each one, then install the controller program.

```mermaid
flowchart LR
    USB[One USB cable] --> Sound[Sound card: playback and recording]
    USB --> NCM{Network adapter}
    NCM -->|Works| App[Controller program]
    NCM -->|No driver on Windows 10| Access[Log in over Ethernet, or an SK's console]
    Access --> RNDIS[Switch the board to RNDIS, reboot it]
    RNDIS --> Check[Find the Remote NDIS adapter] --> App
```

*Sound works without the network adapter. The controller needs the adapter.*

| Function | Windows driver | Windows 10 | Windows 11 |
|---|---|---|---|
| Sound card, **UAC2** | in-box USB Audio 2.0 driver | from version 1703 | yes |
| Network adapter, **NCM** | in-box UsbNcm driver | not promised | yes |
| Controller packet access | Npcap, installed by you | needed | needed |

Words in **bold** are in the [glossary](glossary.md). Nothing else needs a driver.

## 1. Check the sound card

Plug in the board and wait for it to boot. Open **Settings → System → Sound**.

You should find a playback device and a recording device from the bridge. The board names its playback stream `AVB Out` and its recording stream `AVB In`; the product name is `Kebag-logic - Bosphorus bridge`.

Each device has 32 channels at 48 kHz, 32-bit. Applications reach it through **WASAPI**; there is no ASIO driver.

Windows mixes sound for ordinary programs in "shared mode". Microsoft's [USB Audio 2.0 driver page](https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/usb-2-0-audio-drivers) says it supports no more than 8 channels.

For 32 channels, use a program that opens the device in WASAPI **exclusive mode**.

The program needs WASAPI exclusive mode for playback and recording, at 32 channels and 48 kHz.

It must let you pick output channels 1 and 2, play a quiet test tone and show a level meter.

> **To be verified on hardware:** a named Windows program that meets these needs, the device names Windows 10 and 11 show, and the 32-channel device in shared mode.

## 2. Check the network adapter

Open **Device Manager → Network adapters**. The board's adapter normally shows as "UsbNcm Host Device".

Adapter names can change. To be sure which entry is the board, open its **Properties → Details → Hardware Ids**: it shows `VID_1D6B&PID_0104`.

Do not unplug the PB2 to find it: its USB cable is also its power. To compare the list without the board, shut it down first with `poweroff`.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before `poweroff`.

Keep ground connected until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)).

On a PB2 cabled directly to a peer, with only a serial login, first put its Ethernet back on a network with DHCP and log in over SSH.

A device under **Other devices** without a driver may mean old cached descriptors: see [cached descriptors](#cached-descriptors). If Windows 10 has no UsbNcm driver at all, use RNDIS below.

### No NCM driver: switch to RNDIS

RNDIS is an older USB network function that Windows 10 also has. You switch the board to it over a link that is not USB.

First log in over Ethernet, or on the SK's J15 console ([First boot](entry/first-boot.md#3-log-in)). On a PB2, use Ethernet: the switch reboots the board ([why](entry/first-boot.md#the-serial-adapter-optional)).

Then follow [USB network on Windows: RNDIS](integrator/usb-rndis.md#select-rndis) to select it and, later, to undo it.

The switch reboots the board, which stops sound: stop playback first. After the reboot, find the new "Remote NDIS" adapter as above, and select it in the controller.

## 3. Install the controller

A controller, such as Hive, lists the entities on the network and connects their streams. It needs **Npcap** to send and receive AVDECC frames.

Install Npcap from [npcap.com](https://npcap.com/#download) first. Then install Hive from its [releases page](https://github.com/christophe-calmejane/Hive/releases), which has Windows and macOS installers.

In Hive, select the board's USB network adapter as the interface.

The controller then lists the bridge as `Kebag-logic - Bosphorus bridge`, even with Ethernet unplugged. Other entities appear only once the board's Ethernet is connected.

> **To be verified on hardware:** a tested Hive version on Windows 10 and 11, and whether Npcap's "WinPcap API-compatible mode" option is needed.

Go on to [First sound](entry/first-sound.md).

## Give the board its date

The board has no battery clock and starts in 1970. In PowerShell, these lines work out the board's address from its USB adapter and send it the PC's date:

```powershell
$a = Get-NetAdapter | Where-Object PnPDeviceID -like '*VID_1D6B&PID_0104*'
$m = $a.MacAddress -split '-'
$b = 'fe80::{0:x2}{1}:{2}ff:fe{3}:{4}00' -f ([Convert]::ToInt32($m[0], 16) -bxor 2), $m[1], $m[2], $m[3], $m[4]
curl.exe -f -X PUT "http://[$b%$($a.ifIndex)]:9102/clock/$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
```

No output means that it worked. An error 403 means that the PC's own date is wrong ([all answers](../milan-linux/board-clock/README.md#the-request)).

The lines are for one board at a time, with its default USB addresses.

The audio and the network's time do not depend on this date.

> **To be verified on hardware:** these lines on Windows 10 and 11.

## What crosses the USB network link

AVDECC control crosses between the PC and the board's Ethernet. IPv4, ARP and IPv6 frames are copied too, within a budget: the PC can get addresses from that network.

Each direction allows 1,000 frames/s and 2 Mbit/s, half of it kept for AVDECC. The whole USB network link is limited to 50 Mbit/s each way.

Clock (gPTP) packets and audio streams never cross; USB audio uses its own sound card function. The [USB control bridge](control-relay.md) page explains the filter.

## IP addresses

AVDECC needs no IP address. The USB link has an IPv6 link-local address and no IPv4 address by default.

For SSH, use Ethernet. An optional USB IPv4 address is set on the board in [owner provisioning](owner-provisioning.md).

## Cached descriptors

Windows may keep older descriptors for the same USB identifiers. The device then appears under "Other devices". Removing the cache entry makes Windows read the device afresh.

This is an advanced last resort: try the driver picked by hand, at the end of this section, first. A wrong registry edit can stop other USB devices.

| Step | Action |
|---|---|
| 1 | Shut the board down with `poweroff` over SSH or the SK's J15 console, then disconnect it. On a PB2, take TX and any pulled-up RX off first, and keep ground on until power is off. |
| 2 | In Device Manager, choose **View → Show hidden devices**, then uninstall the bridge's device; choose "delete the driver" if offered. |
| 3 | Export the matching registry key, as a backup. |
| 4 | As administrator, remove only `HKLM\SYSTEM\CurrentControlSet\Control\usbflags\<VID><PID><REV>`. |
| 5 | Reconnect the bridge. |

| Identifier | Value | Set by |
|---|---|---|
| VID | `1D6B` | [`tdm8-uac2.sh`](../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) |
| PID | `0104` | [`tdm8-uac2.sh`](../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) |
| Revision | follows the release: `4004` for 4.0.4, `4100` for 4.1.0 | `usb-bcd-device`, from `VERSION` ([Versioning](versioning.md#usb-device-revision)) |

Confirm the hardware IDs in the device's properties before you edit the key. Microsoft documents the [key format](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/usb-device-specific-registry-settings). To undo the edit, double-click the exported backup file.

Where Windows offers it, the driver can also be picked by hand:

```text
Update driver → Browse → Let me pick → Network adapters → Microsoft → UsbNcm Host Device
```

## References

Microsoft lists NCM among its [supported USB classes](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/supported-usb-classes) and documents its [USB Audio 2.0 driver](https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/usb-2-0-audio-drivers). [la_avdecc supports Npcap](https://github.com/L-Acoustics/avdecc/blob/dev/CHANGELOG-avdecc.md).

The gadget is built by [`tdm8-uac2.sh`](../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) from the [USB profile](../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env).
