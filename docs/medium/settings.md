# Settings files

**Level: Medium**

The board reads its settings from shell files at boot. This page shows which file wins, how to change one value safely and how to get back.

A slot is one of the card's two copies of the system ([glossary](../glossary.md#updates-and-boot)). `/data` is the partition both slots share; updates never touch it.

## How it works

```mermaid
flowchart LR
    subgraph Stack["AVB stack: /etc/avb/avb.env"]
        A1[slot defaults] --> A2["/run/avb/identity.env"] --> A3["/data/etc/avb/local.env"] --> A4["/data/etc/avb/tracing.env"] --> A5[SK keys, on an SK]
    end
    subgraph Gadget["USB gadget: /etc/avb/uac2-milan.env"]
        B1[slot defaults] --> B2["/run/avb/identity.env"] --> B3["/data/etc/avb/local.env"] --> B4["/data/etc/avb/usb-net.env"] --> B5[SK keys, on an SK]
    end
```

*Each reader takes its files left to right, and a later value wins. The SK's own keys come last.*

Each slot has two default files. `/etc/avb/avb.env` sets the AVB stack, the programs that send and receive streams. `/etc/avb/uac2-milan.env` sets the USB gadget, the board's USB sound card and network link.

At its end, each default file reads two more files. First `/run/avb/identity.env`, which [provisioning](../owner-provisioning.md) writes at every boot. Then `/data/etc/avb/local.env`, the owner's file.

A value set in a later file replaces the earlier one. So a line in `local.env` beats the slot's default, in both slots.

The stack file then reads `/data/etc/avb/tracing.env`, which only holds the switch of the [audio tracing](../audio-tracing.md).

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
| audio tracing on or off | `tracing.env`, with `avb-tracing` | [Audio tracing](../audio-tracing.md) |

The slot's default files hold a comment above each value. Read it before you set the value, for example on the board: `grep -n -B 10 '^TDM8_REQ_NUMBER=' /etc/avb/uac2-milan.env`.

`NTP_SERVERS` lists time servers for the board's wall clock; empty, the default, runs no NTP. It never touches the network clock that streams use.

`PB2_CPU_KHZ` picks the fixed CPU speed in kHz, `1250000` by default, on both boards. Its boot script reads only plain digits: a quoted value is ignored. `env_set` below writes digits without quotes.

A speed the kernel does not offer takes the highest one, and says so at boot.

