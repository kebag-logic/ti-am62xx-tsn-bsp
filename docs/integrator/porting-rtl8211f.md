# Port a board with the RTL8211F

**Level: Developer**

This page is for a board that carries Realtek's RTL8211F Ethernet PHY instead of TI's DP83867. The same image runs on both.

**Untested on hardware.** No such board has run this image. A register model checks the driver, and the first board must pass every step below.

Only the RTL8211F with PHY ID `001c.c916` is supported. The RTL8211F-VD has another ID, `001c.c878`, and the build refuses it.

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

Do not copy these answers from the Ethernet Cap. Its address, reset pin and swapped pairs belong to that board.

### A cap that replaces the Ethernet Cap

Both caps then plug into the same PocketBeagle 2, so a board can start with the other cap's tree.

| On the header | Today's cap, and what its tree does | Ask of the new cap |
|---|---|---|
| P1.08 | PHY reset: the board drives it | does the cap drive it too? Then two outputs meet |
| P1.06 | the PHY's interrupt output: the board reads it | is it wired, and as an output of the cap? |
| P2.01, P2.03 | MDC and MDIO | are they the same pins? |
| the RGMII pins | port 2 | are they the same pins, at 3.3 V? |

If the new PHY answers at address 0 under today's tree, the board can name the wrong setting.

At another address it opens eth0 without a link, and no line says why.

## The PHY node

Fill in the two values marked *your board*. The other lines are the same for every board.

```dts
&cpsw3g_mdio {
	your_phy: ethernet-phy@0 {		/* your board: the address */
		/* The kernel takes the driver from this first string. */
		compatible = "ethernet-phy-id001c.c916", "ethernet-phy-ieee802.3-c22";
		reg = <0>;			/* your board: the same address */

		/*
		 * Your board: the pin. Without a reset line, leave out all
		 * three properties. 20 ms low, then 100 ms before the first
		 * MDIO access, as mainline's trees have it for this chip.
		 */
		/* reset-gpios = <&... GPIO_ACTIVE_LOW>; */
		/* reset-assert-us = <20000>; */
		/* reset-deassert-us = <100000>; */

		/* Only if nothing on the board uses the PHY's clock output. */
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

Leave out `interrupts`, `realtek,aldps-enable`, every `realtek,*-ssc-enable`, and all `ti,` and `kebag-logic,` properties. They are for other chips, or the build check refuses them.

Give the MDC pad slow drive, once, as the [Ethernet Cap's tree](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts) does. At nominal drive that board read wrong values ([why](../link-policy.md#the-mdc-pads-drive-strength)).

## What the driver adds

Kernel patch [0060](../../res/tdm8-pb2/ethcap-patches/0060-realtek-rtl8211f-check-id-power-saving-off.patch) changes this chip's driver in two ways.

**It checks the chip.** With another chip's ID it writes nothing and eth0 cannot open, as with [the DP83867](../network/phy-id-check.md). Without any answer, each open asks again.

**It turns power saving off.** The chip's own EEE and its ALDPS mode are cleared at each set-up and read back. A bit that stays set fails the open.

EEE delays frames, and ALDPS can turn the chip's PLL and crystal off. Neither fits an audio port.

## First boot

1. `dmesg | grep -i rtl8211f` names the driver, with no `wrong device tree` and no `not read at probe` line.
2. `ethtool eth0` shows 1000 Mb/s, full duplex.
3. `avb-link.sh check` passes with the link up: PAUSE and EEE off, read at the PHY.
4. Traffic both ways for ten minutes with no CRC error in `ethtool -S eth0`. If there are any, the board's RGMII skew does not fit: the chip has no delay steps to tune.
5. An MDIO soak under load, before the board is called supported.
6. The gPTP latency, measured at both speeds. Until then its clock has a constant offset.

## What this PHY does not have yet

The DP83867 has three functions that the RTL8211F does not have in 4.1.0:

- the guards against a bad read of the link state, so one can drop the link for a second;
- the reset of a PHY that stops answering;
- training at probe, so the link comes up later at boot.

## Impact of a change

**What can break.** A change to patch 0060 touches RTL8211F boards only. The DP83867 has its own driver.

**What to retest.** With a patched kernel tree as `KERNEL_DIR` and a new folder as `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-rtl8211f.py KERNEL_DIR NEWDIR
```

The test is a model: it shows what the driver writes, not what the chip does. Repeat the first boot steps on the board.

**How to undo.** Remove patch 0060, its test and its line in `local-ci.sh`, and rebuild the kernel.
