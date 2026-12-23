# Settings files

**Level: Medium**

The board reads its settings from shell files at boot. This page shows which file wins, how to change one value safely and how to get back.

A slot is one of the card's two copies of the system ([glossary](../glossary.md#updates-and-boot)). `/data` is the partition both slots share; updates never touch it.

## How it works

```mermaid
flowchart LR
    subgraph Stack["AVB stack: /etc/avb/avb.env"]
        A1[slot defaults] --> A2["/run/avb/identity.env"] --> A3["/data/etc/avb/local.env"] --> A4[SK keys, on an SK]
    end
    subgraph Gadget["USB gadget: /etc/avb/uac2-milan.env"]
        B1[slot defaults] --> B2["/run/avb/identity.env"] --> B3["/data/etc/avb/local.env"] --> B4["/data/etc/avb/usb-net.env"] --> B5[SK keys, on an SK]
    end
```

*Each reader takes its files left to right, and a later value wins. The SK's own keys come last.*

Each slot has two default files. `/etc/avb/avb.env` sets the AVB stack, the programs that send and receive streams. `/etc/avb/uac2-milan.env` sets the USB gadget, the board's USB sound card and network link.

At its end, each default file reads two more files. First `/run/avb/identity.env`, which [provisioning](../owner-provisioning.md) writes at every boot. Then `/data/etc/avb/local.env`, the owner's file.

A value set in a later file replaces the earlier one. So a line in `local.env` beats the slot's default, in both slots.

The gadget file then reads `/data/etc/avb/usb-net.env`, which only selects the USB network function ([USB network](usb-network.md)).

The diagnostics switch has a file of its own, `/data/etc/avb/diag.env` ([Runtime diagnostics](../runtime-diagnostics.md)). The time and CPU-speed startup scripts read `local.env` themselves.

### The SK board

An SK card runs the same image as a PB2. At boot, `board-detect.sh` sees the SK in the device tree and mounts the SK's own files over the PB2's.

| File | What the SK changes |
|---|---|
| `/etc/avb/avb.env` | no identify button; adds `AVB_JACK_PCM`, `AVB_JACK_SETUP` for the headphone jack, and `UBOOT_ENV_MIGRATE=bootdelay:2:0`, at the end |
| `/etc/avb/uac2-milan.env` | adds `TDM8_CHANNEL_NAMES_EXTRA_INPUTS=2`, `TDM8_CHANNEL_NAMES_EXTRA_OUTPUTS=1`, the jack's channel names, at the end |
| `/etc/tdm8/tdm8.env` | the SK's TDM8 profile |
| `/etc/milan/entity.conf` and the milan daemons | the SK entity model, with the jack's clusters |
| `/etc/inittab` | the console on `ttyS2` |

The SK's added keys sit after the lines that read `local.env`, so on an SK they win over `local.env`. Every other value still takes the owner's setting.

The SK's files are in `/usr/share/board/sk-am62b`. `board-detect.sh --dry-run` prints the board it found and each file it mounts.

## Which file for what

| You want to set | File | Page |
|---|---|---|
| a stack or gadget value, such as `TDM8_REQ_NUMBER` | `local.env` | [Latency](latency.md) |
| the USB serial, the USB MACs, the journal file | `local.env` | [Owner provisioning](../owner-provisioning.md) |
| an IPv4 address on `usb0` | `local.env`, `TDM8_USB0_IP` | [USB network](usb-network.md) |
| NCM or RNDIS | `usb-net.env`, never `local.env` | [RNDIS](../integrator/usb-rndis.md) |
| time servers | `local.env`, `NTP_SERVERS` | below |
| the CPU speed | `local.env`, `PB2_CPU_KHZ` | below |
| diagnostics on or off | `diag.env`, with `avb-diag` | [Runtime diagnostics](../runtime-diagnostics.md) |

The slot's default files hold a comment above each value. Read it before you set the value, for example on the board: `grep -n -B 10 '^TDM8_REQ_NUMBER=' /etc/avb/uac2-milan.env`.

`NTP_SERVERS` lists time servers for the board's wall clock; empty, the default, runs no NTP. It never touches the network clock that streams use.

