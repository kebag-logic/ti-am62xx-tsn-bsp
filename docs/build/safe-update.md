# Update safely

**Level: Entry**

You install a new release into the spare slot and keep the running one as a fallback. The board's identity, keys and settings on `/data` stay.

```mermaid
flowchart LR
    PC[Bundle and checksum on the PC] --> Data[Copy to a new folder on /data]
    Data --> Check{Checksum and bundle OK}
    Check -->|No| Stop1[Stop: nothing changed]
    Check -->|Yes| Install[Install into the spare slot]
    Install -->|Error| Stop2[Stop: still on the old slot]
    Install -->|Success| Reboot[Reboot into the new slot]
    Reboot --> Landed{New build on the other slot}
    Landed -->|No: fell back| Recover[Recover]
    Landed -->|Yes| Verdict{Boot verdict}
    Verdict -->|good| Retest[Change password, retest audio]
    Verdict -->|other| Recover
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
| `rauc status` | two root slots; note the slot in its `Booted from:` line |
| `/data` | more free space than the bundle's size |

Updating from an unhealthy slot risks losing your only working system. Fix it first with [Recover](../entry/recover.md).

## 2. Save what you would miss

The update keeps `/data`: identity, SSH host keys, `authorized_keys`, settings and the controller's saved state. It does not keep the root password or any file you changed inside the running slot.

When the entity model changes between releases, the new release starts the controller's settings from defaults: names, formats, clock choice, maps and connections.

The old release's settings stay on `/data` in their own file, so a fallback finds them again. Files in `/data/etc/avb`, such as `local.env`, are shared by both releases.

Save them first: take screenshots or an export from the controller. The release notes say whether the model changes.

### A copy of the whole card, on Linux

For the safest update, copy the whole card first. Paste the four commands of [Flash on Linux](../FLASH.md#2-flash-on-linux) into a bash terminal, then paste this one:

```bash
backup_card() {  # backup_card CARD FILE: copy the whole card into a new FILE, with FILE.sha256
  local card size
  [ ! -e "$2" ] && [ ! -e "$2.sha256" ] || { echo "STOP: $2 already exists: choose a new name"; return 1; }
  card_ok "$1" || return 1
  card=$(readlink -f "$1")
  size=$(sudo blockdev --getsize64 "$card") || return 1
  (umask 077; sudo dd if="$card" bs=4M iflag=fullblock status=progress > "$2") ||
    { echo "STOP: the copy failed"; return 1; }
  [ "$(stat -c %s "$2")" = "$size" ] || { echo "STOP: $2 is not the size of the card"; return 1; }
  (umask 077; sha256sum "$2" > "$2.sha256") || return 1
  echo "BACKUP OK: now run check_card $2 $1"
}
```

Shut the board down with `poweroff` on the **board**, wait a few seconds, and unplug its power. Put the card in the PC's reader and find its name as for flashing.

```bash
backup_card /dev/sdX card-backup-1.img
check_card card-backup-1.img /dev/sdX
```

The file is as large as the card, so check the free space first. `backup_card` refuses a name that exists, so an older copy is never overwritten.

Put the card back in the board, boot it and log in again before step 3.

To restore, run `flash_card card-backup-1.img /dev/sdX`, then `check_card` as after a flash. This brings back `/data` as it was: any setting made after the copy is lost.

The copy holds the board's keys, password hashes and settings. Keep it private, like a password.

> **To be verified on hardware:** a tested way to copy and restore a whole card on Windows. Until one is documented, keep a second card with the release you run.

## 3. Copy the bundle to the board

Download `bosphorus-X.Y.Z.raucb` and its `.sha256` file from the [Releases page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases). One bundle serves both boards.

On the **PC**, in the download folder, make a new folder for this release, then copy both files into it:

```sh
ssh bosphorus mkdir /data/update-X.Y.Z
scp bosphorus-X.Y.Z.raucb bosphorus-X.Y.Z.raucb.sha256 bosphorus:/data/update-X.Y.Z
```

`bosphorus` is the ssh shortcut from [First boot](../entry/first-boot.md#a-shortcut-for-later); `root@ETH0_ADDRESS` works too. Stop when either command prints an error: `mkdir` refuses a folder that exists, so remove an old attempt first.

If `scp` stops with a message about `sftp-server`, run it again with `scp -O`. Windows 10 and 11 have `ssh` and `scp` in PowerShell, as the "OpenSSH Client" feature.

## 4. Check and install

On the **board**, paste this block. It checks the one bundle it names and prints `READY` or `STOP`:

```sh
d=/data/update-X.Y.Z
b=$d/bosphorus-X.Y.Z.raucb
ok=no
want=$(cut -d ' ' -f 1 "$b.sha256")
if echo "$want" | grep -qx '[0-9a-f]\{64\}' &&
   [ "$(sha256sum "$b" | cut -d ' ' -f 1)" = "$want" ] &&
   info=$(rauc info --output-format=shell "$b") && eval "$info" &&
   [ "$RAUC_MF_COMPATIBLE" = pocketbeagle2-am62x ] &&
   case $RAUC_MF_VERSION in X.Y.Z+*) true ;; *) false ;; esac
