# The PHY ID check

**Level: Developer**

The DP83867 driver asks the chip for its ID before it writes to it. Another chip is left alone, and its port stays closed.

The device tree names the PHY's ID, so the kernel picks the driver without asking the chip.

With another board's tree, that driver would write DP83867 registers into another chip.

On Realtek's RTL8211F, for example, register 0x1f selects the register page. The DP83867 driver writes its resets there.

```mermaid
flowchart TD
    Probe[Driver starts: read the ID, up to 3 times] -->|the tree's ID, at any read| Go[As before: training, set-up]
    Probe -->|another ID, 3 times the same| Refuse[Nothing written, eth0 cannot open]
    Probe -->|no ID| Wait[Nothing written yet]
    Wait --> Open[eth0 opens: read the ID again, up to 3 times]
    Open -->|the tree's ID| Go
    Open -->|another ID, 3 times the same| Refuse
    Open -->|no ID| Silent[As before: reset line, then set-up once it answers]
```

*One right read is enough. A refusal needs three reads that agree.*

## The three outcomes

**The tree's ID.** Nothing else changes: the check costs one read of two registers. The last four bits are the chip's revision and may differ.

**Another ID.** The kernel log has one line:

```text
wrong device tree: it names PHY ID 0x2000a231, the chip has 0x001cc916: the port stays closed
```

Opening eth0 fails with "No such device". `avb-phy.sh` then says `no PHY attached` and points to this line ([what to do](phy-at-boot.md#if-the-phy-is-refused)).

The driver stays with the chip on purpose. If it let go, the kernel's generic PHY driver would take the chip and write to it.

**No ID.** Either nobody answered, or the three reads did not agree. The driver writes nothing until eth0 opens, then asks again.

If there is still no answer, eth0 opens as it did before this check. A silent DP83867 keeps its [recovery](../link-policy.md#a-phy-that-stops-answering).

## What is still written to another chip

The kernel's PHY library reads the abilities of every chip it finds. Some of those reads first write registers 13 and 14, the standard way to address extended registers.

They change no setting. The DP83867 driver itself writes nothing.

## Modify

The check is ethcap patch [0059](../../res/tdm8-pb2/ethcap-patches/0059-dp83867-check-the-chip-id.patch). `DP83867_ID_READS` is the number of reads.

With fewer reads, a noisy bus could refuse a good board. With more, a wrong chip only takes longer to refuse.

A new driver callback that writes to the chip must return early while `hands_off` is set.

## Impact of a change

**What can break.** Every DP83867 board starts through this check. A mistake here closes eth0 on all of them.

**What to retest.** On the build host, with a patched kernel tree as `KERNEL_DIR` and a new folder as each `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-dp83867-id-check.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-dp83867-mdio-check.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-sk-phy-int-output.py KERNEL_DIR NEWDIR
```

On a PocketBeagle 2 and an SK: ten boots each with eth0 up, the [link policy](../link-policy.md) check, and an audio run.

**How to undo.** Remove patch 0059, its test and its line in `local-ci.sh`, and rebuild the kernel. No other patch needs it.
