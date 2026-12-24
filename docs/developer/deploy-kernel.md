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

A device tree alone has no such sums. The deploy checks it against the board's PHY before sending, and the board checks only that it is not empty.

When you need the checksum comparison, deploy the whole kernel.

The kernel's module release must match a module folder already on the spare. Otherwise it refuses: use a spare with the same release.

`KL_DEVELOPER=1` changes the module release (`-dev`), so the deploy refuses a [developer kernel](trace-kernel.md) on a release card. Put that kernel on a [bench card](build-image.md) instead.

## Boot the spare and test

Staging leaves the boot order alone. Keep the board on a network you control for the trial: the spare slot may still accept the factory password `root` over SSH ([why](../entry/first-boot.md#4-change-the-password)).

Select the spare as in [Go back by choice](../entry/recover.md#go-back-by-choice):

```sh
ssh bosphorus 'rauc status mark-active other && reboot'
```

> **To be verified on hardware:** selecting the other slot with `rauc status mark-active other`, both ways, on both boards.

After the boot, check where the board landed and its verdict. The verdict file appears once the boot check has decided:

```sh
ssh bosphorus 'rauc status | grep "Booted from"; cat /run/bootgood'
```

It must name the spare. If that slot still takes the password `root`, run `passwd` there first.

Test only on `good`: then repeat [First sound](../entry/first-sound.md). For `unhealthy` or `uncommitted`, follow [Unhealthy boot](../entry/recover.md#unhealthy-boot) or [Uncommitted boot](../entry/recover.md#uncommitted-boot).

An unhealthy boot is restarted in the other slot while that slot has attempts left ([How the board picks a slot](../entry/recover.md#how-the-board-picks-a-slot)).

So a bad kernel usually returns you to the good slot by itself.

## Go back

From the spare, select the good slot again: the same `mark-active other` command, then reboot.

After that reboot, check that `rauc status` names the good slot again. From there, put the spare's files back:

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

The MYIR board has no slot deploy yet: the deploy writes into the card it runs from.

It needs its vendor device tree, here `vendor.dtb`, and an existing extlinux card. Use a separate checkout for it.

Build first:

```sh
make dev-kernel BOARD=myir BASE_DTB=vendor.dtb
```

Before the deploy, check these on the board, and stop on any mismatch. The [legacy deploy phase](../../build-tdm8-uac2.sh) assumes all of them.

| Check | Why |
|---|---|
| The boot partition is `/dev/mmcblk1p1` | the deploy mounts that device, fixed in the script |
| The first `append` line of `extlinux/extlinux.conf.orig` names the right `root=`; with no `.orig` yet, that of `extlinux.conf` | every new menu entry reuses it |
| `Image.gz` and the stock device tree under `ti/` are on that partition | the `linux` entry, your way back, boots them |
| The serial console works ([console and boot switches](../boards/myir-am62x.md#find-the-console-and-boot-medium)) | you pick a menu entry there |

Then back up the card, or at least its boot partition and the modules folder of the kernel release you build.

```sh
make deploy-kernel BOARD=myir EXTLINUX=yes HOST=TARGET
```

The deploy checks the MYIR RAUC identity.

It then copies the kernel and tree to the boot partition, unpacks the modules over those of the same release, and writes a new menu with `tdm8` as the default.

The `stage` phase's fallback command line does not apply to this deploy. To go back, select `linux` at the console and restore the backups.