`PB2_CPU_KHZ` picks the fixed CPU speed in kHz, `1250000` by default, on both boards. Write plain digits, no quotes, such as `PB2_CPU_KHZ=1000000`: a quoted value is ignored.

A speed the kernel does not offer takes the highest one, and says so at boot.

## Change one value

Every startup script reads `local.env` as shell code. So check a change by running the file the way boot does, before it can count.

On the **board**, as root, paste this block once per login. It defines two commands and runs nothing yet:

```sh
env_set() {  # env_set NAME=VALUE: NAME='VALUE' in local.env, checked before it counts
  local f=/data/etc/avb/local.env t got
  case $1 in [A-Za-z_]*=*) set -- "${1%%=*}" "${1#*=}" ;; *) echo "STOP: write NAME=VALUE"; return 1 ;; esac
  [ -f "$f" ] || { echo "STOP: $f is missing"; return 1; }
  case $2 in *\'*) echo "STOP: the value has a quote"; return 1 ;; esac
  [ -f "$f.orig" ] || cp -p "$f" "$f.orig" || { echo "STOP: cannot save $f.orig"; return 1; }
  t=$(mktemp "$f.XXXXXX") || { echo "STOP: cannot make a temporary file"; return 1; }
  { grep -v "^$1=" "$f"; printf "%s='%s'\n" "$1" "$2"; } > "$t"
  got=$(sh -euc '. "$1"; eval "printf %s \"\${$2}\""' sh "$t" "$1") ||
    { rm -f "$t"; echo "STOP: the new file does not run; nothing changed"; return 1; }
  [ "$got" = "$2" ] || { rm -f "$t"; echo "STOP: $1 reads [$got]; nothing changed"; return 1; }
  cp -p "$f" "$f.prev" && mv "$t" "$f" || { rm -f "$t"; echo "STOP: cannot write $f"; return 1; }
  /usr/sbin/bridge-provision.sh identity ||
    { cp -p "$f.prev" "$f"; echo "STOP: the identity check refused it; $f is back as before"; return 1; }
  echo "SET OK: $1=$2; reboot to apply"
}
env_undo() {  # env_undo: local.env back as it was before the first env_set
  local f=/data/etc/avb/local.env
  [ -f "$f.orig" ] || { echo "STOP: no $f.orig, nothing to undo"; return 1; }
  cp -p "$f.orig" "$f" && cmp -s "$f.orig" "$f" || { echo "STOP: the restore failed; $f.orig is kept"; return 1; }
  rm -f "$f.orig" "$f.prev"
  echo "UNDO OK: reboot, then retest"
}
```

Then set the value. The example sets `TDM8_REQ_NUMBER` to 6:

```sh
env_set TDM8_REQ_NUMBER=6
```

`env_set` keeps the file as it was in `local.env.orig`, once: a second `env_set` keeps that first copy.

It replaces any line of that name, runs the new file under the strict options boot uses, and reads the value back.

It then runs provisioning's identity check, the boot step that refuses a bad identity value. Any `STOP` leaves `local.env` as it was: fix the cause, and do not reboot.

Each boot creates `local.env` when it is missing. `STOP: ... is missing` means `/data` could not be written at the last boot. Check `grep ' /data ' /proc/mounts` before changing anything.

Reboot only after `SET OK`. Then check the setting live, as the page for that setting says, and retest.

## What can break

A line that does not run, such as `NAME = 6` with spaces or a failing command, stops two boot steps: provisioning and the USB gadget.

The board then has no Ethernet, no AVB stack, and no USB audio or network. Both slots read the same file, so both fail the same way.

The watchdog may restart the board once into the other slot, about 150 s after boot. That slot fails the same way.

