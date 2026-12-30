# The Ethernet PHY at boot

**Level: Developer**

The PHY is the Ethernet chip that drives the cable. On a PocketBeagle 2 it sits on the cap, the plug-in Ethernet board; on an SK, on the board itself.

The image knows two PHYs: TI's DP83867 and Realtek's RTL8211F. In 4.1.0 only the DP83867 is supported.

The RTL8211F is untested on hardware. Its support comes with 4.1.1.

At each boot the board compares the PHY that Linux reports with the device tree, the file that describes the board. The Ethernet audio port opens only on a match.

Change a cap only with the power off: once Linux has read the right PHY ID, it does not compare it again before the next boot.

## If the PHY is refused

Ethernet stays closed. The USB network and its login do not depend on it.

**1. Log in over USB** ([Linux PC](../linux-hosts.md#log-in-over-usb)). The board may first restart up to three times, after 150 s each. Leave the power on.

**2. Ask what is wrong:**

```sh
avb-phy.sh status
```

| Line | Meaning | Do |
|---|---|---|
| `DP83867 (2000a231) by the device tree, no other chip reported` | match, as far as Linux knows | nothing |
| `DP83867 (2000a231) read from the chip, …` | match: the device tree names no PHY, as on the SK's TDM8 trees | nothing |
| `no PHY attached: …: REFUSED` | the port is closed, or no PHY answered when it opened | read `dmesg`, below |
| `wrong setting: …: REFUSED` | the device tree is for the other PHY | correct the setting, below |
| `unknown PHY: …: REFUSED` | this image has no settings for the PHY | ask for [help](../entry/help.md) |

For `no PHY attached`, look for `not read at probe` in `dmesg`. With it, the PHY is absent or late: it did not give its ID when the driver started.

Check the cap's seat, with the power off. Then compare the cap's revision with the table below: the setting must name that cap's file.

With the boot script of 4.1.1 or later the line also says how the tree was chosen: by name, by the cap, or as the default ([which tree](two-phys.md#which-tree-a-card-boots)).

On a PocketBeagle 2 it also gives the PHY ID the script read from the cap, such as `2000:a231`.

If the slot could not load the tree you named, the board runs with the default one. That goes to the system log as a warning.

**3. Look for your board's file in both slots**, with [these commands](two-phys.md#name-a-tree-by-hand). One setting counts for both.

| Board | U-Boot variable | File |
|---|---|---|
| PocketBeagle 2 with the DP83867 cap (rev B) | `pb2_dtb` | `k3-am62-pocketbeagle2-ethcap.dtb` |
| PocketBeagle 2 with the RTL8211F cap (rev D), untested on hardware | `pb2_dtb` | `k3-am62-pocketbeagle2-ethcap-revd.dtb` |
| SK, its own Ethernet port | `sk_dtb` | `k3-am625-sk-usb.dtb` |

**4. Set it, only if both slots hold the file.** If one does not, or you are unsure, write a new card with 4.1.1 or later instead.

A card written with 4.1.0 or older cannot start a slot without the file, even after an update.

One written with 4.1.1 or later takes the default tree.

For the PocketBeagle 2 with rev B:

```sh
fw_setenv pb2_dtb k3-am62-pocketbeagle2-ethcap.dtb
reboot
```

**What a match does not prove.** Linux copies the device tree's ID. The PHY's driver then asks the chip ([the PHY ID check](phy-id-check.md)).

The two caps' PHYs have different addresses, so with the other cap's tree the chip may not answer. Then nothing can name it.

With rev B's tree, a port that is still open then shows a match and does not work.

**When both names appear.** Only if the other chip answers at the tree's address, and gives the same ID more than once. Otherwise the line is `no PHY attached`.

## The slot after a refusal

```mermaid
flowchart TD
    A[Slot A refuses the PHY] -->|up to three restarts| B[Slot B starts]
    B -->|PHY matches| Good[B marked good, Ethernet works]
    B -->|PHY refused| Up[The board stays up on B: no Ethernet, USB login works]
```

*A refused PHY is a failed boot like any other ([Recover](../entry/recover.md#unhealthy-boot)).*

The slot is not marked good, so the watchdog restarts the board 150 s into each boot. The saved verdict gives the refusal.

After up to three failed boots, about eight minutes, the other slot starts. Do not pull the power in between.

Both slots use the same setting, each with its own file of that name. If both files are for the wrong PHY, both slots refuse.

The board then stays up on the last slot. It also stays up at the first refusal if the other slot has no attempts left.

## The gPTP latency

gPTP is the network clock. Its timestamps are taken inside the processor, so the PHY's delay is added, for each speed.

| File in `/etc/avb/phy` | Measured | 1000 Mb/s | 100 Mb/s |
|---|---|---|---|
| [`2000a231.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/phy/2000a231.conf), DP83867 | yes, as in 4.0 | 209 ns | 426 ns |
| [`001cc916.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/phy/001cc916.conf), RTL8211F | no | 0 | 0 |

With `#@measured no`, gPTP starts with a warning: expect a constant time offset.

**Your own gPTP file.** Copy `/etc/avb/flexptpd.conf` to `/data/etc/avb/`, which updates do not touch. Name it in [`local.env`](../medium/settings.md):

```sh
AVB_GPTP_CONF=/data/etc/avb/flexptpd.conf
```

Keep its `#@phy-latency` line to get the PHY's latency. A latency the file sets itself is used too, and the log warns once.

A copy of the 4.0 file has no such line. It carries the DP83867's latency to any PHY.

## Modify

Changes inside a slot are lost with the next update. Make them in the sources.

- **Latency:** measure both speeds as `2000a231.conf` describes. Write the two `ptp latency` lines and `#@measured yes`.
- **A new PHY:** follow [the list for another PHY](two-phys.md#a-new-phy). Its latency file goes into [`post-build.sh`](../../br2-external/board/bb-pocketbeagle2/post-build.sh) too.

Nothing is stored. `S95avb` runs the check each time it admits the port, and `avb-gptp.sh` each time gPTP starts.

## Impact of a change

**What can break.** A wrong latency moves this board's clock against every other device. A PHY missing from `name_of` closes the port on its boards.

**What to retest.** On the build host:

```sh
for t in phy-name gptp-start avb-early boot-chain; do
	sh validation/pb2-tsn/test-$t.sh || break
done
```

On a board, compare `milan-dp -g` with a reference clock at both speeds.

**How to undo.** Install the earlier release, or revert the change and rebuild.
