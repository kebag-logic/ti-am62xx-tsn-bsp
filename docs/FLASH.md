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

Open a bash terminal in the folder that holds both files. Paste the block below once: it defines the commands and runs nothing yet.

Each command stops at the first failed check and prints `STOP` with the reason. The checksum is checked once; the disk checks run again just before the write.

Nothing is written before all have passed.

On the **PC**:

```bash
card_id() {  # card_id CARD: one line naming a whole disk; fails for anything else
  local id
  id=$(lsblk -dnbro type,maj:min,size,model,serial -- "$1") || return 1
  [ "${id%% *}" = disk ] && echo "$id"
}
card_unmount() {  # card_unmount CARD: unmount all of it; fails if a listing fails or a mount stays
  local list name mnt
  list=$(lsblk -rnpo name,mountpoint -- "$1") && [ -n "$list" ] || return 1
  while read -r name mnt; do
    [ -z "$mnt" ] || sudo umount -- "$name" || return 1
  done <<< "$list"
  list=$(lsblk -rnpo mountpoint -- "$1") || return 1
  [ -z "${list//[[:space:]]/}" ]
}
card_ok() {  # card_ok CARD: you confirm the disk; it is unmounted and remembered
  local p
  CARD_ID=$(card_id "$1") || { echo "STOP: $1 is not a whole disk"; return 1; }
  lsblk -o NAME,SIZE,MODEL,TRAN -- "$1" || { echo "STOP: cannot list $1"; return 1; }
  read -r -p "Is this the card? Type yes: " p
  [ "$p" = yes ] || { echo "STOP: not confirmed"; return 1; }
  card_unmount "$1" || { echo "STOP: cannot list or unmount all of $1"; return 1; }
}
card_ready() {  # card_ready CARD BYTES: still the confirmed disk, unmounted, at least BYTES large
  local id size
  id=$(card_id "$1") && [ "$id" = "$CARD_ID" ] || { echo "STOP: $1 changed or is gone"; return 1; }
  card_unmount "$1" || { echo "STOP: something on $1 is mounted again"; return 1; }
  size=$(cut -d ' ' -f 3 <<< "$id")
  [ "$size" -ge "$2" ] || { echo "STOP: $1 holds $size bytes, $2 needed"; return 1; }
}
image_size() {  # image_size FILE: the size in bytes of the image in FILE
  case $1 in
    *.xz) xz --robot -l -- "$1" | awk '$1 == "totals" { print $5 }' ;;
    *) stat -c %s -- "$1" ;;
  esac
}
unpack() {  # unpack FILE: the image on standard output, compressed or not
  case $1 in *.xz) xz -dc -- "$1" ;; *) cat -- "$1" ;; esac
}
flash_card() {  # flash_card FILE CARD: check FILE against FILE.sha256, then write it
  local want have size
  [ -f "$1" ] && [ -f "$1.sha256" ] || { echo "STOP: $1 or $1.sha256 is missing"; return 1; }
  want=$(cut -d ' ' -f 1 "$1.sha256")
  [[ $want =~ ^[0-9a-f]{64}$ ]] || { echo "STOP: no checksum in $1.sha256"; return 1; }
  have=$(sha256sum -- "$1" | cut -d ' ' -f 1)
  [ "$have" = "$want" ] || { echo "STOP: checksum does not match: download again"; return 1; }
  echo "CHECKSUM OK"
  size=$(image_size "$1") && [ "${size:-0}" -gt 0 ] || { echo "STOP: cannot read the size of $1"; return 1; }
  card_ok "$2" && card_ready "$2" "$size" || return 1
  (set -o pipefail; unpack "$1" | sudo dd of="$2" bs=4M iflag=fullblock conv=nocreat,fsync status=progress) ||
    { echo "STOP: the write failed"; return 1; }
  sync && echo "WRITE OK: remove the card, insert it again, then run check_card"
}
check_card() {  # check_card FILE CARD: compare every byte of the card with FILE
  local size st
  size=$(image_size "$1") && [ "${size:-0}" -gt 0 ] || { echo "STOP: cannot read the size of $1"; return 1; }
  card_ok "$2" && card_ready "$2" "$size" || return 1
  unpack "$1" | sudo cmp -n "$size" - "$2"
  st="${PIPESTATUS[0]} ${PIPESTATUS[1]}"
  case $st in
    "0 0"|"141 0") echo "READBACK OK" ;;
    "0 "*|"141 "*) [ "${st#* }" = 1 ] && echo "STOP: the card differs from $1: write again or use another card" ||
      echo "STOP: cannot read the card $2"; return 1 ;;
    *) echo "STOP: cannot unpack $1: download it again"; return 1 ;;
  esac
}
```

Insert the card and list the disks. Find the card by its size and model; `TRAN` shows `usb` for most card readers.

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
```

The card is a whole disk such as `/dev/sdb` or `/dev/mmcblk0`, never a partition such as `/dev/sdb1`. A wrong name here erases another disk: `flash_card` shows the disk and asks before going on.

Write the image. This takes several minutes and ends with `WRITE OK`.

```bash
flash_card sdcard-X.Y.Z.img.xz /dev/sdX
```

Remove the card and insert it again; its name can change, so list the disks again. Then compare every byte. It ends with `READBACK OK`.

```bash
check_card sdcard-X.Y.Z.img.xz /dev/sdX
```

Fix the reason a `STOP` names first: a cancelled confirmation or a listing error stops too.

Only `the card differs` means a failed write or a failing card: write again, or use another card.

`cannot unpack` means the file is damaged on this PC. `cannot read the card` means the reader or the card failed while reading.

The same commands back up and restore a card in [Update safely](build/safe-update.md#2-save-what-you-would-miss).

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
