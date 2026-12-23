# Flash the card

**Level: Entry**

You write the release image to a microSD card and check every byte before the first boot. Flashing **erases the whole card**.

```mermaid
flowchart LR
    Pick[Board and file] --> Hash{Checksum matches}
    Hash -->|No| Stop1[Stop: download again]
    Hash -->|Yes| Disk[Find and unmount the card]
    Disk --> Write[Write the image]
    Write --> Again[Remove, reinsert, find it again]
    Again --> Compare{Bytes match}
    Compare -->|No| Stop2[Stop: write again or try another card]
    Compare -->|Yes| Boot[First boot]
```

*Each check stops you before the next step can do harm.*

## 1. Pick one image

Use exactly one image file and its checksum file, both from [Start here](start-here.md#pick-your-files). The PB2 image is `sdcard-X.Y.Z.img.xz`; the SK image is `sdcard-sk-am62b-p1-X.Y.Z.img.xz`.

The card needs 8 GB or more. Both images expand to 4,119,855,104 bytes.

## 2. Flash on Linux

Open a bash terminal in the folder that holds both files. Paste the block below once: it defines four commands and runs nothing yet.

Each command stops at the first failed check and prints `STOP` with the reason. Nothing is written before every check has passed.

On the **PC**:

```bash
card_ok() {  # card_ok CARD: a whole disk that you confirm, with nothing mounted
  local card p
  card=$(readlink -f "$1")
  [ -b "$card" ] || { echo "STOP: $1 is not a disk"; return 1; }
  [ ! -e "/sys/class/block/${card##*/}/partition" ] || { echo "STOP: $1 is a partition, not the whole card"; return 1; }
  lsblk -o NAME,SIZE,MODEL,TRAN "$card" || return 1
  read -r -p "Is this the card? Type yes: " p
  [ "$p" = yes ] || { echo "STOP: not confirmed"; return 1; }
  for p in $(lsblk -lnpo NAME "$card"); do
    if grep -q "^$p " /proc/mounts; then sudo umount "$p" || { echo "STOP: cannot unmount $p"; return 1; }; fi
  done
  for p in $(lsblk -lnpo NAME "$card"); do
    if grep -q "^$p " /proc/mounts; then echo "STOP: $p is still mounted"; return 1; fi
  done
}
unpack() {  # unpack FILE: an image on standard output, compressed or not
  case $1 in *.xz) xz -dc "$1" ;; *) cat "$1" ;; esac
}
flash_card() {  # flash_card FILE CARD: check FILE against FILE.sha256, then write it
  local want have
  [ -f "$1" ] && [ -f "$1.sha256" ] || { echo "STOP: $1 or $1.sha256 is missing"; return 1; }
  want=$(cut -d ' ' -f 1 "$1.sha256")
  [[ $want =~ ^[0-9a-f]{64}$ ]] || { echo "STOP: no checksum in $1.sha256"; return 1; }
  have=$(sha256sum "$1" | cut -d ' ' -f 1) || return 1
  [ "$have" = "$want" ] || { echo "STOP: checksum does not match: download again"; return 1; }
  echo "CHECKSUM OK"
  card_ok "$2" || return 1
  (set -o pipefail; unpack "$1" | sudo dd of="$(readlink -f "$2")" bs=4M iflag=fullblock conv=fsync status=progress) ||
    { echo "STOP: the write failed"; return 1; }
  sync && echo "WRITE OK: remove the card, insert it again, then run check_card"
}
check_card() {  # check_card FILE CARD: compare every byte of the card with FILE
  local size
  case $1 in
    *.xz) size=$(xz --robot -l "$1" | awk '$1 == "totals" { print $5 }') ;;
    *) size=$(stat -c %s "$1") ;;
  esac
  [ "${size:-0}" -gt 0 ] || { echo "STOP: cannot read the size of $1"; return 1; }
  card_ok "$2" || return 1
  (set -o pipefail; unpack "$1" | sudo cmp -n "$size" - "$(readlink -f "$2")") ||
    { echo "STOP: the card differs from $1: write again or use another card"; return 1; }
  echo "READBACK OK"
}
```

Insert the card and list the disks. Find the card by its size and model; `TRAN` shows `usb` for most card readers.

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
```

The card is a whole disk such as `/dev/sdb` or `/dev/mmcblk0`, never a partition such as `/dev/sdb1`. A wrong name here erases another disk: `card_ok` shows it and asks before going on.

Write the image. This takes several minutes and ends with `WRITE OK`.

```bash
flash_card sdcard-X.Y.Z.img.xz /dev/sdX
```

Remove the card and insert it again; its name can change, so list the disks again. Then compare every byte. It ends with `READBACK OK`.

```bash
check_card sdcard-X.Y.Z.img.xz /dev/sdX
```

A `STOP` from `check_card` means a failed write or a failing card: write again, or use another card. The same commands back up and restore a card in [Update safely](build/safe-update.md#2-save-what-you-would-miss).

## 3. Flash on Windows

Open PowerShell in the folder with both files. Set the file name on the first line, then paste the block. It stops at the first failed check.

On the **PC**:

```powershell
& {
  $ErrorActionPreference = "Stop"
  $img = "sdcard-X.Y.Z.img.xz"
  $expected = ((Get-Content -LiteralPath "$img.sha256" -TotalCount 1) -split '\s+')[0]
  if ($expected -notmatch '^[0-9a-fA-F]{64}$') { throw "STOP: no checksum in $img.sha256" }
  $actual = (Get-FileHash -LiteralPath $img -Algorithm SHA256).Hash
  if ($actual -ne $expected) { throw "STOP: checksum does not match: download again" }
  "CHECKSUM OK"
}
```

Go on only after `CHECKSUM OK`. Write the `.img.xz` file with an imaging application that verifies the card after writing, such as balenaEtcher. Select the card by its size.

Without that verification step, the card is unchecked: a write error shows up only at boot.

If Windows then offers to format the card, choose **Cancel**. Windows cannot read the Linux partitions, and formatting would erase them.

> **To be verified on hardware:** this PowerShell block, and a tested imaging application with its verification step, on Windows 10 and Windows 11.

## Next

Put the card in the board and go to [First boot](entry/first-boot.md).

## Reference: the card layout

This part is for developers; you do not need it to flash.

The image holds two boot environment copies, a boot partition, two root slots and the persistent partition. The [image build guide](integrator/image-build.md#factory-card) draws it.

| Region | Offset, bytes | Size, bytes |
| --- | ---: | ---: |
| Primary environment | 524288 | 126976 |
| Redundant environment | 786432 | 126976 |
| Boot | 1048576 | 314572800 |
| Root slot A | 630194176 | 1610612736 |
| Root slot B | 2240806912 | 1610612736 |
| Persistent storage | 3851419648 | 268435456 |

The labels are `BOOT`, `rootfs.0`, `rootfs.1` and `data`. Copies of the same image have the same UUIDs; every card has the MBR disk signature `0x424f5350`, "BOSP".

The persistent partition ships as a fresh 256 MiB ext4 file system. The first boot grows it to the end of the card; the root slots never change size.
