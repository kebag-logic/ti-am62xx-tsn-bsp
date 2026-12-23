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

Before you switch, make sure you can reach the board if the gadget fails. A gadget that fails at boot keeps the Ethernet port down too: Ethernet is no fallback.

The dependable ways back are the [serial console](../entry/first-boot.md#1-connect-the-board), or the [card repair](../medium/settings.md#fix-a-file-from-another-pc) on a Linux PC. Have one ready.

## Select RNDIS

```mermaid
flowchart TD
    Ready[Console or card repair ready] --> Set[net_set rndis]
    Set --> Boot[Reboot]
    Boot --> Check{status shows rndis.usb0?}
    Check -->|yes| Win[Windows binds Remote NDIS] --> Audio[Check the sound]
    Check -->|no USB, no Ethernet| Fix["Console: net_undo<br/>Card: data_remove or data_restore"]
    Fix --> Boot
```

*The switch, and the way back when the gadget does not come up.*

The selection lives in `/data/etc/avb/usb-net.env`; the gadget reads it once per boot, in [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh).

On the **board**, logged in over Ethernet or the console, paste this block once. It defines two commands and runs nothing yet:

```sh
net_set() {  # net_set FUNCTION: rndis or ncm in usb-net.env; the earlier state is kept once
  local f=/data/etc/avb/usb-net.env
  case $1 in rndis|ncm) ;; *) echo "STOP: use rndis or ncm"; return 1 ;; esac
  if [ ! -e "$f.orig" ] && [ ! -e "$f.none" ]; then
    if [ -e "$f" ]; then cp -p "$f" "$f.orig"; else : > "$f.none"; fi || { echo "STOP: cannot save the earlier state"; return 1; }
  fi
  printf 'TDM8_NET_FUNCTION=%s\n' "$1" > "$f.new" &&
    [ "$(sh -euc '. "$1"; printf %s "$TDM8_NET_FUNCTION"' sh "$f.new")" = "$1" ] && mv "$f.new" "$f" ||
    { rm -f "$f.new"; echo "STOP: cannot write $f; nothing changed"; return 1; }
  echo "SET OK: TDM8_NET_FUNCTION=$1; reboot to apply"
}
net_undo() {  # net_undo: usb-net.env back as it was before the first net_set
  local f=/data/etc/avb/usb-net.env
  if [ -e "$f.none" ]; then
    rm -f "$f" && rm -f "$f.none" || { echo "STOP: cannot remove $f"; return 1; }
  elif [ -e "$f.orig" ]; then
    cp -p "$f.orig" "$f" && cmp -s "$f.orig" "$f" && rm -f "$f.orig" || { echo "STOP: the restore failed"; return 1; }
  else
    echo "STOP: no earlier state saved, nothing to undo"; return 1
  fi
  echo "UNDO OK: reboot, then check the function"
}
```

Then select RNDIS, and reboot only after `SET OK`:

```sh
net_set rndis && reboot
```

After the reboot, check the live function on the **board**:

```sh
tdm8-uac2.sh status | grep 'functions:'
```

It must list `rndis.usb0` and `uac2.0`, and no `ncm.usb0`. On the PC, the network adapter changes; [Windows PC](../windows-hosts.md#no-ncm-driver-switch-to-rndis) shows how to pick it.

Back to NCM, the default, with the commands defined again after a login:

```sh
net_undo && reboot
```

`net_undo` removes the file if there was none before, or puts the earlier one back. After the reboot the same check must list `ncm.usb0` and `uac2.0`.

### When the gadget does not come up

An empty value, or any value other than `ecm`, `ncm` or `rndis`, stops the whole gadget at boot, audio included. The console shows `unsupported TDM8_NET_FUNCTION`, and Ethernet stays down too.

On the console, define the two commands again and run `net_undo && reboot`. Without a console, take the card to a Linux PC and use the [card repair](../medium/settings.md#fix-a-file-from-another-pc).

On the card, `data_remove etc/avb/usb-net.env` goes back to NCM. `data_restore etc/avb/usb-net.env` puts back an earlier file that `net_set` saved.

Then check the function as above, and the sound.

### Why a file of its own

Use `usb-net.env`, never `local.env`. Both slots read `local.env`, and an image from before RNDIS refuses the value: after a fallback to it, the board would have no USB gadget, audio included.

An image from before RNDIS never reads `usb-net.env`, so a fallback to it keeps NCM and its gadget.

Never select `ecm` on this board: ECM has no cap, no priority bands and no Microsoft OS descriptors. `net_set` takes only `rndis` and `ncm`.

`TDM8_NCM_BULK_MBPS` in `local.env`, 1 to 50, sets the cap for either function ([Settings files](../medium/settings.md)).

## Confirm audio

The USB network and the USB sound card share one gadget. After every switch, and after the undo, check the sound both ways as [First sound](../entry/first-sound.md) does.

On Windows, Device Manager should show the adapter under Network adapters, with no warning sign: Remote NDIS Compatible Device with RNDIS, UsbNcm Host Device with NCM. Localized names may differ.

> **To be verified on hardware:** the Windows 10 steps of this switch, on a Windows 10 PC without UsbNcm ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

The full Windows check, the host test and the driver details are on [the qualification page](../developer/usb-rndis-qualification.md).

## What changes and what stays

This section moved to [the qualification page](../developer/usb-rndis-qualification.md#what-changes-and-what-stays).

## Host test

This section moved to [the qualification page](../developer/usb-rndis-qualification.md#host-test).

## Windows 10 and 11 manual check

This section moved to [the qualification page](../developer/usb-rndis-qualification.md#windows-10-and-11-manual-check).
