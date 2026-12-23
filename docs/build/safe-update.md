# Update safely

**Level: Entry**

You install a new release into the spare slot and keep the running one as a fallback. The board's identity, keys and settings on `/data` stay.

```mermaid
flowchart LR
    PC[Bundle and checksum on the PC] --> Data[Copy to /data/update]
    Data --> Check{Checksum and bundle OK}
    Check -->|No| Stop1[Stop: nothing changed]
    Check -->|Yes| Install[Install into the spare slot]
    Install -->|Error| Stop2[Stop: still on the old slot]
    Install -->|Success| Reboot[Reboot into the new slot]
    Reboot --> Verdict{Boot verdict}
    Verdict -->|good| Retest[Change password, retest audio]
    Verdict -->|other| Recover[Recover]
```

*Every check stops before anything is written. The old slot stays until the next update.*

The card has two system **slots**, A and B. An update writes only the slot that is not running. Words in bold are in the [glossary](../glossary.md).

## 1. Is this update for you?

You need a board already running Bosphorus from a release card. A blank or foreign card needs [Flash the card](../FLASH.md) instead.

On the **board**:

```sh
grep -e '^VERSION_ID=' -e '^BUILD_ID=' /etc/os-release
grep '^compatible=' /etc/rauc/system.conf
cat /run/bootgood
rauc status
df -h /data
```

| Check | Go on when |
|---|---|
| `VERSION_ID` | older than the release you install; note the `BUILD_ID` |
| `compatible=` | `pocketbeagle2-am62x`, on the PB2 and the SK alike |
| `/run/bootgood` | `good`: the running slot is healthy |
| `rauc status` | two root slots, one booted |
| `/data` | more free space than the bundle's size |

Updating from an unhealthy slot risks losing your only working system. Fix it first with [Recover](../entry/recover.md).

## 2. Save what you would miss

The update keeps `/data`: identity, SSH host keys, `authorized_keys`, settings and the controller's saved state. It does not keep the root password or any file you changed inside the running slot.

When the entity model changes between releases, the controller's settings start from defaults once. Names, formats, clock choice, maps and connections are then lost.

Save them first: take screenshots or an export from the controller. The release notes say whether the model changes.

For the safest update, also copy the whole card on a PC. Shut the board down, then on the **PC** with the card in a reader:

```sh
card=/dev/sdX
sudo dd if="$card" of=bosphorus-backup.img bs=4M status=progress && sync && echo "BACKUP OK"
```

Find `card` as in [Flash the card](../FLASH.md#2-flash-on-linux). The file is as large as the card. Restoring it is flashing it back, like an image.

## 3. Copy the bundle to the board

Download `bosphorus-X.Y.Z.raucb` and its `.sha256` file from the [Releases page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases). One bundle serves both boards.

On the **PC**, in the download folder:

```sh
ssh root@ETH0_ADDRESS mkdir -p /data/update
scp bosphorus-X.Y.Z.raucb bosphorus-X.Y.Z.raucb.sha256 root@ETH0_ADDRESS:/data/update
```

If `scp` stops with a message about `sftp-server`, run it again with `scp -O`. Windows 10 and 11 have `ssh` and `scp` in PowerShell.

## 4. Check and install

On the **board**:

```sh
cd /data/update
sha256sum -c bosphorus-X.Y.Z.raucb.sha256 && rauc info bosphorus-X.Y.Z.raucb
```

Go on only when the checksum says `OK` and `rauc info` shows no error. Its compatible string is `pocketbeagle2-am62x`, and its version is the new release's build ID.

```sh
rauc install bosphorus-X.Y.Z.raucb && reboot
```

The board reboots only when the install succeeded. On an error it stays on the old slot: nothing changed there.

After an error, save the message and the output of `rauc status`. Check the file pair, the free space and the version, then try again or ask for [help](../entry/help.md).

## 5. After the reboot

The new slot starts with password `root` again. Log in with it and change it at once:

```sh
passwd
```

Then wait for the boot verdict and compare with step 1:

```sh
grep '^BUILD_ID=' /etc/os-release
cat /run/bootgood
rauc status
```

| Verdict in `/run/bootgood` | Meaning | Do |
|---|---|---|
| `good` | healthy and marked good; the board keeps this slot | retest audio |
| `unhealthy` | a health check failed; `/run/bootgood.why` says which | read [Recover](../entry/recover.md) before anything else |
| `uncommitted` | healthy, but the slot could not be marked good | keep the session open; see [Recover](../entry/recover.md) |
| file missing | the health check has not finished: it takes up to 90 s | wait, then read it again |

The booted slot in `rauc status` has changed, and so has `BUILD_ID`. An old `BUILD_ID` means the board fell back to the old slot: see [Recover](../entry/recover.md).

A good verdict does not test sound. Repeat [First sound](../entry/first-sound.md#4-connect-the-stream), then remove the bundle with `rm -r /data/update`.

## What can go wrong

| Situation | Result |
|---|---|
| A wrong or broken file | the checksum or `rauc info` stops you; nothing changed |
| An install error | the board stays on the old slot |
| The new slot boots but stays unhealthy | the board restarts it, and after its attempts falls back; see [Recover](../entry/recover.md) |
| The new slot works but you want the old one | see [Recover: go back by choice](../entry/recover.md#go-back-by-choice) |
| A second update | it overwrites the spare slot, which then holds your old release |

The update replaces the root slot only. The boot loaders stay as they are; a broken boot loader needs the card flashed again.

## Reference

The [boot script](../../res/ab/pb2-boot.cmd.in) picks the slot. [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) judges the boot, and [`S04watchdog`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S04watchdog) restarts an unhealthy one. RAUC's settings are in [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf).

The [redundant boot environment](../../res/uboot/pb2-ab-env.sh) is a loader prerequisite. The earlier MYIR prototype does not establish this workflow on [MYIR](../boards/myir-am62x.md).
