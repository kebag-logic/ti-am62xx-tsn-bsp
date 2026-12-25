# Two Ethernet PHYs, one image

**Level: Developer**

One kernel image has the drivers for two Ethernet PHYs: TI's DP83867 and Realtek's RTL8211F.

The device tree names the PHY on the board. The PocketBeagle 2's Ethernet Cap and the SK-AM62B-P1 both have the DP83867.

The RTL8211F is untested on hardware. No device tree in this repository names it yet.

```mermaid
flowchart TD
    Set[U-Boot setting pb2_dtb or sk_dtb] --> Boot[The boot script loads that tree from the slot]
    Boot --> ID{PHY ID in the tree}
    ID -->|2000.a231| DP[DP83867 driver]
    ID -->|001c.c916| RT[RTL8211F driver]
```

*The setting picks the tree, the tree names the PHY, and the PHY's ID picks the driver.*

## Why the tree names the PHY

With an ID in the tree, the kernel creates the PHY without reading it. It then holds the PHY's own reset line and gives it the delays that PHY needs.

Without one, the kernel reads the ID before it drives that line, so the PHY may still be in reset.

It reads the ID from the first `compatible` string only.

## The setting

| Board | U-Boot variable | Default |
|---|---|---|
| PocketBeagle 2 | `pb2_dtb` | `k3-am62-pocketbeagle2-ethcap.dtb` |
| SK-AM62B-P1 | `sk_dtb` | `k3-am625-sk-usb.dtb` |

It names a file in the slot's `/boot` ([boot script](../../res/ab/pb2-boot.cmd.in)). Both slots must hold that file: a slot without it cannot boot.

## What the build checks

[`check-ethcap-dtb.sh`](../../res/tdm8-pb2/check-ethcap-dtb.sh) reads the compiled tree that ships. It refuses an ID it does not know.

Both PHYs need `eee-broken-100tx` and `eee-broken-1000t`, and no interrupt. The CPSW's strict priority settings are checked with either.

| Rule for the RTL8211F | Why |
|---|---|
| Its ID is the first `compatible` string | the kernel reads no other |
| With `reset-gpios`: `reset-assert-us` at least 10000, `reset-deassert-us` at least 100000 | mainline's trees hold the chip in reset for 10 to 20 ms, and most then wait 100 ms |
| Its port has `phy-mode = "rgmii-id"` | the AM62x's transmit delay is fixed, so the PHY adds the receive delay only |
| The MDIO node's pins give the MDC pad once, at slow drive (`0x00090000`) | nominal drive gave wrong reads on the Ethernet Cap ([MDC drive strength](../link-policy.md#the-mdc-pads-drive-strength)) |
| No `realtek,*-ssc-enable` | spread spectrum moves the receive clock, and the gPTP timestamps with it |
| No `realtek,aldps-enable` | this power saving can turn the chip's PLL and crystal off |
| No `enet-phy-lane-swap` | its driver ignores the property: route the cable pairs straight |

Linux 7.3's trees comment 20 ms and 100 ms for this chip, such as [`rk3568-roc-pc.dts`](https://github.com/torvalds/linux/blob/v7.3/arch/arm64/boot/dts/rockchip/rk3568-roc-pc.dts#L191). Use those two values.

Both limits are still to be confirmed with the vendor's data sheet.

The DP83867's rules are in [link policy](../link-policy.md) and [the INT pin](../link-policy.md#the-int-pin).

On the board, [`board-linkpol-check.sh`](../../validation/pb2-tsn/board-linkpol-check.sh) accepts the same two IDs.

## Add another PHY

1. Build its driver in: [`board-pb2-sk.config`](../../res/kernel/board-pb2-sk.config), and the PHY driver list in [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh).
2. Add its ID and a `check_` function to `check-ethcap-dtb.sh`, and its ID to `phy_chip` in `board-linkpol-check.sh`.
3. Add one good tree and one bad tree per rule to [`test-phy-dt.py`](../../validation/pb2-tsn/test-phy-dt.py).

## Impact of a change

**What can break.** A rule that is too loose lets a tree ship that sets up the wrong chip, or brings EEE back.

One that is too strict stops the image build of every board.

**What to retest.** Each command needs its own new `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-phy-dt.py NEWDIR
python3 validation/pb2-tsn/test-linkpol-dt.py NEWDIR
python3 validation/pb2-tsn/test-built-dtb.py NEWDIR
```

**How to undo.** Revert the script and its test together.
