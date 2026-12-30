# Port a board with the RTL8211F

**Level: Developer**

This page is for a board that carries Realtek's RTL8211F Ethernet PHY instead of TI's DP83867. The same image has the drivers of both.

**Not supported in 4.1.0.** The driver is in the image, untested on hardware. Support comes with 4.1.1.

No such board has run this image. A register model checks the driver, and the first board must pass every step below.

The driver takes only the RTL8211F with PHY ID `001c.c916`. The RTL8211F-VD has another ID, `001c.c878`, and the build refuses it.

```mermaid
flowchart LR
    Sch[Schematic] --> Tree[Device tree: PHY node, port, pins]
    Tree --> Check[Build: device tree check]
    Check --> Boot[First boot: PHY ID, link policy]
    Boot --> Soak[MDIO soak under load]
    Soak --> Lat[Measure the gPTP latency]
```

*Each step needs the one before it.*

## What the schematic must tell you

| Question | Where it goes |
|---|---|
| Which chip, by its full part number? | the ID in `compatible` |
| Which MDIO address do its straps give? | `reg` and the node's name |
| Which SoC pin drives its reset? | `reset-gpios` |
| Are the cable pairs routed straight? | nothing: the driver cannot swap them |
| Does anything use its clock output? | if not, `realtek,clkout-disable` |
| Which RGMII port, and which pads? | `phy-handle` and the pin groups |

Do not copy these answers from the Ethernet Cap. Its address, reset pin and cable pairs belong to that board.

## The Ethernet Cap rev D

Rev D of the Ethernet Cap is the first board with this chip. Its tree is written, and untested on hardware: [`k3-am62-pocketbeagle2-ethcap-revd.dts`](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap-revd.dts).

It is read from the cap's [public board file](https://github.com/kebag-logic/pocketbeagle2_tsn_eth_cape/tree/revd-rtl8211f), before the first board exists.

It includes rev B's tree and replaces the PHY node only. Both caps use the same header pins.

| What the tree says | Rev D | Rev B | Read from rev D's |
|---|---|---|---|
| PHY ID | `001c.c916` | `2000.a231` | part number, RTL8211F-CG |
| MDIO address | 1 | 0 | RXD3 pulled up, RXC and RXCTL down |
| Reset, P1.08 | 20 ms low, then 100 ms | 100 µs, then 1 ms | net to PHYRSTB, with a pull-up |
| Interrupt, P1.06 | an input, not used | an input, read before each poll | net to INTB, with a pull-up |
| Receive clock delay | on, one fixed step | 2.25 ns, in steps | RXD0 pulled up |
| Transmit clock delay | by the SoC | by the SoC | RXD1 pulled down |
| Cable pairs | straight | swapped in the PHY | nets to the jack |
| Clock output | off | off, by a strap | not connected |

Both caps read and drive the same way on every pin. So the wrong cap's tree makes no two outputs meet.

| Card with rev D | What to do |
|---|---|
| New card, written with 4.1.1 or later | nothing: the boot script reads the PHY's ID and takes this tree |
| Card written with 4.1.0 or older, also when updated | write a new card, or one setting by hand once both slots hold this tree |

