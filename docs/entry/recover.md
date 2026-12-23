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

After boot, a health check runs for up to 90 s. At 150 s after the watchdog starts, an unhealthy boot is restarted, if the other slot has attempts left.

## Install refused

Nothing changed: the board still runs the old slot. Read the error, then check the file pair, free space on `/data` and the bundle version as in [Update safely](../build/safe-update.md#4-check-and-install).

Never reboot hoping the spare slot is usable after a failed install. A partly written spare is not a fallback.

## Unhealthy boot

The board handles this on its own. It restarts the new slot until its attempts are spent, then boots the old slot.

Before each restart it saves the evidence on `/data`. Once the board is up again, log in and read it.

On the **board**:

```sh
grep '^BUILD_ID=' /etc/os-release
rauc status
cat /data/log/failed-boot/*/verdict
```

`BUILD_ID` shows the old release again. Each `verdict` file names the check that failed and the version that failed it. The three newest failed boots are kept.

Keep those files for a [problem report](help.md#report-a-problem). Do not install the same bundle again until you know the cause.

If the old slot also has no attempts left, the board stays up on the failing slot instead of restarting. Log in over the serial console and read `/run/bootgood.why`.

## Uncommitted boot

The slot is healthy, but nothing could mark it good. The watchdog leaves it running, so you keep your login.

Do not reboot yet: each reboot spends one of its attempts. Collect `rauc status`, `/run/bootgood` and the system log, then ask for [help](help.md).

```sh
rauc status
logread | grep bootgood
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

RAUC can mark the other slot active, so that the next boot starts it. On the **board**:

```sh
rauc status mark-active other && reboot
```

After the reboot, check `BUILD_ID`, `cat /run/bootgood` and the sound, as after an update.

> **To be verified on hardware:** selecting the previous slot with `rauc status mark-active other`, from slot A to B and from B to A, on both boards.

The old slot has its own root password, the one you last set there. Both slots read the same `/data`: a new release's setting can affect the old one.

The `make rollback-slot` developer target does **not** do this. It restores development files on the spare slot and never changes the boot order.

### Restore a saved card

If you copied the card before the update, flash that copy back. On the **PC**, set `card` as in [Flash the card](../FLASH.md#2-flash-on-linux):

```sh
sudo dd if=bosphorus-backup.img of="$card" bs=4M conv=fsync status=progress && sync && echo "RESTORE OK"
```

The card then holds both slots and `/data` exactly as they were. Without a copy, flash the older release's image: that starts a fresh `/data` and loses its settings.

## No slot starts

Watch the serial console ([First boot](first-boot.md#3-log-in)). The boot loader prints a `BOOTCHOOSER:` line naming the slot it boots and the attempts left.

When both slots have spent their attempts, the boot loader gives each 3 again and restarts. A board that never reaches that line has a boot loader problem.

A broken boot loader needs the card flashed again, from a saved copy or a release image. A release update never writes the boot loaders.

If neither works, try another card. Then report the console output with [Help](help.md).
