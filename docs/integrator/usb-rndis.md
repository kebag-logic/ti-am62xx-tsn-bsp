# USB network on Windows: RNDIS

**Level: Medium**

The board's USB network link, usb0, is NCM by default. Windows takes NCM with Microsoft's in-box UsbNcm driver, Linux and macOS with their own.

RNDIS is the fallback for a Windows 10 or 11 host whose NCM adapter does not work. The owner selects it on the board; the host installs nothing.

## When to use it

| PC | USB network function |
|---|---|
| Linux, macOS, or Windows with a working NCM adapter | keep NCM, the default |
| Windows 10 or 11 whose driver store has no UsbNcm, or whose NCM adapter stays under Other devices without a driver | select RNDIS |
| Mac | never RNDIS: macOS has no RNDIS driver, so the Mac loses the USB network; its USB audio still works |
| Linux with RNDIS selected | works with the `rndis_host` driver, where its distribution builds it |

The setting changes the USB network function only. `usb0` keeps its name, addresses, cap, priority bands and control bridge. [The qualification page](../developer/usb-rndis-qualification.md#what-changes-and-what-stays) lists every difference.

Keep a second way in before you switch: Ethernet or the [serial console](../entry/first-boot.md#1-connect-the-board). The switch takes the USB network away until the PC binds the new driver.

## Select RNDIS

Write the selection to `/data/etc/avb/usb-net.env` and reboot. The gadget is built once per boot, from [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh).

```sh
ssh TARGET
echo TDM8_NET_FUNCTION=rndis > /data/etc/avb/usb-net.env
reboot
```

Back to NCM: remove the file and reboot.

```sh
ssh TARGET
rm /data/etc/avb/usb-net.env
reboot
```

Use that file, never `local.env`. Both slots read `local.env`, and an image from before RNDIS refuses the value: after a fallback to it, the board would have no USB gadget, audio included.

An image from before RNDIS never reads `usb-net.env`, so a fallback to it keeps NCM and its gadget.

Check the spelling. An empty value, or any value other than `ecm`, `ncm` or `rndis`, stops the whole gadget at boot, audio included. The serial console shows `unsupported TDM8_NET_FUNCTION`.

Reach the board over Ethernet to correct it. There, `/run/rcS.failures` names the gadget script that failed, and this shows the value it read:

```sh
sh -c '. /data/etc/avb/usb-net.env; echo "[$TDM8_NET_FUNCTION]"'
```

Never select `ecm` on this board: ECM has no cap, no priority bands and no Microsoft OS descriptors.

`TDM8_NCM_BULK_MBPS` in `local.env`, 1 to 50, sets the cap for either function. [Owner provisioning](../owner-provisioning.md) describes `local.env`.

## Confirm audio

The USB network and the USB sound card share one gadget. After every switch, and after the undo, check the sound both ways as [First sound](../entry/first-sound.md) does.

On Windows, Device Manager should show the adapter under Network adapters, with no warning sign: Remote NDIS Compatible Device with RNDIS, UsbNcm Host Device with NCM. Localized names may differ.

> **To be verified on hardware:** the Windows 10 steps of this switch, on a Windows 10 PC without UsbNcm ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

The full Windows check, the host test and the driver details are on [the qualification page](../developer/usb-rndis-qualification.md).