**Before the setting, look into both slots** ([how](../network/two-phys.md#name-a-tree-by-hand)). If one lacks the tree, or you are unsure, write a new card with 4.1.1 or later.

A card written with 4.1.0 or older cannot start a slot without the named tree. One written with 4.1.1 or later takes rev B's instead.

How the script finds the cap: [two PHYs](../network/two-phys.md#how-the-boot-script-finds-the-cap).

## The PHY node

Fill in each value marked *your board*: the address, the reset pin, the clock output and the port. The other lines are the same for every board.

If your tree includes another board's, remove its PHY node first, as rev D's tree does with `/delete-node/ &ethcap_phy0;`.

```dts
&cpsw3g_mdio {
	your_phy: ethernet-phy@0 {		/* your board: the address */
		/* The ID alone, as this chip's binding has it. */
		compatible = "ethernet-phy-id001c.c916";
		reg = <0>;			/* your board: the same address */

		/*
		 * Your board: the pin. Without a reset line, leave out all
		 * three properties. 20 ms low, then 100 ms before the first
		 * MDIO access, as mainline's trees have it for this chip.
		 */
		/* reset-gpios = <&... GPIO_ACTIVE_LOW>; */
		/* reset-assert-us = <20000>; */
		/* reset-deassert-us = <100000>; */

		/* Your board: only if nothing uses the PHY's clock output. */
		/* realtek,clkout-disable; */

		/* Never advertise EEE: docs/link-policy.md */
		eee-broken-100tx;
		eee-broken-1000t;
	};
};

&cpsw_port2 {					/* your board: the port */
	phy-handle = <&your_phy>;
	/* The SoC delays the transmit clock, the PHY the receive clock. */
	phy-mode = "rgmii-id";
};
```

Both reset times are to be confirmed with the vendor's data sheet.

**Connect the reset line if you can.** Without it, closing and opening eth0 gives the chip software resets only, and two things stay as the loader left them:

- the register page: the driver takes it as the chip's own, right or wrong;
- each bit of the four set-up registers that the driver does not know.

A chip that a loader never touches is not concerned.

Leave out `interrupts`, `realtek,aldps-enable`, every `realtek,*-ssc-enable`, and all `ti,` and `kebag-logic,` properties. They are for other chips, or the build check refuses them.

Your board's tree needs a table of its own, and a place in the build. Follow [the list for a new board](../network/two-phys.md#a-new-board-or-cap), and start from rev D's table.

Give the MDC pad slow drive, once, as the [Ethernet Cap's tree](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts) does. At nominal drive that board read wrong values ([why](../link-policy.md#the-mdc-pads-drive-strength)).

### Check the tree against the kernel's binding

The build's table check knows your choices, not the kernel's rules. The kernel's own checker does: [dtschema](https://github.com/devicetree-org/dt-schema) 2024.4 or later.

`make check` runs it on every Ethernet Cap's tree ([`test-dt-schema.py`](../../validation/pb2-tsn/test-dt-schema.py)). For your own tree, with the kernel tree as `KERNEL_DIR`:

```sh
dtschema=$(sh tools/dt-schema.sh)
PYTHONPATH=$dtschema python3 $dtschema/bin/dt-validate -s KERNEL_DIR/Documentation/devicetree/bindings/net -l realtek,rtl82xx:ethernet-phy \
	res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap-revd.dtb
```

Read what it prints about your `ethernet-phy` node: it exits with 0 even when it finds a mistake. Nothing about that node means it is right.

This command reads the network bindings only. With all of the kernel's bindings (`-s KERNEL_DIR/Documentation/devicetree/bindings`), it also reports property names it does not know.

An example of a mistake: with a Clause 22 string after the ID, it says that `compatible` `is too long`.

For a DP83867 it checks the rules for every PHY only: that chip's own binding names no `compatible`, so it is never applied.

## What the driver adds

Kernel patch [0060](../../res/tdm8-pb2/ethcap-patches/0060-realtek-rtl8211f-check-id-power-saving-off.patch) changes this chip's driver in three ways.

**It checks the chip.** Until one read gives the RTL8211F's ID, it writes nothing and eth0 cannot open. Each try to open eth0 asks again.

**It turns power saving off.** The chip's own EEE and its ALDPS mode are cleared at each set-up, because EEE delays frames and ALDPS can stop the receive clock.

**It reads the set-up back.** EEE, ALDPS, spread spectrum and the switched-off clock output must be as the tree asks. If not, eth0 does not open.

Patch [0065](../../res/tdm8-pb2/ethcap-patches/0065-realtek-rtl8211f-keep-unknown-bits.patch) adds the RGMII delays to that list: a wrong one gives CRC errors. It also makes one rule for the set-up:

> **Nothing read once is believed.** A value counts if two reads running give it, of four at most. All ones is no answer, never a value.

That holds for the register page and the four registers below. The chip's ID has its own check: one right read is enough.

At each opening, with that rule:

1. The driver notes the register page and four registers, as the reset left them: `0x18`, `0x19`, and the two with the delays, `0x11` and `0x15` on page `0xd08`.
2. It sets the chip up. Then each of the four must have the tree's settings, and every other bit as noted. What differs is written again.
3. It resets the chip by software and looks at all four again. Some bits of `0x19` may take effect only at such a reset.

If a setting stays wrong, eth0 does not open. Another bit that stays different only gets a warning.

It makes two of these resets: the write that starts one can get lost, and no register shows it.

Two reads that are wrong in the same way still pass. So does a lost write to the wake-up or interrupt registers, which are not read back.

The chip must also be back on its register page, where the link's speed is read. The driver notes that page at each opening, after the reset.

This shows the registers, not the chip's behaviour. Whether EEE stays off on the wire needs a partner that offers EEE ([first boot](#first-boot)).

### What it says

The first three lines are about the ID. They differ from [the DP83867's check](../network/phy-id-check.md), which keeps its reads from the start:

| In `dmesg` | What the driver saw |
|---|---|
| `not read at probe` | no right ID in three reads when it started |
| `no PHY ID in 3 reads: the port stays closed` | at this opening: silence, or answers that differ |
| `wrong device tree: …` with both IDs | at this opening: the same other ID twice running |
| `page register not readable: nothing written` | the right ID, but no register page: no two reads running agree, of four, or silence |
| `register 0x… not readable: nothing changed` | the same for one of the four registers that the set-up changes |
| `set-up not confirmed (page, delays, EEE, …)` | a setting did not take in three writes, or could not be read |
| `not on its page … after the set-up` | the last step left the chip on another page |

After each of the last four, this opening failed and the next one starts again.

Two more lines are no failure by themselves. `ip link show eth0` says `UP` if the port opened all the same. Please add them to [#213](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/213).

- `register 0x…: bits 0x… are not as after the reset`: a bit that the driver does not know changed, and did not change back.
- `a soft reset changed register 0x19 from 0x… to 0x…`: what the chip did by itself at the last two software resets. An earlier one, after a change of the clock output, is not looked at.

The second line can also mean another chip that answers badly. The third can also mean an RTL8211F whose ID came shifted by a bit, twice running.

So compare the cap's revision with [the setting](../network/phy-at-boot.md#if-the-phy-is-refused) before you believe either one.

## A bad read does not change the link

The processor drives the MDIO bus by software. A read that the PHY does not answer gives all ones, and nothing says that it failed.

The kernel looks at the PHY once a second. One bad read there could drop the link.

It could also give the processor's port a wrong speed, which stays while the link is up.

Kernel patch [0066](../../res/tdm8-pb2/ethcap-patches/0066-realtek-rtl8211f-polled-reads-confirmed.patch) has one rule against it:

> **A change counts only if two readings running say the same.** A reading is all six registers of the link, or it is void.

A link that comes up is looked at once more after the two readings, so that one lost meanwhile gives no wrong speed.

```mermaid
flowchart TD
    Poll[One poll a second: read all six registers] --> Same{As the kernel knows it?}
    Same -->|yes| Done[Nothing to do]
    Same -->|no, or void| Again[Read all six once more, at once]
    Again --> Equal{The same as the first reading?}
    Equal -->|yes| Take[The change counts]
    Equal -->|no| Up{Is the link up?}
    Up -->|no| Stay[It stays down]
    Up -->|yes| Deny{Do the readings show it at its speed?}
    Deny -->|one does| Keep[It stays up]
    Deny -->|both readable, neither does| Down[The link goes down]
    Deny -->|void| Third{Third such poll running?}
    Third -->|no| Keep
    Third -->|yes| Down
```

*Most polls end at "Nothing to do", after six reads. One reading that shows the link starts the three polls anew.*

What you may see:

| What happens | What the link does |
|---|---|
| one bad read alone, on a link that stays | nothing |
| one bad read beside a real change | the change is seen one second later at most |
| another speed or duplex | down for one second, then up with the new one |
| lost and back within a second, at the same speed and duplex | it stays up, or is down for one second: a short loss may be told or not |
| the PHY answers no more | down after three seconds |
| no link, and the counter below grows each second | one register is not readable, or shows no speed. `dmesg` does not say so |
| two bad readings that are equal | taken for the link: it may go down, or come up with a wrong speed. The next good poll takes it down, the one after it brings it up right |

**Both ends forced to the same role**, both master or both slave, give no link. Before, the kernel also gave the port up until eth0 was opened again.

Now `ethtool eth0` can show `resolution error` as the role, whenever the last poll saw the fault. The link comes as soon as one end is set right.

One bad read can show the same for a second. So `dmesg` has a line only at the second sight since the last link: `a master/slave fault seen twice: check that setting at both ends`.

`ethtool --phy-statistics eth0` has one counter, `link_change_not_confirmed`. It counts polls whose first reading was void or showed a change that was not confirmed.

If the link went down although the cable was in, `dmesg` says why: `two readings deny the link`, or `link not readable at three polls`.

With neither line, both readings said the same: the link was gone.

A count is a bad read, a real loss shorter than a second, or a change in the middle of a poll. The counter cannot tell which.

A loss that both readings show is not counted.

## First boot

1. `dmesg | grep -i rtl8211f` names the driver, with no `wrong device tree` and no `not read at probe` line. Note any line with `after the reset` or `soft reset changed`.
2. `ethtool eth0` shows 1000 Mb/s, full duplex.
3. `avb-link.sh check` passes with the link up: PAUSE and EEE off, read at the PHY.
4. The same with a partner that offers EEE: `ethtool --show-eee eth0` says it is not active. Then close and open eth0 and look once more.
5. Traffic both ways for ten minutes with no CRC error in `ethtool -S eth0`. If there are any, try another cable and partner first.
6. Pull the cable and put it back twenty times, at 1000 and at 100 Mb/s. Each time the link must come up once.
7. An MDIO soak under load, before the board is called supported. Note the counter [above](#a-bad-read-does-not-change-the-link) before and after it, with no cable touched.
8. The gPTP latency, measured at both speeds. Until then its clock is off by an unknown amount.
9. Ten minutes at 100 Mb/s with no cable touched: the counter must stand still there too.
10. Both ends forced to master: no link, no stop. Look at `ethtool eth0` ten times and note what it shows. Then set one end right: the link must come by itself.

If the counter grew in step 7 or 9, the board is not ready. Note by how much, what `dmesg` says, and the partner's own losses.

If CRC errors stay in one direction with every cable and partner, check the RGMII delays. The chip's delay is on or off, without steps to tune.

If the link comes up, drops and comes up again in step 6, please report it with `dmesg`.

The chip may show its speed too early. A bad cable can do the same.

If one of the last two software resets changes register `0x19`, `dmesg` has the line [above](#what-it-says). Please add it to [#213](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/213).

## What this PHY does not have yet

The DP83867 has two functions that the RTL8211F does not have yet:

| Missing | What you may see |
|---|---|
| The reset of a PHY that stops answering ([#391](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/391)) | no link, until eth0 is closed and opened |
| Training at probe ([#386](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/386)) | the link comes up later at boot |

**If a link does not come back:** close and open eth0. That pulses the PHY's reset, if the tree names one, and sets the chip up again.

```sh
ip link set eth0 down && ip link set eth0 up
```

**After a loss of the PHY's supply do the same, also if the link came back by itself.**

The chip then runs with its reset values: EEE may be on again, and the delays may differ.

**A bad read during the set-up** can also refuse one opening. The next one starts from a reset chip. Without a reset line, that needs a power cycle.

**A bad read inside the two software resets** could leave the chip in loopback, if it keeps that bit. No public source says whether it does. The same cure helps.

**What the read-back cannot see:** the register page read wrong twice alike as it is noted. eth0 opens, but EEE, ALDPS and the speed may be wrong.

On a board with a reset line that lasts until eth0 is closed and opened.

## Impact of a change

**What can break.** A change to patch 0060, 0065 or 0066 touches RTL8211F boards only. The DP83867 has its own driver.

**What to retest.** With a patched kernel tree as `KERNEL_DIR` and a new folder as `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-rtl8211f.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-rtl8211f-poll.py KERNEL_DIR NEWDIR
```

Both tests are models: they show what the driver writes, not what the chip does. Repeat the first boot steps on the board.

**How to undo.** Remove the patches, the newest first, with their tests and lines in `local-ci.sh`. Then rebuild the kernel.