On the **board**, list the speeds it offers, then set one of them. Run both over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
cat /sys/devices/system/cpu/cpufreq/policy*/scaling_available_frequencies
env_set PB2_CPU_KHZ=1000000 && reboot
```

After the reboot, `grep . /sys/devices/system/cpu/cpufreq/policy*/scaling_m*_freq` shows the minimum and the maximum of each policy. Both must read the speed you set, and `1250000` again after the undo.

## Change one value

Most boot steps run `local.env` as shell code; the CPU-speed script reads only its own line. So check a change the way boot runs it, before it counts.

On the **board**, as root, paste this block once per login. It defines seven commands and runs nothing yet:

```sh
file_copy() {  # file_copy FROM TO: TO becomes an exact copy of FROM, or stays as it was
  local t
  t=$(mktemp "$2.XXXXXX") || return 1
  cp -p "$1" "$t" && cmp -s "$1" "$t" && mv -f "$t" "$2" && return 0
  rm -f "$t"; return 1
}
file_save() {  # file_save FILE [NOW]: keep FILE's state once, as FILE.orig, or FILE.none when it is missing
  [ -e "$1.orig" ] || [ -e "$1.none" ] && return 0
  mkdir -p "${1%/*}" || return 1
  if [ -e "$1" ]; then file_copy "$1" "$1.orig"
  elif [ -n "${2:-}" ]; then file_copy "$2" "$1.orig"
  else : > "$1.none"; fi
}
file_undo() {  # file_undo FILE: FILE back to the state file_save kept
  if [ -e "$1.orig" ]; then file_copy "$1.orig" "$1" || return 1; rm -f "$1.orig" "$1.prev"
  elif [ -e "$1.none" ]; then rm -f "$1" && [ ! -e "$1" ] && rm -f "$1.none"
  else return 2; fi
}
file_keep() {  # file_keep FILE: keep FILE as it is; the next change saves a new state
  rm -f "$1.orig" "$1.none" "$1.prev"
}
env_set() {  # env_set NAME=VALUE: one value in local.env, checked before it counts
  local f=/data/etc/avb/local.env n=${1%%=*} v=${1#*=} t got
  case $1 in *=*) ;; *) echo "STOP: write NAME=VALUE"; return 1 ;; esac
  case $n in ''|[0-9]*|*[!A-Za-z0-9_]*) echo "STOP: $n is not a setting name"; return 1 ;; esac
  case $n in 'TDM8_ECM_DEV_ADDR'|'TDM8_ECM_HOST_ADDR') echo "STOP: the USB MACs are not changed this way"; return 1 ;; esac
  case $v in *\'*) echo "STOP: the value has a quote"; return 1 ;; esac
  [ -f "$f" ] || { echo "STOP: $f is missing"; return 1; }
  [ ! -e "$f.orig" ] || echo "NOTE: env_undo goes back to before the first env_set since the last env_keep"
  file_save "$f" || { echo "STOP: cannot save $f.orig; nothing changed"; return 1; }
  t=$(mktemp "$f.XXXXXX") || { echo "STOP: cannot make a temporary file; nothing changed"; return 1; }
  grep -v "^$n=" "$f" > "$t"
  [ $? -le 1 ] || { rm -f "$t"; echo "STOP: cannot read $f; nothing changed"; return 1; }
  case $v in ''|*[!0-9]*) printf "%s='%s'\n" "$n" "$v" ;; *) printf '%s=%s\n' "$n" "$v" ;; esac >> "$t" ||
    { rm -f "$t"; echo "STOP: cannot write a temporary file; nothing changed"; return 1; }
  got=$(sh -euc '. "$1"; eval "printf %s \"\${$2}\""' sh "$t" "$n") ||
    { rm -f "$t"; echo "STOP: the new file does not run; nothing changed"; return 1; }
  [ "$got" = "$v" ] || { rm -f "$t"; echo "STOP: $n reads [$got]; nothing changed"; return 1; }
  file_copy "$f" "$f.prev" || { rm -f "$t"; echo "STOP: cannot save $f.prev; nothing changed"; return 1; }
  mv -f "$t" "$f" || { rm -f "$t"; echo "STOP: cannot write $f; nothing changed"; return 1; }
  /usr/sbin/bridge-provision.sh identity && { echo "SET OK: $n=$v; reboot to apply"; return 0; }
  if file_copy "$f.prev" "$f"; then echo "STOP: the identity check refused it; $f is back as before"
  else echo "STOP: the identity check refused it, and $f could not be put back: run env_undo"; fi
  return 1
}
env_undo() {  # env_undo: local.env back as it was before the first env_set since env_keep
  local f=/data/etc/avb/local.env
  [ -e "$f.orig" ] || { echo "STOP: no $f.orig, nothing to undo"; return 1; }
  file_undo "$f" || { echo "STOP: the restore failed; $f is as it was, $f.orig is kept"; return 1; }
  echo "UNDO OK: reboot, then retest"
}
env_keep() {  # env_keep: keep local.env as it is; env_undo has nothing to go back to until the next env_set
  file_keep /data/etc/avb/local.env && echo "KEPT: the next env_set saves a new copy"
}
```

Then set the value. The example sets `TDM8_REQ_NUMBER` to 6:

```sh
env_set TDM8_REQ_NUMBER=6
```

The first `env_set` keeps the file as it was in `local.env.orig`. Every copy is made beside the file, compared, then renamed into place, so a failed copy changes nothing.

`env_set` replaces any line of that name and runs the new file under the strict options boot uses. It reads the value back.

It then runs provisioning's identity check, the boot step that refuses a bad identity value.

Any `STOP` leaves `local.env` as it was, unless the message says otherwise: fix the cause, and do not reboot.

Each boot creates `local.env` when it is missing. `STOP: ... is missing` means `/data` could not be written at the last boot. Check `grep ' /data ' /proc/mounts` before changing anything.

Reboot only after `SET OK`. Reboot over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you reboot. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

Then check the setting live, as the page for that setting says, and retest.

### Keep a change

`local.env.orig` stays until you undo or keep. A later `env_undo` would undo every change made since, from any page.

So once the retests pass and you keep the change, run `env_keep`. The next `env_set` then saves a fresh copy.

## What can break

A line that does not run, such as `NAME = 6` with spaces or a failing command, stops two boot steps: provisioning and the USB gadget.

The board then has no Ethernet, no AVB stack, and no USB audio or network. Both slots read the same file, so both fail the same way.

The watchdog may then restart the board about 150 s after each boot, trying the other slot while it has attempts left, as [Recover](../entry/recover.md#unhealthy-boot) describes.

An unknown value can also stop a part. For example, a wrong `TDM8_NET_FUNCTION` stops the whole USB gadget, audio included, and with it the Ethernet port.

Both slots read the same `local.env`. A value only the new release knows also reaches the old release after a fallback, and the old one may refuse it.

That is why the USB network function has a file of its own, `usb-net.env`: a release that does not know it never reads it.

After a change, retest what the setting touches, then [First sound](../entry/first-sound.md). [Live numbers](../manager/live-numbers.md) gives the numbers to compare with your baseline.

### No network left

`env_set` exists to stop this before the reboot. If no network answers after one anyway, the way back depends on the board.

| Board | Way back |
|---|---|
| SK | its serial console on J15, through the on-board USB-serial chip: log in, paste the commands, then the undo below |
| PB2 | no console repair: a watchdog restart with RX or TX on a header pin can damage the processor ([First boot](../entry/first-boot.md#the-serial-adapter-optional)) |

On a PB2, take TX and RX off, keep ground on, and unplug USB-C. Then [fix the card on a Linux PC](#fix-a-file-from-another-pc).

## Undo

On the **board**. A new login has none of the commands: paste the block of [Change one value](#change-one-value) again first. Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_undo && reboot
```