Only the serial console still works. Without one, fix the card on a Linux PC: see [below](#fix-a-file-from-another-pc). `env_set` exists to stop this before the reboot.

An unknown value can also stop a part. For example, a wrong `TDM8_NET_FUNCTION` stops the whole USB gadget, audio included, and with it the Ethernet port.

Both slots read the same `local.env`. A value only the new release knows also reaches the old release after a fallback, and the old one may refuse it.

That is why the USB network function has a file of its own, `usb-net.env`: a release that does not know it never reads it.

After a change, retest what the setting touches, then [First sound](../entry/first-sound.md). [Live numbers](../manager/live-numbers.md) gives the numbers to compare with your baseline.

## Undo

On the **board**, with the two commands defined as above:

```sh
env_undo && reboot
```

After the reboot, check that the slot is healthy: `rauc status` and `cat /run/bootgood`, as [Recover](../entry/recover.md) reads them. Then retest.

Without a `local.env.orig`, remove only your line, then reboot. Do not delete `local.env`: first boot wrote the board's identity into it, and it may hold your other settings.

## Fix a file from another PC

Use this when no login works, or only a console you cannot use. It needs a Linux PC; Windows and macOS cannot write this partition, which is ext4.

First stop the board. Run `poweroff` over SSH if any session works, and wait a few seconds.

On a PB2, never shut down from the console with leads attached ([First boot](../entry/first-boot.md#the-serial-adapter-optional)): unplug power instead.

On the **PC**, open a bash terminal and paste the card commands block of [Flash the card](../FLASH.md#2-flash-on-linux), step 2.

Then paste this block. It defines five commands and runs nothing yet:

```bash
data_mount() {  # data_mount CARD: the confirmed card's data partition, on a new folder
  local p info
  card_ok "$1" || return 1
  case $1 in *[0-9]) p=${1}p4 ;; *) p=${1}4 ;; esac
  info=$(lsblk -dnro type,label,fstype -- "$p") || { echo "STOP: $1 has no partition 4"; return 1; }
  [ "$info" = "part data ext4" ] || { echo "STOP: partition 4 of $1 is not the board's data partition"; return 1; }
  DATA_DIR=$(mktemp -d) || { echo "STOP: cannot make a mount folder"; return 1; }
  sudo mount -t ext4 -- "$p" "$DATA_DIR" || { rmdir -- "$DATA_DIR"; DATA_DIR=; echo "STOP: cannot mount $p"; return 1; }
  echo "MOUNTED: $p on $DATA_DIR"
}
data_ready() {  # data_ready: the folder data_mount made is still mounted
  [ -n "${DATA_DIR:-}" ] && mountpoint -q -- "$DATA_DIR" || { echo "STOP: run data_mount first"; return 1; }
}
data_restore() {  # data_restore FILE: FILE.orig back over FILE, both under /data
  local f
  data_ready || return 1
  f=$DATA_DIR/$1
  sudo test -s "$f.orig" || { echo "STOP: no saved /data/$1.orig; nothing changed"; return 1; }
  sudo cp -p -- "$f.orig" "$f" && sudo cmp -s -- "$f.orig" "$f" || { echo "STOP: the copy failed"; return 1; }
  echo "RESTORED: /data/$1"
}
data_remove() {  # data_remove FILE: remove FILE under /data, such as a wrong usb-net.env
  local f
  data_ready || return 1
  f=$DATA_DIR/$1
  sudo test -f "$f" || { echo "STOP: /data/$1 is not there; nothing changed"; return 1; }
  sudo rm -- "$f" && ! sudo test -e "$f" || { echo "STOP: cannot remove /data/$1"; return 1; }
  echo "REMOVED: /data/$1"
}
data_umount() {  # data_umount: unmount what data_mount mounted
  data_ready || return 1
  sudo umount -- "$DATA_DIR" && rmdir -- "$DATA_DIR" || { echo "STOP: cannot unmount $DATA_DIR"; return 1; }
  DATA_DIR=
  echo "UNMOUNTED: you can remove the card"
}
```

List the disks, insert the card, and list them again: the new disk is the card. Then mount its data partition.

`data_mount` shows the disk and asks before going on. It first unmounts anything the desktop mounted from the card.

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
data_mount /dev/sdX
```

Go on only after `MOUNTED`. Put the saved `local.env` back, or remove a wrong `usb-net.env`, then unmount:

```bash
data_restore etc/avb/local.env
data_remove etc/avb/usb-net.env
data_umount
```

Run only the line you need. Go on only after `RESTORED` or `REMOVED`, then `UNMOUNTED`. Every `STOP` leaves the card's files as they were.

Put the card back and boot. Check `rauc status` and `cat /run/bootgood` as [Recover](../entry/recover.md) does, then retest the sound.

> **To be verified on hardware:** this repair on a real card in a Linux PC whose desktop mounts the card by itself.
