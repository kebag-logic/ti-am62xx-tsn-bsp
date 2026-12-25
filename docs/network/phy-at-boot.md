# The Ethernet PHY at boot

**Level: Developer**

One image can run on boards with different Ethernet PHYs. At each boot the board names its PHY, or refuses it, and gives gPTP that PHY's latency.

Two PHYs are supported: TI's DP83867 and Realtek's RTL8211F. The RTL8211F is untested on hardware, and its latency is not measured.

```mermaid
flowchart TD
    Open[S95avb opens eth0] --> Check[avb-phy.sh check]
    Check -->|same PHY| Start[Queues, gPTP and streams start]
    Start --> Good[Slot marked good, setting kept in /data]
    Check -->|another PHY| Wrong[eth0 closed, USB and login stay]
    Check -->|unknown PHY| Bad[Slot not good, normal rollback]
    Wrong --> Before{Who had a good boot with this setting?}
    Before -->|nobody, or this same build| Without[Slot marked good without the AVB port]
    Before -->|only another build, or /data not there| Bad
```

*A wrong setting or a changed cap keeps the board reachable. A faulty update still rolls back.*

## Read the PHY

On the board:

```sh
avb-phy.sh status
```

| Line | Meaning |
|---|---|
| `DP83867 (2000a231), driver TI DP83867` | the device tree and the chip agree |
| `DP83867 (2000a231) by the device tree, no PHY device to compare yet` | the PHY has not answered, or the kernel has not made it |
| `wrong setting: the device tree is for the DP83867 (2000a231), the board has the RTL8211F (001cc916)…` | the board loaded another board's device tree |
| `unknown PHY: the device tree names …` | the image has no settings for that PHY |

The last two end with `REFUSED` and exit code 1. At boot they also go to the system log and the kernel log. `S95avb status` prints the same line.

[`avb-phy.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-phy.sh) compares two IDs: the one in the device tree, and `phy_id` in sysfs. It reads and writes no PHY register.

The kernel copies the tree's ID to `phy_id` without asking the chip. The two differ only once a driver has read another ID from it.

## Correct a wrong setting

U-Boot's `pb2_dtb` (PocketBeagle 2) or `sk_dtb` (SK) names the device tree file in the slot's `/boot`.

Log in over USB, set it to the file for your board, then reboot. For the SK's own Ethernet port:

```sh
fw_setenv sk_dtb k3-am625-sk-usb.dtb
```

## The slot after a wrong setting

Another slot cannot correct a setting. So [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) marks the slot good without the AVB port, and the board does not restart in a loop.

A faulty update could misread a good PHY and look the same.

So each good boot with the port adds a line to `/data/.good-phy-settings`: the build, the PHY ID and the board model.

| Good boots with this setting | What it means | The slot |
|---|---|---|
| none | the setting never worked here | good, without the port |
| by this same build | the build reads the PHY right, so the cap was changed | good, without the port |
| only by another build | the update is suspect | not good: the [normal rollback](../build/safe-update.md) runs |

`/run/bootgood.why` says why a slot is not good.

If the cap was changed together with an update, the board rolls back once. The earlier build then stays up.

Without `/data` nothing is known of earlier boots, so the slot is not marked good either.

**One limit.** Releases before 4.1.0 kept no setting. The protection starts at the board's first good boot with 4.1.0.

## The gPTP latency

The network clock's timestamps are taken inside the processor. The PHY adds a delay between that point and the cable, different for each PHY and each speed.

`avb-gptp.sh` replaces the line `#@phy-latency` of [`flexptpd.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/flexptpd.conf) with the PHY's file from `/etc/avb/phy`. The result is `/run/avb/flexptpd.conf`.

| File | 1000 Mb/s | 100 Mb/s |
|---|---|---|
| [`2000a231.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/phy/2000a231.conf), the DP83867 | 209 ns | 426 ns |
| [`001cc916.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/phy/001cc916.conf), the RTL8211F | not measured, 0 | not measured, 0 |

The DP83867's values and commands are those of 4.0.x. With the RTL8211F, gPTP starts with a warning: expect a constant time offset until the latency is measured.

gPTP does not start without a file for the PHY. An `AVB_GPTP_CONF` file without the `#@phy-latency` line is used as it is.

## Modify

**Set a measured latency.** Measure at both speeds, as the comments in `2000a231.conf` describe. Write the two `ptp latency` lines in the PHY's file and remove its `NOT MEASURED` paragraph.

**Add a PHY.** Add its ID to `name_of` in `avb-phy.sh`, add its file in `/etc/avb/phy`, and list that file in [`post-build.sh`](../../br2-external/board/bb-pocketbeagle2/post-build.sh).

## Impact of a change

**What can break.** A wrong latency moves this board's clock against every other device, and so its audio. A PHY missing from `name_of` closes the AVB port on its boards.

**What to retest.** On the build host:

```sh
sh validation/pb2-tsn/test-phy-name.sh
sh validation/pb2-tsn/test-gptp-start.sh
sh validation/pb2-tsn/test-boot-chain.sh
```

On a board, compare `milan-dp -g` with a reference clock at both speeds.

**How to undo.** Install the earlier release, or revert the file and rebuild. The kept settings need no change.
