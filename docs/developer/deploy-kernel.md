# Try a kernel or device tree

**Level: Developer**

A kernel or device tree change cannot go on a running slot. It goes on the *spare* slot of the card, the root partition the board did not boot from.

The running slot stays as it was, so it is the way back.

```mermaid
flowchart LR
    Running[Boot from the good slot] --> Stage[Stage on the spare: back up, send, verify]
    Stage --> Select[Select the spare, reboot]
    Select --> Test[Test]
    Test --> Back[Select the good slot, reboot]
    Back --> Undo[rollback-slot: restore the spare's files]
```

*A kernel trial. The staging never changes which slot boots.*

Start from [Build and deploy one piece](build-one-piece.md): it defines `BOARD` and `HOST`. This page covers the PB2 and the SK; the MYIR board is [at the end](#myir-kernel).

## Before you start

The card must be a factory A/B card, with both root slots populated. Copy the whole card first ([Restore a saved card](../entry/recover.md#restore-a-saved-card)).

Stop other updates while a trial is staged. An update writes to the spare too, over your staged files.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before a deploy, a rollback or any reboot.

Keep ground connected until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

## Build

```sh
make dev-kernel BOARD=pb2
```

This builds `linux/arch/arm64/boot/Image.gz`, both boards' device trees and the modules, in PB2's module stage. Allow minutes. The SK uses the same kernel: `BOARD=sk` builds the same files.

The first build runs the offline configuration phase. After a change to the config inputs or `KL_DEVELOPER`, run `make dev-config BOARD=pb2`: it replaces `linux/.config`.

A whole `dev-kernel` leaves checksums beside the module stage: of the image, both device trees and every module.

After a build that stopped, run `dev-kernel` again: the deploy refuses a set without them.

For a device tree alone, `make dev-dtb BOARD=pb2` takes seconds with a prepared tree. It checks the tree against the board's PHY.

Check `git status` after building trees. The device trees go to `res/tdm8-pb2/` and `res/tdm8-sk/`, where some PB2 ones are tracked: keep locally built ones out of commits.

## Stage on the spare

```sh
make deploy-kernel BOARD=pb2 HOST=bosphorus
```

`deploy-dtb` with the same arguments sends the device tree alone. Both end with `staged on /dev/mmcblk1pN only, boot selection unchanged`.

On the board, [`dev-remote.sh`](../../tools/dev-remote.sh) finds the spare from the boot arguments and the mounted root, and refuses when they disagree. It refuses a spare that is mounted or empty.

It saves the spare's old files to `.bsp-previous` on that slot. For a kernel, it checks every sent file against the build's checksums before it replaces any.

For a device tree alone, it checks only that the file is not empty.

The kernel's module release must match a module folder already on the spare. Otherwise it refuses: use a spare with the same release.

`KL_DEVELOPER=1` changes the module release (`-dev`), so the deploy refuses a [developer kernel](trace-kernel.md) on a release card. Put that kernel on a [bench card](build-image.md) instead.

## Boot the spare and test

Staging leaves the boot order alone. Select the spare as in [Go back by choice](../entry/recover.md#go-back-by-choice):

```sh
ssh bosphorus 'rauc status mark-active other && reboot'
```

> **To be verified on hardware:** selecting the other slot with `rauc status mark-active other`, both ways, on both boards.

After the boot, `rauc status` names the slot the board booted from: it must be the spare. Then wait for `cat /run/bootgood` and repeat [First sound](../entry/first-sound.md).

An unhealthy boot is restarted in the other slot while that slot has attempts left ([How the board picks a slot](../entry/recover.md#how-the-board-picks-a-slot)).

So a bad kernel usually returns you to the good slot by itself.

## Go back

From the spare, select the good slot again: the same `mark-active other` command, then reboot.

From the good slot, put the spare's files back:

```sh
make rollback-slot BOARD=pb2 HOST=bosphorus
```

It prints `restored mmcblk1pN`. A new trial refuses to stage until this ran: `rollback-slot first`.

`rollback-slot` restores the saved files on the spare only. It never changes the boot order and cannot bring back an earlier release.

## If staging or rollback stopped

Stay on the good slot. An ordinary failure removes its own upload. Power loss can leave files on the spare.

1. With updates stopped, find the spare from the boot slot and root device. Inspect it offline. Leave `.bsp-previous` intact. Remove a `.bsp-upload.*` folder once you know it belongs to the stopped transfer.
2. Unmount the spare. If a matching backup exists, run `rollback-slot` from the good slot. Retry it even if the spare lacks `boot/Image.gz` after a stopped move.
3. Check the image, device tree and modules against the card copy before another trial. If unsure, write the card copy back before booting the spare.

A boot loader failure is outside this procedure: the loaders are not on a root slot. It may need the card flashed again ([Recover](../entry/recover.md)).

## Impact

**What can break.** A kernel that does not boot, a device tree that loses Ethernet or audio, modules that do not load.

None of these touches the good slot.

**What to retest.** The boot verdict, then [First sound](../entry/first-sound.md). For a device tree change, also the part it describes: the PHY link, the USB gadget or the audio pins.

**How to undo.** Boot the good slot and run `rollback-slot`. If the spare's state is unclear, write the saved card back.

A lasting kernel change goes into the BSP's patches or shim and a new image ([Build your own card](build-image.md)).

PB2 and SK have most drivers built in, the USB gadget's included. A change to one of those needs this page, not a module deploy.

## MYIR kernel

The MYIR board has no slot deploy yet. It needs its vendor device tree, here `vendor.dtb`, and an existing extlinux card. Use a separate checkout for it.

```sh
make dev-kernel BOARD=myir BASE_DTB=vendor.dtb
make deploy-kernel BOARD=myir EXTLINUX=yes HOST=TARGET
```

Back up the boot files, menu and matching modules first. The deploy checks the MYIR RAUC identity, then calls the [legacy deploy phase](../../build-tdm8-uac2.sh).

It changes the menu default. To go back, select `linux` at the console and restore the backups.

The MYIR `stage` phase reuses the first extlinux append line, or falls back to the [script defaults](../../build-tdm8-uac2.sh). Check the [console and boot switches](../boards/myir-am62x.md#find-the-console-and-boot-medium) and the root partition before booting.

`make kernel-myir BASE_DTB=vendor.dtb` builds the MYIR kernel outside the image chain. It reconfigures `linux/`, so run `make kernel` after it for the PB2 and SK.

For an offline build leave `BOARD` unset: a `BOARD` that answers SSH gives its own kernel configuration ([configuration map](../build/config-map.md)).
