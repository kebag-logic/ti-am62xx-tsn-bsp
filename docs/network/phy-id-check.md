# The PHY ID check

**Level: Developer**

The DP83867 driver asks the chip for its ID before it writes to it. Another chip is left alone, and its port stays closed.

The device tree names the PHY's ID, so the kernel picks the driver without asking the chip.

With another board's tree, that driver would write DP83867 registers into another chip.

On Realtek's RTL8211F, for example, register 0x1f selects the register page. The DP83867 driver writes its resets there.

```mermaid
flowchart TD
    Probe[Driver starts: read the ID, up to 3 times] -->|right, at any read| Go[As before: training, set-up]
    Probe -->|not right| Wait[A warning, nothing written]
    Wait --> Open[eth0 opens: read the ID again, up to 3 times]
    Open -->|right, at any read| Go
    Open -->|the same other ID twice in all| Refuse[The driver writes nothing, eth0 does not open]
    Open -->|neither| Silent[As before: set up as a DP83867]
    Refuse -->|the next try to open| Open
```

*One right read is enough, at any time. A refusal needs the same other ID twice, and no right one.*

## The three outcomes

**The right ID.** If the first read gives it, nothing else changes: the check costs one read of two registers.

The last four bits are the chip's revision and may differ.

If the first three reads do not give it, the log has a warning, and the driver writes nothing until eth0 opens:

```text
PHY ID 0x2000a231 not read at probe: nothing written before the port opens
```

The chip may be absent, late, or another one. If it answers right when eth0 opens, the port works, but the link starts later: the early training is skipped.

**Another ID.** The reads at the start and at the opening count together. The same other ID twice, and no right one, refuses the chip:

```text
wrong device tree: it names PHY ID 0x2000a231, the chip has 0x001cc916: the port stays closed
```

Opening eth0 fails with "No such device". `avb-phy.sh` then says `wrong setting` and names both PHYs, or `unknown PHY` for one this image does not support ([what to do](phy-at-boot.md#if-the-phy-is-refused)).

The driver stays with the chip on purpose. If it let go, the kernel's generic PHY driver would take the chip and write to it.

**Neither.** Nobody answered, or the wrong IDs differed. The right ID shifted by one bit counts as no answer: a busy bus can do that.

This holds for the driver's own ID, `2000a231`, with both halves shifted the same way or only one shifted.

The driver then goes on as it did before this check. The log has the warning, and no `wrong device tree` line.

## A chip that does not answer

After a change of cap, the new chip may sit at an address the old device tree does not name. Nobody answers there, so there is no ID to report.

- **PocketBeagle 2:** the link check at the start finds no valid register, and the port is closed.
- **SK:** eth0 does not open, and the kernel log has `INT/PWDN output not confirmed`.

The driver's [recovery](../link-policy.md#a-phy-that-stops-answering) is for a chip that falls silent later. It needs eth0 open for three polls, and a reset line, which the SK does not have.

## What the check cannot see

- **A chip that hardly answers.** With fewer than two answers in six reads, another chip is set up as a DP83867, and written to.
- **The same bad read twice.** A DP83867 that gives the same unshifted wrong ID twice, and never the right one, is refused. The next try to open eth0 asks again.
- **Another revision, shifted.** A DP83867 whose last four bits differ from `2000a231` works. Its ID shifted by a bit counts as another chip's.
- **A change while the board runs.** Once the ID was right, the port is not refused before the next boot. The [MDIO check](../link-policy.md#the-mdio-check) only counts wrong reads.

## What is still written to another chip

The TI driver writes nothing to a chip it refuses.

The kernel's PHY library still reads the abilities of every chip. Some of those reads first write registers 13 and 14, the standard way to address extended registers.

Those writes change no setting.

## Modify

The check is ethcap patch [0059](../../res/tdm8-pb2/ethcap-patches/0059-dp83867-check-the-chip-id.patch). `DP83867_ID_READS` is the number of reads, each time.

With fewer reads, a noisy bus could refuse a good board. With more, make `stray_ids` twice as long as that number.

A new driver callback that accesses the chip must return early while `hands_off` is set. Reading an extended register writes too.

## Impact of a change

**What can break.** Every DP83867 board starts through this check. A mistake here closes eth0 on all of them.

**What to retest.** On the build host, with a patched kernel tree as `KERNEL_DIR` and a new folder as each `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-dp83867-id-check.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-dp83867-mdio-check.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-sk-phy-int-output.py KERNEL_DIR NEWDIR
```

On a PocketBeagle 2 and an SK: ten boots each with eth0 up, the [link policy](../link-policy.md) check, and an audio run.

**How to undo.** Revert all kernel changes of this check together, the newest first, and rebuild the kernel. No other patch needs patch 0059.

The revert must include the other two tests above: they expect the patch.