After the reboot, check that the slot is healthy: `rauc status` and `cat /run/bootgood`, as [Recover](../entry/recover.md) reads them. Then retest.

Without a `local.env.orig`, remove only your line, such as `sed -i '/^TDM8_REQ_NUMBER=/d' /data/etc/avb/local.env`, then reboot. Do not delete `local.env`: first boot wrote the board's identity into it.

## Fix a file from another PC

Use this when no login works, or on a PB2 with no network ([No network left](#no-network-left)).

It needs a Linux PC; Windows and macOS cannot write this partition, which is ext4.

```mermaid
flowchart TD
    Off["Board off: poweroff over SSH, or on a PB2 leads off then unplug"] --> Mount["PC: data_mount, confirm the card"]
    Mount --> Saved{"A state saved by env_set or net_set?"}
    Saved -->|yes| Undo["data_undo the file"]
    Saved -->|no| Edit["Edit by hand: remove only your line"]
    Undo --> Umount["data_umount"]
    Edit --> Umount
    Umount --> Boot["Card back, boot, check rauc status"]
```

*The card repair: put back the saved state, or edit by hand when there is none.*

First stop the board. Run `poweroff` over SSH if any session works, and wait a few seconds. On a PB2 with no network, take TX and RX off, then unplug USB-C.

On the **PC**, open a bash terminal and paste the card commands block of [Flash the card](../FLASH.md#2-flash-on-linux), step 2.

Then paste this block. It defines four commands and runs nothing yet:

```bash
data_mount() {  # data_mount CARD: the confirmed card's data partition, on a new folder
  local p info
  [ -z "${DATA_DIR:-}" ] || { echo "STOP: $DATA_DIR is still in use: run data_umount first"; return 1; }
  card_ok "$1" || return 1
  case $1 in *[0-9]) p=${1}p4 ;; *) p=${1}4 ;; esac
  info=$(lsblk -dnro type,label,fstype -- "$p") || { echo "STOP: $1 has no partition 4"; return 1; }
  [ "$info" = "part data ext4" ] || { echo "STOP: partition 4 of $1 is not the board's data partition"; return 1; }
  card_ready "$1" 0 || return 1
  DATA_DEV=$(lsblk -dnro maj:min -- "$p") && [ -n "$DATA_DEV" ] || { echo "STOP: cannot read $p"; return 1; }
  DATA_DIR=$(mktemp -d) || { DATA_DIR=; echo "STOP: cannot make a mount folder"; return 1; }
  sudo mount -t ext4 -- "$p" "$DATA_DIR" || { rmdir -- "$DATA_DIR"; DATA_DIR=; echo "STOP: cannot mount $p"; return 1; }
  data_ready || return 1
  echo "MOUNTED: $p on $DATA_DIR"
}
data_ready() {  # data_ready: the folder holds the confirmed card's data partition, and nothing else
  [ -n "${DATA_DIR:-}" ] || { echo "STOP: run data_mount first"; return 1; }
  [ "$(findmnt -nro maj:min --mountpoint "$DATA_DIR")" = "$DATA_DEV" ] ||
    { echo "STOP: $DATA_DIR is not the card's data partition now: run data_umount"; return 1; }
}
data_undo() {  # data_undo FILE: FILE under /data back to the state env_set, net_set or file_save kept
  local f t
  data_ready || return 1
  f=$DATA_DIR/$1
  if sudo test -e "$f.orig"; then
    t=$(sudo mktemp -- "$f.XXXXXX") || { echo "STOP: cannot make a temporary file; nothing changed"; return 1; }
    data_ready && sudo cp -p -- "$f.orig" "$t" && sudo cmp -s -- "$f.orig" "$t" && sudo mv -f -- "$t" "$f" ||
      { sudo rm -f -- "$t"; echo "STOP: the copy failed; /data/$1 is as it was"; return 1; }
    sudo rm -f -- "$f.orig" "$f.prev"
  elif sudo test -e "$f.none"; then
    data_ready && sudo rm -f -- "$f" && ! sudo test -e "$f" || { echo "STOP: cannot remove /data/$1"; return 1; }
    sudo rm -f -- "$f.none"
  else
    echo "STOP: no saved state for /data/$1; nothing changed"; return 1
  fi
  echo "UNDONE: /data/$1"
}
data_umount() {  # data_umount: unmount the folder data_mount made, and remove it
  [ -n "${DATA_DIR:-}" ] || { echo "STOP: nothing to unmount"; return 1; }
  if mountpoint -q -- "$DATA_DIR"; then sudo umount -- "$DATA_DIR" || { echo "STOP: cannot unmount $DATA_DIR"; return 1; }; fi
  rmdir -- "$DATA_DIR" || { echo "STOP: cannot remove $DATA_DIR"; return 1; }
  DATA_DIR= DATA_DEV=
  echo "UNMOUNTED: you can remove the card"
}
```

List the disks, insert the card, and list them again: the new disk is the card. Then mount its data partition.

`data_mount` shows the disk and asks before going on. It unmounts anything the desktop mounted from the card, and checks the disk again before mounting.

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
data_mount /dev/sdX
```

Go on only after `MOUNTED`. Every later command first checks that the folder still holds that partition, and stops otherwise.

To put back `local.env` as `env_set` saved it:

```bash
data_undo etc/avb/local.env
```

To put back the USB network function as `net_set` found it:

```bash
data_undo etc/avb/usb-net.env
```

Go on only after `UNDONE`. A `STOP` leaves that file as it was.

`STOP: no saved state` means there is nothing to put back. Then edit the file by hand, and remove only the line you added:

```bash
data_ready && sudoedit "$DATA_DIR/etc/avb/local.env"
```

Then unmount, and go on only after `UNMOUNTED`:

```bash
data_umount
```

Put the card back and boot. Check `rauc status` and `cat /run/bootgood` as [Recover](../entry/recover.md) does, then retest the sound.

> **To be verified on hardware:** this repair on a real card in a Linux PC whose desktop mounts the card by itself.
