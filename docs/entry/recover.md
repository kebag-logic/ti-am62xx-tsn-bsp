# Recover

**Level: Entry**

This page gets a board working again after an update or a bad boot. Find your situation in the table, then read only its section.

| Situation | Section |
|---|---|
| `rauc install` printed an error | [Install refused](#install-refused) |
| The new slot says `unhealthy`, or the board keeps restarting | [Unhealthy boot](#unhealthy-boot) |
| The new slot says `uncommitted` | [Uncommitted boot](#uncommitted-boot) |
| The new slot works, but you want the old release back | [Go back by choice](#go-back-by-choice) |
| Neither slot starts | [No slot starts](#no-slot-starts) |

## How the board picks a slot

```mermaid
flowchart LR
    Order{First slot in the boot order with attempts left} -->|A or B| Trial[Take one attempt and boot it]
    Order -->|None left| Reset[Give both slots 3 attempts, restart] --> Order
    Trial --> V{Verdict}
    V -->|good| Keep[Attempts refilled: slot kept]
    V -->|uncommitted| Stay[Stays up: investigate]
    V -->|unhealthy or none| Other{Other slot has attempts}
    Other -->|Yes| Restart[Restart] --> Order
    Other -->|No| Stay
```

*Each slot has 3 attempts. A good boot refills them; a failed one spends one.*

The boot loader keeps a boot order and an attempt count per slot. A new install goes first in the order.

After boot, a health check runs for up to 90 s. At 150 s after the watchdog starts, it checks the verdict.

An unhealthy boot, or one with no verdict, is restarted if the other slot has attempts left.

## Install refused

The board still runs the old slot, which the install never touches. Read the error, check the free space on `/data`, then run `install_bundle` of [Update safely](../build/safe-update.md#4-check-and-install) again.

Never reboot hoping the spare slot is usable after a failed install. A partly written spare is not a fallback.

## Unhealthy boot

The board handles this on its own. It restarts the new slot until its attempts are spent, then boots the old slot.

Before each restart it tries to save the evidence on `/data`, for up to 20 s. Once the board is up again, log in and read it.

On the **board**:

```sh
grep '^BUILD_ID=' /etc/os-release
rauc status
cat /data/log/failed-boot/*/verdict
```

`BUILD_ID` shows the old release again. Each `verdict` file names the check that failed and the version that failed it. The three newest failed boots are kept.

The save is skipped when `/data` is not writable or has less than 32 MiB free. Then no folder appears, and that boot's log is gone: `/var/log` does not survive a reboot.

To see the reason live on an SK, log in on its serial console during the failing boot, before the watchdog's verdict check, 150 s after it starts. Then run `cat /run/bootgood.why`.

On a PB2, do not: the watchdog restarts the board with the leads on, which can damage it ([First boot](first-boot.md#the-serial-adapter-optional)). Read the saved evidence after the restart instead.

A boot with no verdict at all may have no reason file.

Keep those files for a [problem report](help.md#report-a-problem). Do not install the same bundle again until you know the cause.

If the other slot has no attempts left, the board stays up on the failing slot instead of restarting, even if that slot still has attempts.

Read `/run/bootgood.why` over SSH, or on the SK's J15 console.

If the saved verdict names the Ethernet PHY, [correct the device tree setting](../network/phy-at-boot.md#if-the-phy-is-refused).

On a PB2, connect no TX and no pulled-up RX: this slot is unhealthy and is never marked good. Only a confirmed passive RX may watch its console ([why](first-boot.md#the-serial-adapter-optional)).

## Uncommitted boot

The slot is healthy, but nothing could mark it good. The watchdog leaves it running, so you keep your login.

Do not reboot yet: each reboot spends one of its attempts. Collect these, then ask for [help](help.md):

```sh
rauc status
cat /run/bootgood
grep bootgood /var/log/messages
```

## Go back by choice

The new release boots and is healthy, but you prefer the old one. The old slot is still on the card until the next update overwrites it.

```mermaid
flowchart LR
    Working[Unwanted build] --> Spare{Old slot still intact}
    Spare -->|Yes| Select[Select the old slot, reboot, verify]
    Spare -->|No| Restore[Flash a saved card or an older image]
    Select --> Shared[Recheck the shared settings on /data]
    Restore --> Shared
```

*Going back by choice. Both slots share `/data`.*

> **To be verified on hardware:** selecting the previous slot with `rauc status mark-active other`, both ways, on both boards. Until then, a saved card is the safer way back.

First check that the spare is the slot you noted as working before the update. No install may have written to it since. If unsure, restore a saved card.

RAUC can mark the other slot active, so that the next boot starts it.

On the **board**, over SSH or on the SK's J15 console; on a PB2, no TX or pulled-up RX on the header ([why](first-boot.md#the-serial-adapter-optional)):

```sh
rauc status mark-active other && reboot
```

After the reboot, check `BUILD_ID`, `rauc status`, `cat /run/bootgood` and the sound, as after an update. The old slot has its own root password, the one you last set there.

Each entity model keeps its controller settings in its own file on `/data`, so an old release with another model finds its own. Releases with one model share one file.

Files in `/data/etc/avb`, such as `local.env`, are shared: a change made under the new release applies to the old one too.

The `make rollback-slot` developer target does **not** do this. It restores development files on the spare slot and never changes the boot order.

### Restore a saved card

If you copied the card before the update, write that copy back with the commands of [Flash on Linux](../FLASH.md#2-flash-on-linux). On the **PC**, find the card as there, then write:

```bash
flash_card card-backup-1.img /dev/sdX
```

Remove the card and insert it again. Its name can change, so list the disks again and use the name you see now:

```bash
lsblk -d -o NAME,SIZE,MODEL,TRAN
check_card card-backup-1.img /dev/sdX
```

A card smaller than the copy is refused before anything is written.

The card then holds both slots and `/data` as they were at the copy. Settings made since then are lost.

Without a copy, flash the older release's image: that starts a fresh `/data` and loses all its settings.

## No slot starts

Watch the serial console ([First boot](first-boot.md#3-log-in)). The boot loader prints a `BOOTCHOOSER:` line naming the slot it boots and the attempts left.

On a PB2, watch only through a confirmed passive RX, never with TX or a pulled-up RX on: the board restarts during this ([First boot](first-boot.md#the-serial-adapter-optional)).

When both slots have spent their attempts, the boot loader gives each 3 again and restarts. A board that never reaches that line has a boot loader problem.

A broken boot loader needs the card flashed again, from a saved copy or a release image. A release update never writes the boot loaders.

If neither works, try another card. Then report the console output with [Help](help.md).
