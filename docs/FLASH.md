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

Open a terminal in the folder that holds both files. Set the file name once; the next commands use it.

On the **PC**:

```bash
img=sdcard-X.Y.Z.img.xz
sha256sum -c "$img.sha256" && echo "CHECKSUM OK"
```

Go on only after `CHECKSUM OK`. A mismatch means a broken or wrong download: download it again.

Insert the card, then list the disks. Find the card by its size and model; `TRAN` shows `usb` for most card readers.

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
```

Set `card` to the whole card, for example `/dev/sdb` or `/dev/mmcblk0`, never a partition such as `/dev/sdb1`. A wrong name here erases another disk.

```bash
card=/dev/sdX
lsblk -o NAME,SIZE,MODEL "$card"
```

Unmount every partition of the card. The second line must print `NOTHING MOUNTED`.

```bash
for p in $(grep -o "^$card[^ ]*" /proc/mounts); do sudo umount "$p"; done
grep -q "^$card" /proc/mounts && echo "STOP: still mounted" || echo "NOTHING MOUNTED"
```

Write the image. This takes several minutes. It prints `WRITE OK` only when every step succeeded.

```bash
set -o pipefail
xz -dc "$img" | sudo dd of="$card" bs=4M iflag=fullblock conv=fsync status=progress && sync && echo "WRITE OK"
```

Remove the card and insert it again. Its name can change: run the `lsblk` and `card=` steps again, and the unmount step if your desktop mounted it.

Compare the card with the image. It prints `READBACK OK` when every byte matches.

```bash
xz -dc "$img" | sudo cmp -n 4119855104 - "$card" && echo "READBACK OK"
```

`cmp` prints nothing on success, so wait for `READBACK OK`. A difference means a failed write or a failing card: write again, or use another card.

## 3. Flash on Windows

Open PowerShell in the folder that holds both files. Compare the checksum:

On the **PC**:

```powershell
$img = "sdcard-X.Y.Z.img.xz"
$expected = (Get-Content "$img.sha256").Split(" ")[0]
$actual = (Get-FileHash $img -Algorithm SHA256).Hash
if ($actual -eq $expected) { "CHECKSUM OK" } else { "STOP: checksum does not match" }
```

Write the `.img.xz` file with an imaging application such as balenaEtcher or Rufus. Select the card by its size, and let the application validate the card after writing.

If Windows then offers to format the card, choose **Cancel**. Windows cannot read the Linux partitions, and formatting would erase them.

> **To be verified on hardware:** a tested imaging application version and its validation step on Windows 10 and Windows 11.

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

The labels are `BOOT`, `rootfs.0`, `rootfs.1` and `data`. Every card of one release has the same UUIDs and the MBR disk signature `0x424f5350`, "BOSP".

The persistent partition ships as a fresh 256 MiB ext4 file system. The first boot grows it to the end of the card; the root slots never change size.