then ok=yes; echo "READY: $RAUC_MF_VERSION"; else echo "STOP: do not install"; fi
```

`READY` means the file matches its checksum, RAUC accepts its signature, it is for this board, and its version is the release you chose. Then install that same file:

```sh
[ "$ok" = yes ] && rauc install "$b" && reboot
```

The board reboots only when the install succeeded. On an error it stays on the running slot, which the install never touches.

After an error, the spare slot may be half written: do not switch to it by hand. Save the message and `rauc status`, then try again or ask for [help](../entry/help.md).

> **To be verified on hardware:** this check block and the `READY` line on both boards.

## 5. After the reboot

Log in again. The new slot accepts the password `root`. If `root` is refused, the board may have fallen back to the old slot: log in with your old password.

Before anything else, see where the board landed, and compare with step 1:

```sh
grep '^BUILD_ID=' /etc/os-release
rauc status | grep 'Booted from'
cat /run/bootgood
```

| `BUILD_ID` and booted slot | Meaning | Do |
|---|---|---|
| the new build, on the other slot | the update is running | change the password now, then read the verdict below |
| the old build, on the old slot | the new slot failed and the board fell back | read [Recover](../entry/recover.md) |

On the new slot, change the password at once, before the board joins a network you do not control:

```sh
passwd
```

| Verdict in `/run/bootgood` | Meaning | Do |
|---|---|---|
| `good` | healthy and marked good; the board keeps this slot | retest audio |
| `unhealthy` | a health check failed; `/run/bootgood.why` says which | read [Recover](../entry/recover.md) before anything else |
| `uncommitted` | healthy, but the slot could not be marked good | keep the session open; see [Recover](../entry/recover.md) |
| file missing | the health check has not finished: it takes up to 90 s | wait, then read it again |

A good verdict does not test sound. Repeat [First sound](../entry/first-sound.md#4-connect-the-stream). Then remove the two files and their folder:

```sh
d=/data/update-X.Y.Z
rm "$d/bosphorus-X.Y.Z.raucb" "$d/bosphorus-X.Y.Z.raucb.sha256" && rmdir "$d"
```

## What can go wrong

| Situation | Result |
|---|---|
| A wrong or broken file | the check block prints `STOP`; nothing changed |
| An install error | the board stays on the running slot; the spare may be half written |
| The new slot is unhealthy, or gives no verdict | the watchdog restarts it 150 s after boot while the old slot has attempts left; the board then falls back. See [Recover](../entry/recover.md) |
| The new slot is `uncommitted`, or no slot has attempts left | the board stays up; see [Recover](../entry/recover.md) |
| The new slot works but you want the old one | see [Recover: go back by choice](../entry/recover.md#go-back-by-choice) |
| A second update | it overwrites the spare slot, and with it the old release you could fall back to |

The update replaces the root slot only. The boot loaders stay as they are; a broken boot loader needs the card flashed again.

## Reference

The [boot script](../../res/ab/pb2-boot.cmd.in) picks the slot. [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) judges the boot, and [`S04watchdog`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S04watchdog) restarts an unhealthy one. RAUC's settings are in [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf).

The [redundant boot environment](../../res/uboot/pb2-ab-env.sh) is a loader prerequisite. The earlier MYIR prototype does not establish this workflow on [MYIR](../boards/myir-am62x.md).
