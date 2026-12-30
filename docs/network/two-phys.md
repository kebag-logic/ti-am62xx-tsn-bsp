# Two Ethernet PHYs, one image

**Level: Developer**

One kernel image has the drivers for two Ethernet PHYs: TI's DP83867 and Realtek's RTL8211F.

The device tree names the PHY on the board. The PocketBeagle 2's Ethernet Cap rev B and the SK-AM62B-P1 both have the DP83867.

The Ethernet Cap rev D has the RTL8211F ([rev D's tree](../integrator/porting-rtl8211f.md#the-ethernet-cap-rev-d)).

**In 4.1.0 only the DP83867 is supported.** The RTL8211F's driver and rev D's tree are in the image, untested on hardware. Support comes with 4.1.1.

```mermaid
flowchart TD
    Set{Does pb2_dtb or sk_dtb name a tree?} -->|yes| User[That tree]
    Set -->|no, PocketBeagle 2| Cap{Rev D's PHY ID at MDIO address 1?}
    Set -->|no, SK| Def[The default tree]
    Cap -->|yes| RevD[Rev D's tree]
    Cap -->|no| Def
    User --> File{Does the slot have it, as a device tree?}
    RevD --> File
    File -->|no| Def
    File -->|yes| ID{PHY ID in the tree}
    Def --> ID
    ID -->|2000.a231| DP[DP83867 driver]
    ID -->|001c.c916| RT[RTL8211F driver]
```

*A user's setting comes first, then the fitted cap, then the default. The tree names the PHY, and its ID picks the driver.*

## Why the tree names the PHY

With an ID in the tree, the kernel creates the PHY without reading it. It then holds the PHY's own reset line and gives it the delays that PHY needs.

Without one, the kernel reads the ID before it drives that line, so the PHY may still be in reset.

It reads the ID from the first `compatible` string only.

A Clause 22 string after it changes nothing for the kernel. The DP83867's trees have one; the RTL8211F's binding allows the ID alone.

## Which tree a card boots

| Your card and cap | What to do |
|---|---|
| A new card, written with 4.1.1 or later, cap rev B or rev D | nothing: the boot script finds the cap |
| A card written with 4.1.0 or older, also when updated, cap rev B | nothing |
| A card written with 4.1.0 or older, also when updated, cap rev D | write a new card, or [name the tree](#name-a-tree-by-hand) once both slots hold it |
| Any card, cap rev C | [name the tree](#name-a-tree-by-hand) once both slots hold it |

An update replaces a slot, not the boot script. So an updated card keeps its old script, which cannot look for the cap.

### Name a tree by hand

**First make sure that both slots hold the file.** One setting counts for both.

An older boot script cannot start a slot without the file. Your way back from a bad update would be gone.

Over USB, list the running slot's trees, then the other slot's:

```sh
ls /boot/*.dtb
grep -q rauc.slot=A /proc/cmdline && other=3 || other=2
mount -o ro /dev/mmcblk1p$other /mnt && { ls /mnt/boot/*.dtb; umount /mnt; }
```

> **To be verified on hardware:** the look into the other slot.

**If the file is missing from one list, or you are unsure, write a new card with 4.1.1 or later.** Do not set the name.

If both have it, name it and reboot. USB works with any cap's tree, so another cap's costs Ethernet only.

This command is for the Ethernet Cap rev D only. For [TDM8 wiring](../audio/tdm8-pb2.md), follow that page before you connect a wire.

```sh
fw_setenv pb2_dtb k3-am62-pocketbeagle2-ethcap-revd.dtb
reboot
```

`fw_setenv pb2_dtb`, without a value, removes the setting. The default or the found cap counts again.

**With [TDM8 wiring](../audio/tdm8-pb2.md) instead of a cap**, a wrong name can harm the board: the default tree drives pins that the wiring drives too.

| Board | U-Boot variable | Trees in the slot's `/boot` |
|---|---|---|
| PocketBeagle 2 | `pb2_dtb` | `k3-am62-pocketbeagle2-ethcap.dtb` (rev B, the default), `-ethcap-revc.dtb`, `-ethcap-revd.dtb` |
| SK-AM62B-P1 | `sk_dtb` | `k3-am625-sk-usb.dtb` (the default) |

**Old boot scripts store the default as a setting.** After the boot partition itself is updated, remove `pb2_dtb` once, or the script never looks for the cap.

### If the named file is missing or damaged

| Card written with | What its boot script does |
|---|---|
| 4.1.0 or older, also when updated since | restarts, at every attempt: that slot never starts, and USB never comes up |
| 4.1.1 or later | takes the slot's default tree if the file does not load or its header is wrong. Without a default too, it restarts, and the attempt counts |

**A limit:** the script checks the header only. Damage behind it, or a file cut short, can stay unseen: that slot may then not start.

### What Linux sees

The script of 4.1.1 and later adds these words to `/proc/cmdline`, and `avb-phy.sh` shows them. Without them, the card has an older script.

| Word | Values |
|---|---|
| `pb2.dtb_by=`, on the SK `sk.dtb_by=` | how the tree was chosen: `setting`, `cap`, `default` or `fallback` |
| `pb2.cap_id=`, not on the SK | the PHY ID read from the cap: `2000:a231` on rev B, `1c:c916` on rev D, `none` without an answer, `0:0` with the MDIO line held low, `unread` if not asked |

A word without a value: U-Boot's environment is nearly full. `avb-phy.sh` then says `not known`, and logs a warning. Remove variables you added.

## How the boot script finds the cap

The [boot script](../../res/ab/pb2-boot.cmd.in) reads the PHY's ID before it loads a tree. This U-Boot has no Ethernet driver, so the script clocks MDC and MDIO as GPIOs.

It only reads. Then it puts the two pads and GPIO0's directions back as they were.

**Nothing else may drive P2.01 (MDC) and P2.03 (MDIO) meanwhile.** Two outputs against each other can damage both boards.

With a tree named by hand, the script leaves these pins alone.

The ID decides. Rev D's tree is taken for `001c.c916` at address 1, where that tree has its PHY, read twice.

A wrong read among them gets a third try. No cap, no answer or another PHY give the default tree.

So does a U-Boot environment with no room for the script's own names. It then touches no pin.

Rev B and rev C have the same ID and address, so the script cannot tell them apart. Rev C's tree is named by hand.

One rev C has run on this tree and links at 1000 Mb/s full duplex. Audio on it is not tested yet.

The script has run on a rev C cap: it read the ID, took the default tree, then the tree named by hand.

**Rev D's choice is untested on hardware**, like rev D itself. A model of the bus and U-Boot's own shell on a PC run the script.

## What the build checks

Each tree with Ethernet has a table in [`res/dt-tables`](../../res/dt-tables), named after the tree. [`check-ethcap-dtb.sh`](../../res/tdm8-pb2/check-ethcap-dtb.sh) compares the compiled tree with it, byte for byte.

```mermaid
flowchart LR
    DTS[Device tree source] --> DTB[Compiled tree that ships]
    DTB --> Check{Same nodes, properties and bytes?}
    Table[The tree's table] --> Check
    Common[am62-cpsw.table, common rows] --> Table
    Check -->|yes| Image[Image]
    Check -->|no| Stop[Build stops: row, found, wanted]
```

*The tree and its table must agree, so a change to one alone stops the build.*

The table lists these nodes in full:

- the Ethernet switch (CPSW) with both ports and its clock unit;
- the MDIO bus and the PHYs on it;
- the pin groups these nodes use.

A few other nodes have one row each, such as the GPIO controller of the reset line. The SoC's own nodes behind them are not checked.

A tree that passes is the tree we decided on. Only a board shows that it works.

### Read a table

A table looks like device tree source. This is part of the Ethernet Cap's:

```dts
/bus@f0000/ethernet@8000000/mdio@f00/ethernet-phy@0 {
	reg = <0>;
	// RESET_N on GPIO1_14, active low: at least 1 us low, then 195 us before the first MDIO access.
	reset-gpios = <&/bus@f0000/gpio@601000 14 1>;
```

| In the table | Meaning |
|---|---|
| `name = value;` | the property has exactly these bytes |
| `name;` | the property is there, without a value |
| `no name;` | the property is not there |
| `&/path/of/node` | that node's phandle |
| `...;` | the node's other properties and child nodes are not checked |
| `include FILE;` | the rows of another table |

Without `...;`, a property or a child node that has no row is refused.

### Change a value on purpose

1. Change the device tree source and build. The build stops and names the row, what it found and what it wanted.
2. Change that row. If you chose the value, say why in the comment above it.
3. Build again, and commit the tree and the table together.

### All the caps

[`check-ethcap-trees.sh`](../../res/tdm8-pb2/check-ethcap-trees.sh) checks the tree of every Ethernet Cap. The list is `ETHCAP_TREES` in [`pb2.conf`](../../boards/pb2.conf).

Their tables share `pb2-ethcap.table`, with the pins. Each cap's own table has its PHY.

## Add another PHY or board

This is the one list for every PHY. For the RTL8211F's own values, see [its page](../integrator/porting-rtl8211f.md).

### A new board or cap

1. Write its tree in [`res/tdm8-pb2`](../../res/tdm8-pb2). If it includes another cap's tree, remove the inherited PHY node with `/delete-node/`, as rev D's does.
2. Write its table: copy the closest one, and check each row against the board's schematic.
3. List the tree in [`pb2.conf`](../../boards/pb2.conf): in `KERNEL_DTBS`, and for an Ethernet Cap in `ETHCAP_TREES` too.
4. Add it to `DTS_LIST` in [`apply-tdm8-pb2-dts.sh`](../../res/tdm8-pb2/apply-tdm8-pb2-dts.sh).
5. Build, and commit the compiled tree beside its source.
6. Add its row to the table in [the Ethernet PHY at boot](phy-at-boot.md#if-the-phy-is-refused), so that a refused PHY leads to the right file.
7. On the board, [name the file](#name-a-tree-by-hand), once both slots hold it.
8. If its PHY's ID and address tell a cap apart, add them to the boot script, and a case to [`test-cap-choice.sh`](../../res/ab/test-cap-choice.sh).

**A board that is not an Ethernet Cap** is built with `KERNEL_DTBS` alone. `check-ethcap-trees.sh` does not read its table: call `check-ethcap-dtb.sh` for its tree in the build.

Every table needs the PHY's ID, `eee-broken-100tx`, `eee-broken-1000t` and no interrupt.

### A new PHY

Do the steps above, and these:

1. Build its driver in: [`board-pb2-sk.config`](../../res/kernel/board-pb2-sk.config), and the PHY driver list in [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh).
2. Put a change to its driver into [`ethcap-patches`](../../res/tdm8-pb2/ethcap-patches), with the next number. The build applies the folder in order.
3. Let the driver read the chip's ID before its first write. `suspend`, `config_intr` and `get_wol` must return early too, until the ID was right.
4. If two reads give the same other ID, the driver must put it into `phy_id`. With eth0 closed, `avb-phy.sh` can name that chip only from there.
5. Turn the chip's own EEE and power saving off at each set-up, and read them back.
6. Test the driver against a model, as [`test-rtl8211f.py`](../../validation/pb2-tsn/test-rtl8211f.py) does. List every write it makes to another chip: there must be none.
7. Add that test to [`local-ci.sh`](../../tools/local-ci.sh), beside the RTL8211F's. Otherwise nothing runs it.
8. In [`avb-phy.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-phy.sh), add the ID to `name_of` and to `supported`. Without it, eth0 stays closed and no boot is marked good.
9. Add its latency file with both speeds, and list it in `post-build.sh` ([the gPTP latency](phy-at-boot.md#the-gptp-latency)).
10. Add the ID to `phy_chip` in [`board-linkpol-check.sh`](../../validation/pb2-tsn/board-linkpol-check.sh). On the board, this script checks the PHY of the port in use.
11. Add a match and a refusal to [`test-phy-name.sh`](../../validation/pb2-tsn/test-phy-name.sh), and a wrong tree to [`test-phy-dt.py`](../../validation/pb2-tsn/test-phy-dt.py).

The table check compares two files. A forbidden option written into both passes, so read the table once more against the PHY's page.

### The RTL8211F's values

These are decided:

| In the table | Why |
|---|---|
| `reset-assert-us = <20000>;`, `reset-deassert-us = <100000>;` | as [`rk3568-roc-pc.dts`](https://github.com/torvalds/linux/blob/v7.3/arch/arm64/boot/dts/rockchip/rk3568-roc-pc.dts#L191) in Linux 7.3; to be confirmed with the vendor's data sheet |
| MDC pad at slow drive (`0x00090000`) | nominal drive gave wrong reads on the Ethernet Cap ([MDC drive strength](../link-policy.md#the-mdc-pads-drive-strength)) |
| No `realtek,rxc-ssc-enable` | spread spectrum may move the receive clock and the gPTP timestamps; not measured |
| No `realtek,sysclk-ssc-enable`, no `realtek,clkout-ssc-enable` | kept off as a precaution |
| No `realtek,aldps-enable` | with this power saving the receive clock can stop, as the driver's comment says |
| No `enet-phy-lane-swap` | its driver ignores the property: route the cable pairs straight |

## Impact of a change

**What can break.** A wrong value put in both the tree and the table ships. It can set up the wrong chip, stop eth0 or bring EEE back.

A change to `am62-cpsw.table` concerns every board. A tree without a table stops the build.

**What to retest.** Each command needs its own new `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-phy-dt.py NEWDIR
python3 validation/pb2-tsn/test-linkpol-dt.py NEWDIR
python3 validation/pb2-tsn/test-built-dtb.py NEWDIR
```

Then test the board: link, PAUSE and EEE with [`board-linkpol-check.sh`](../../validation/pb2-tsn/board-linkpol-check.sh).

**How to undo.** Revert the tree and its table together.
