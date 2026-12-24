# Boot flow

**Level: Developer**

This page follows the AM62x from reset to the U-Boot prompt.

Three kinds of core take part: the TIFS security core, the main R5 core and the A53 cores that run Linux.

The page ends at U-Boot. The [image boot sequence](../integrator/image-build.md) continues with the slot choice.

## How it works

```mermaid
sequenceDiagram
    participant TIFS
    participant R5 as Main R5
    participant A53
    Note over TIFS: Reset, ROM starts
    TIFS->>R5: Release from reset
    Note over R5: R5 ROM
    R5->>TIFS: Load and authenticate tiboot3.bin
    R5->>TIFS: Load the system firmware part to TIFS
    Note over R5: R5 SPL from tiboot3.bin
    Note over R5: DDR configuration
    Note over R5: Load tispl.bin, then the R5 firmware
    R5->>TIFS: Start the A53 cores
    Note over R5: Jump to the DM firmware image
    TIFS->>A53: Release from reset
    A53->>TIFS: TF-A and OP-TEE use TIFS services
    Note over A53: A53 SPL loads u-boot.img
    A53->>TIFS: U-Boot uses TIFS services
    Note over A53: U-Boot prompt, then the boot script
```

*From reset to U-Boot. TIFS serves the other cores all along.*

The three files are the card's *loaders*, on its first partition. `tiboot3.bin` runs first on the R5 and sets up the memory.

`tispl.bin` holds TF-A, OP-TEE and the A53 SPL. `u-boot.img` holds U-Boot, which runs the boot script and picks a root slot.

## Where it stops

| Last thing you see | Stage that failed | Next |
|---|---|---|
| nothing on the console at all | not known: the ROM or a loader, the card not being the boot medium, or a console that does not show the board | check the console wiring first, then the card and the loaders' sha256 |
| `BOOTCHOOSER: slot ... did not boot; resetting` | loading or starting that slot's kernel: a missing `Image.gz` or device tree, or `booti` refused it | [Recover](../entry/recover.md) |
| a `BOOTCHOOSER: slot` line, then a restart without `did not boot` | the kernel or Linux in that slot, or the watchdog during the start | [Recover](../entry/recover.md) |
| `BOOTCHOOSER:` lines, both slots out of attempts | both slots | [No slot starts](../entry/recover.md#no-slot-starts) |

> **To be verified on hardware:** the console lines each loader stage prints on the PB2 and the SK, so that this table can name the last line of each stage.

Watch the console on a PB2 only through a confirmed passive RX, never with TX or a pulled-up RX on ([why](../entry/first-boot.md#the-serial-adapter-optional)).

## How to change it

The loaders are pinned by sha256, and a card build refuses others ([U-Boot](uboot.md)). A change to a loader means building your own set and pinning it.

The order of the stages is the SoC's; this tree does not change it. The boot script after U-Boot is the tree's: [image boot sequence](../integrator/image-build.md).

## Impact

**What can break.** A wrong loader stops the board before Linux, with little or no console output. A release update never writes the loaders, so an update cannot repair them.

**What to retest.** A cold boot from power-off, to the `BOOTCHOOSER:` line and on to a healthy slot.

**How to undo.** Flash the card again with release loaders, from a saved copy or a release image ([Recover](../entry/recover.md#no-slot-starts)).
