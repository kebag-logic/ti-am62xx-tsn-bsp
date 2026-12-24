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

The dependable ways back are an SK's serial console, or the [card repair](../medium/settings.md#fix-a-file-from-another-pc) on a Linux PC. Have one ready.

A PB2 has only the card: [No network left](../medium/settings.md#no-network-left) says why.

## Select RNDIS

```mermaid
flowchart TD
    Ready[SK console or card repair ready] --> Set[net_set rndis]
    Set --> Boot[Reboot]
    Boot --> Check{status shows rndis.usb0?}
    Check -->|yes| Win[Windows binds Remote NDIS] --> Audio[Check the sound]
    Check -->|no USB, no Ethernet| Fix["SK console: net_undo<br/>PB2 or SK: card, data_undo"]
    Fix --> Boot
```

*The switch, and the way back when the gadget does not come up.*

The selection lives in `/data/etc/avb/usb-net.env`; the gadget reads it once per boot, in [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh).

On the **board**, logged in over Ethernet or an SK's console, first paste the commands of [Change one value](../medium/settings.md#change-one-value).

Then paste this block. It defines three more commands and runs nothing yet:

```sh
net_set() {  # net_set FUNCTION: rndis or ncm in usb-net.env; the earlier state is kept once
  local f=/data/etc/avb/usb-net.env t
  case $1 in rndis|ncm) ;; *) echo "STOP: use rndis or ncm"; return 1 ;; esac
  command -v file_save >/dev/null || { echo "STOP: paste the Settings commands first"; return 1; }
  file_save "$f" || { echo "STOP: cannot save the earlier state; nothing changed"; return 1; }
  t=$(mktemp "$f.XXXXXX") || { echo "STOP: cannot make a temporary file; nothing changed"; return 1; }
  printf 'TDM8_NET_FUNCTION=%s\n' "$1" > "$t" &&
    [ "$(sh -euc '. "$1"; printf %s "$TDM8_NET_FUNCTION"' sh "$t")" = "$1" ] && mv -f "$t" "$f" ||
    { rm -f "$t"; echo "STOP: cannot write $f; nothing changed"; return 1; }
  echo "SET OK: TDM8_NET_FUNCTION=$1; reboot to apply"
}
net_undo() {  # net_undo: usb-net.env back as it was before the first net_set
  local f=/data/etc/avb/usb-net.env
  [ -e "$f.orig" ] || [ -e "$f.none" ] || { echo "STOP: no earlier state saved, nothing to undo"; return 1; }
  file_undo "$f" || { echo "STOP: the restore failed; $f is as it was"; return 1; }
  echo "UNDO OK: reboot, then check the function"
}
net_keep() {  # net_keep: keep usb-net.env as it is; the next net_set saves a new state
  file_keep /data/etc/avb/usb-net.env && echo "KEPT: the next net_set saves the state it finds"
}
```

Then select RNDIS, and reboot only after `SET OK`. On a PB2 logged in over Ethernet, no TX or pulled-up RX may be on the header ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
net_set rndis && reboot
```

After the reboot, check the live function on the **board**:

```sh
tdm8-uac2.sh status | grep 'functions:'
```

It must list `rndis.usb0` and `uac2.0`, and no `ncm.usb0`. On the PC, the network adapter changes; [Windows PC](../windows-hosts.md#no-ncm-driver-switch-to-rndis) shows how to pick it.

To keep RNDIS once Windows and the sound pass, run `net_keep`.

Back to NCM, the default, after a new login: paste the [Settings commands](../medium/settings.md#change-one-value) and the block above again.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before applying or undoing the change.

Keep ground connected until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)). Then:

```sh
net_undo && reboot
```

`net_undo` removes the file if there was none before, or puts the earlier one back. After the reboot the same check must list `ncm.usb0` and `uac2.0`.

### When the gadget does not come up

An empty value, or any value other than `ecm`, `ncm` or `rndis`, stops the whole gadget at boot, audio included. The console shows `unsupported TDM8_NET_FUNCTION`, and Ethernet stays down too.

On an SK's console, paste both blocks again and run `net_undo && reboot`. On a PB2, or without a console, take the card to a Linux PC: [No network left](../medium/settings.md#no-network-left).

On the card, `data_undo etc/avb/usb-net.env` of the [card repair](../medium/settings.md#fix-a-file-from-another-pc) puts back the state `net_set` found: no file, or the earlier one.

Then check the function as above, and the sound.

### Why a file of its own

Use `usb-net.env`, never `local.env`. Both slots read `local.env`, and an image from before RNDIS refuses the value: after a fallback to it, the board would have no USB gadget, audio included.

An image from before RNDIS never reads `usb-net.env`, so a fallback to it keeps NCM and its gadget.

Never select `ecm` on this board: ECM has no cap, no priority bands and no Microsoft OS descriptors. `net_set` takes only `rndis` and `ncm`.

`TDM8_NCM_BULK_MBPS` in `local.env`, 1 to 50, sets the cap for either function ([Settings files](../medium/settings.md)). `TDM8_NCM_SUBMIT_CPU` sets the CPU of usb0's submit thread for either function too.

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
