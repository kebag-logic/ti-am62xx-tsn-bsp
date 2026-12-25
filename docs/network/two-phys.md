# Two Ethernet PHYs, one image

**Level: Developer**

One kernel image has the drivers for two Ethernet PHYs: TI's DP83867 and Realtek's RTL8211F.

The device tree names the PHY on the board. The PocketBeagle 2's Ethernet Cap of today, rev B, and the SK-AM62B-P1 both have the DP83867.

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

[`check-ethcap-dtb.sh`](../../res/tdm8-pb2/check-ethcap-dtb.sh) reads the compiled tree that ships. We write these trees ourselves, so it accepts one form and refuses every other.

```mermaid
flowchart LR
    Port["port@2: the one enabled port"] -->|phy-handle| PHY["ethernet-phy@N: the one enabled PHY, reg = N"]
    Port --- Mode["phy-mode = rgmii-id, no fixed link"]
    PHY --- ID["compatible: a known ID, alone or with the Clause 22 string"]
    PHY --- Reset["reset-gpios of the board, or none"]
    Bus["mdio@f00: enabled, no reset line"] --> PHY
    Bus --- Pins["one pin group, named default"]
```

*The accepted form. Any other property on the port, the MDIO node or the PHY is refused by name.*

| Rule for both PHYs | Why |
|---|---|
| One enabled PHY, and its `reg` is the address the build gives | the kernel uses `reg`, not the node's name |
| `compatible` is the ID, alone or with `ethernet-phy-ieee802.3-c22` | the kernel reads the ID from the first string only, and does not use it with a Clause 45 string |
| One enabled port, with `phy-handle` and `phy-mode = "rgmii-id"` | the AM62x's transmit delay is fixed, so the PHY adds the receive delay only |
| No fixed link on the port | the kernel would not use the PHY |
| The MDIO and CPSW nodes have the one pin state `default` | the kernel sets no other when the driver starts |
| `eee-broken-100tx`, `eee-broken-1000t`, no interrupt | [link policy](../link-policy.md) |

The CPSW's strict priority settings are checked with either PHY.

### The reset line

| Board | `reset-gpios` on the PHY |
|---|---|
| PocketBeagle 2 with the Ethernet Cap | `<&main_gpio1 14 GPIO_ACTIVE_LOW>`, or none |
| SK-AM62B-P1 | none |

With the wrong level the PHY would stay in reset. On the MDIO node, the kernel would use that node's delays, not the PHY's.

### The RTL8211F's own rules

| Rule | Why |
|---|---|
| With a reset line: `reset-assert-us` at least 10000, `reset-deassert-us` at least 100000 | this BSP's choice, see below |
| The MDIO node's pins give the MDC pad once, at slow drive (`0x00090000`) | nominal drive gave wrong reads on the Ethernet Cap ([MDC drive strength](../link-policy.md#the-mdc-pads-drive-strength)) |
| No `realtek,rxc-ssc-enable` | spread spectrum may move the receive clock and the gPTP timestamps; not measured |
| No `realtek,sysclk-ssc-enable`, no `realtek,clkout-ssc-enable` | kept off as a precaution |
| No `realtek,aldps-enable` | with this power saving the receive clock can stop, as the driver's comment says |
| No `enet-phy-lane-swap` | its driver ignores the property: route the cable pairs straight |

Use 20 ms in reset and 100 ms after it, as Linux 7.3's [`rk3568-roc-pc.dts`](https://github.com/torvalds/linux/blob/v7.3/arch/arm64/boot/dts/rockchip/rk3568-roc-pc.dts#L191) does for this chip. Other trees in Linux use other values.

Both limits are still to be confirmed with the vendor's data sheet.

The DP83867's own rules are in [the INT pin](../link-policy.md#the-int-pin) and [MDC drive strength](../link-policy.md#the-mdc-pads-drive-strength).

### On the board

[`board-linkpol-check.sh`](../../validation/pb2-tsn/board-linkpol-check.sh) starts from the port in use and checks the PHY it names. It accepts the same two IDs.

## Add another PHY

1. Build its driver in: [`board-pb2-sk.config`](../../res/kernel/board-pb2-sk.config), and the PHY driver list in [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh).
2. Add its ID and a `check_` function to `check-ethcap-dtb.sh`, and its ID to `phy_chip` in `board-linkpol-check.sh`.
3. Give the properties it needs to `check_phy_props` in that function. A property not listed is refused.
4. For a board with another reset line, add that line beside `check_cap_reset_line`, and to the table above.
5. Add one good tree and one bad tree per rule to [`test-phy-dt.py`](../../validation/pb2-tsn/test-phy-dt.py).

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
