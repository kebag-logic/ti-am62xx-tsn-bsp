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
    Landed -->|Yes| Pw[Change password] --> Verdict{Boot verdict}
    Verdict -->|good| Retest[Retest audio]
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

Each entity model keeps the controller's settings in its own file on `/data`: names, formats, clock choice, maps and connections. Two releases with the same model share that file.

When the model changes, the new release starts from defaults if its model has no file yet. The old model's file stays, so a fallback finds it again.

Files in `/data/etc/avb`, such as `local.env`, are shared by every release.

Save them first: take screenshots or an export from the controller. The release notes say whether the model changes.

### A copy of the whole card, on Linux

For the safest update, copy the whole card first. Paste the commands of [Flash on Linux](../FLASH.md#2-flash-on-linux) into a bash terminal, then paste this one:

```bash
backup_card() {  # backup_card CARD FILE: copy the whole card into a new FILE, with FILE.sha256
  local size
  [ ! -e "$2" ] && [ ! -e "$2.sha256" ] || { echo "STOP: $2 already exists: choose a new name"; return 1; }
  card_ok "$1" && card_ready "$1" 1 || return 1
  size=$(cut -d ' ' -f 3 <<< "$CARD_ID")
  (umask 077; set -o pipefail; sudo dd if="$1" bs=4M iflag=fullblock status=progress > "$2") ||
    { echo "STOP: the copy failed"; return 1; }
  [ "$(stat -c %s -- "$2")" = "$size" ] || { echo "STOP: $2 is not the size of the card"; return 1; }
  (umask 077; sha256sum -- "$2" > "$2.sha256") || return 1
  echo "BACKUP OK: now run check_card $2 $1"
}
```

Shut the board down with `poweroff` on the **board**, wait a few seconds, and unplug its power.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before `poweroff`.

Keep ground connected until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)). Put the card in the PC's reader and find its name as for flashing.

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

Stop the audio first, or expect drop-outs until the reboot: copying, checking and installing the bundle load the board's CPU and memory.

Download `bosphorus-X.Y.Z.raucb` and its `.sha256` file from the [Releases page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases). One bundle serves both boards.

Note the release's full build ID from its **Build ID** line, such as `4.1.0+0123456789ab`.

A release page without that line shows its tag's commit beside the tag. The build ID is then `X.Y.Z+` and the first 12 characters of that commit.

On the **PC**, in the download folder, make a new folder for this release and copy both files into it. The copy runs only when the folder was made.

On Linux or macOS:

```sh
ssh bosphorus mkdir /data/update-X.Y.Z && scp bosphorus-X.Y.Z.raucb bosphorus-X.Y.Z.raucb.sha256 bosphorus:/data/update-X.Y.Z
```

In Windows PowerShell:

```powershell
ssh bosphorus mkdir /data/update-X.Y.Z; if ($LASTEXITCODE -eq 0) { scp bosphorus-X.Y.Z.raucb bosphorus-X.Y.Z.raucb.sha256 bosphorus:/data/update-X.Y.Z }
```

`bosphorus` is the ssh shortcut from [First boot](../entry/first-boot.md#a-shortcut-for-later); `root@ETH0_ADDRESS` works too. `mkdir` refuses a folder that exists: remove an old attempt first.

If `scp` stops with a message about `sftp-server`, run it again with `scp -O`. Windows 10 and 11 have `ssh` and `scp` in PowerShell, as the "OpenSSH Client" feature.

## 4. Check and install

On the **board**, over SSH or on the SK's J15 console, paste this block.

Its install ends in a reboot: on a PB2, no TX or pulled-up RX may be on the header ([why](../entry/first-boot.md#the-serial-adapter-optional)).

It defines one command and runs nothing yet:

```sh
install_bundle() {  # install_bundle BUILD: check the bundle of that build, then install the same file
  local v b want m info
  v=${1%%+*}; b=/data/update-$v/bosphorus-$v.raucb
  want=$(cut -d ' ' -f 1 "$b.sha256") || { echo "STOP: no $b.sha256"; return 1; }
  echo "$want" | grep -qx '[0-9a-f]\{64\}' || { echo "STOP: no checksum in $b.sha256"; return 1; }
  [ "$(sha256sum "$b" | cut -d ' ' -f 1)" = "$want" ] || { echo "STOP: checksum does not match"; return 1; }
  m=$(mktemp -d) || return 1
  mount -t squashfs -o ro,loop "$b" "$m" || { rmdir "$m"; echo "STOP: $b is not a bundle"; return 1; }
  info=$(cat "$m/manifest.raucm"); umount "$m" && rmdir "$m"
  echo "$info" | grep -qx compatible=pocketbeagle2-am62x || { echo "STOP: not a bundle for this board"; return 1; }
  v=$(echo "$info" | sed -n 's/^version=//p')
  [ "$v" = "$1" ] || { echo "STOP: the bundle is $v, not $1"; return 1; }
  echo "READY: $1"
  rauc install "$b" && echo "INSTALLED: rebooting" && reboot
}
```

Then run it with the build ID you noted:

```sh
install_bundle BUILD
```

Each run checks the file against its checksum, this board and the exact build, then installs that same file.

RAUC checks the signature and the board before it writes to the slot. The board reboots only when the install succeeded.

The block reads the bundle's manifest itself. `rauc info` cannot on a PB2: it asks for more memory than the board has.

On an error the board stays on the running slot, which the install never touches. The spare slot may then be half written: do not switch to it by hand.

Save the message and `rauc status`, then try again or ask for [help](../entry/help.md).

> **To be verified on hardware:** `install_bundle` on both boards.

## 5. After the reboot

Log in again. The new slot accepts the password `root`. If `root` is refused, the board may have fallen back to the old slot: log in with your old password.

Before anything else, see where the board landed, and compare with step 1 and the build ID you noted:

```sh
grep '^BUILD_ID=' /etc/os-release
rauc status | grep 'Booted from'
cat /run/bootgood
```

| `BUILD_ID` and booted slot | Meaning | Do |
|---|---|---|
| exactly the build you installed, on the other slot | the update is running | change the password now, then read the verdict below |
| the old build, on the old slot | the new slot failed and the board fell back | read [Recover](../entry/recover.md) |
| any other pair | unexpected | stop; keep the session open and ask for [help](../entry/help.md) |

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
| A wrong or broken file | `install_bundle` prints `STOP`; nothing changed |
| An install error | the board stays on the running slot; the spare may be half written |
| The new slot is unhealthy, or gives no verdict | 150 s after the watchdog starts, it checks the verdict. While the old slot has attempts left, it saves evidence for up to 20 s and restarts; the boot order may try the new slot again before it falls back. See [Recover](../entry/recover.md) |
| The new slot is `uncommitted`, or the other slot has no attempts left | the board stays up, even if the failing slot still has attempts; see [Recover](../entry/recover.md) |
| The new slot works but you want the old one | see [Recover: go back by choice](../entry/recover.md#go-back-by-choice) |
| A second update | it overwrites the spare slot, and with it the old release you could fall back to |

The update replaces the root slot only. The boot loaders stay as they are; a broken boot loader needs the card flashed again.

## Reference

The [boot script](../../res/ab/pb2-boot.cmd.in) picks the slot. [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) judges the boot, and [`S04watchdog`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S04watchdog) restarts an unhealthy one. RAUC's settings are in [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf).

The [redundant boot environment](../../res/uboot/pb2-ab-env.sh) is a loader prerequisite. The earlier MYIR prototype does not establish this workflow on [MYIR](../boards/myir-am62x.md).
