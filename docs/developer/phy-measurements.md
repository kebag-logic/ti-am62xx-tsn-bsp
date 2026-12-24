# PHY measurements

**Level: Developer**

The measurements and bench procedures behind the [Ethernet link policy](../link-policy.md). The policy page keeps the rules and the symptoms; this page keeps the evidence and how to repeat it.

## MDC pad: the measurement

Background: [link policy](../link-policy.md#the-mdc-pads-drive-strength).

The bench used a PocketBeagle 2 with the cap, under the soak load, at 1.25 GHz and a maximum zone near 84 C.

A reader asked for PHYIDR2 200 times a second, for 900 s per arm. Nominal and slow arms alternated, on the same image.

A slow or fast arm wrote the MDC pad register by hand after boot and set it back after the arm. A nominal arm changed nothing.

| Arms | MDC pad | Wrong reads | Per million |
|---|---|---|---|
| Nominal, three | 0x00010000 | 485 in 540000 | 898 |
| Slow, three | 0x00090000 | 0 in 540000 | 0 |
| Fast, one (another image, own baseline 1028) | 0x00110000 | 257 in 180000 | 1428 |

At nominal drive, the wrong reads were of three kinds.

| Wrong read | What it means |
|---|---|
| one bit late | the PHY one MDC edge ahead |
| 0xffff | the frame not taken |
| another register's value | mostly BMSR one bit late, read for PHYIDR2: registers 1 and 3 are one address bit apart |

Slow drive removed all three kinds.

If slow drive changed nothing, each wrong read would be as likely to fall in a slow arm as in a nominal one.

Taking the reads as independent, the chance that all 485 fell in nominal arms is 2^-485, about 1e-146.

Fast drive was worse overall, by 1.39 times. It gave fewer late bits, but more 0xffff and more wrong registers.

An MDIO pull-up gave 656 per million, and the partner balls' output disable 617. No nominal arm followed them, so drift cannot be told from an effect: no clear effect.

Then the soak ran one hour with slow drive set the whole time, against a soak at nominal drive on the same set-up:

| Over the soak | Slow, 60 min | Nominal, 22.5 min |
|---|---|---|
| `mdio_check` wrong reads | 0 in 3722 | 1 in 1320 |
| `mdio_invalid_bmcr_seen` | 0 | 2 |
| PHYSTS and RECR sampled 10 times a second, wrong | 0 in 36401 | 10 in 13916 (719 per million) |
| `mdio_wedge_resets`, link drops | 0, 0 | 0, 0 |

## MDC pad: the reading

Background: [link policy](../link-policy.md#the-mdc-pads-drive-strength).

The MDC net has no termination. It runs through two SoC balls, the header and the cap.

A fast edge can ring back through the PHY's input threshold. The PHY then counts a second rising edge, and every later bit of the frame moves by one.

One extra edge explains all three kinds. In the data phase it gives a late bit. In the address phase it gives another register. Elsewhere it breaks the frame.

A slower edge rings less. Fast drive rings more, which fits its higher count.

No scope trace shows the ring-back. The reading fits every count, but a probe on MDC at the PHY would prove it.

Whether an extra edge caused the PHY that stopped answering is not known. The reset in [a PHY that stops answering](../link-policy.md#a-phy-that-stops-answering) stays.

## PHY reset: testing it on the bench

Background: [link policy](../link-policy.md#a-phy-that-stops-answering).

> **To be verified on hardware:** this test has not been run on a board yet. What it should show is below, not a result.

The test stands in for a wedge, a PHY that stops answering, without a PHY register write.

It holds MDC low at the SoC pad with the port up, so every read should return 0xffff.

Choose the hold first. Without the INT pin, 10 s is enough.

With the INT pin armed and the link up, hold 16 s. A poll then reads the PHY only every 10 s.

The hold must also cover the two silent polls a second apart before the reset.

On the **board**, save the MDC pad register (MDIO0_MDC, `0x000f4160`). Go on only if it printed a value:

```sh
kept=$(devmem 0x000f4160 32); echo "kept: $kept"
```

Then set the restore first, and hold MDC, here for 10 s.

The trap writes the value back when the shell exits (0), is interrupted (2) or is told to stop (15):

```sh
trap 'devmem 0x000f4160 32 "$kept"' 0 2 15
devmem 0x000f4160 32 0x00000007; sleep 10; devmem 0x000f4160 32 "$kept"
```

`0x00000007` is GPIO mode, pull-down on, receiver off. MDC should then stay low, so the PHY should see no edge.

If the reset path works, the log should show `Link is Down` at the first silent poll, the reset line at the third, and the link back a few seconds after MDC returns.

A 10 s hold with the pin armed can end before the first silent poll, and then no reset follows.

The PHY would then have been reset while MDC was held, so it should be set up at the first poll it answers.

A held MDC makes no edge: no frame, and so no write, can reach the PHY.

This test can show the reset path and the set-up on the board. It cannot show that a pulse ends a wedge inside the PHY: only a real wedge can.

`validation/pb2-tsn/test-dp83867-mdio-check.py` covers the model cases. Its set-up is a stub: it shows when the set-up runs and what it reads back, not what it writes.

## INT pin: testing it on the bench

Background: [link policy](../link-policy.md#the-int-pin).

The sampler runs on the board and reads the board's own counters. Start it from the build host, in the repository root, so the record lands there:

```sh
ssh bosphorus 'sh -s eth0 60' < validation/pb2-tsn/bench-intpoll-sample.sh > intpoll.csv
python3 validation/pb2-tsn/bench-intpoll-summary.py intpoll.csv
```

The first line records the MDIO reads and the counters once a minute for an hour, on an idle link.

It stops with an error, exit 1, if a read fails: the run counts only if it exits 0.

Run the second line only after that. The summary reads the record. It rejects a record that is not a whole 60-minute run.

That is fewer than 61 samples or less than 60 minutes, a gap over 90 s, a missing column, or a counter going back.

The kernel's fixed-link bus (`fixed-0`) has no real PHY and is never read: its column is printed, not checked.

It fails when any row below is not met.

| Checked | Pass |
|---|---|
| `int_poll_state` | 1 in every sample |
| Counters that stay still on an idle link | none rose: the MDIO faults, 0048 to 0050's counters, and seven of the pin's (`int_polls_event`, `int_polls_unconfirmed`, `int_missed_changes`, `int_full_runs`, `int_arm_failures`, `int_isr_invalid`, `int_mode_mismatch`) |
| MDIO reads | at most 1900 an hour, and at least 5 for each safety poll; with `--forced`, at most 3000 and at least 8 |
| Polls | 13500 to 14500 an hour, at least 95 % of them skipped |
| Safety polls | 300 to 400 an hour |

`--forced` is for a link with autonegotiation off. Its safety polls read CTRL1000, STAT1000 and BMCR again too: 8 reads, about 2880 an hour.

`--baseline` reads an image without the pin. It checks the MDIO fault counters and that the bus counts, and prints the rates as recorded, not as a pass.

Link drops and stream gaps are not in that record: they need the board's log and the stream checks.

## INT pin: results on the board

Background: [link policy](../link-policy.md#the-int-pin).

Measured on 2026-12-23 on a PocketBeagle 2 with the Ethernet Cap rev B, linked at 1000 Mb/s full duplex to another PocketBeagle 2.

The 4.1.0 image with the pin was compared with 4.0.4 final, without it.

One hour each, both records whole, the link up throughout. The two hours did not carry the same traffic.

During the 4.0.4 hour, the board received a stream from the partner, about 8000 frames a second.

The stream stopped with the reboot into 4.1.0, so the hour with the pin was idle.

| Per hour | Without the pin (with the stream) | With the pin (idle) |
|---|---|---|
| MDIO reads | 14065 | 1757 |
| Polls: skipped, safety | | 13712, 351 |
| Summary | recorded | PASS |

The reads fall to an eighth, as the host model expects.

The received stream should not change the read count. This is from the drivers, not measured.

In both images the polls come from a timer, and each makes a fixed set of reads while the link stays up.

Received frames are looked at only after a reading of the link down (0050). No such reading came in either hour: `link_down_debounced` and `link_down_vetoed_rx` stayed 0.

Seven link losses each: the partner's port set down for 10 s, then up. Both boards' link events were stamped on one host clock.

A loss is timed from the partner's own link-down line to this board's. A return is timed from the partner's port-up line to this board's link-up line.

A return includes the autonegotiation: 2.7 to 2.9 s pass before the partner itself has the link.

| | Without the pin | With the pin |
|---|---|---|
| Loss reported, mean (min to max) | 1.756 s (1.351 to 2.288) | 1.380 s (1.085 to 1.464) |
| Link back, mean (max) | 6.119 s (6.511) | 6.046 s (6.556) |

With the pin, over the 7 losses, `int_polls_event` rose by 7: each loss was read through the pin. `int_missed_changes`, `int_polls_unconfirmed` and `int_full_runs` stayed 0.

So no safety poll found a loss, and no run of full polls started. The test compares the two columns:

| Check | Rule | Measured |
|---|---|---|
| Losses | with the pin, reported at least 0.3 s sooner on average | 0.376 s sooner |
| Returns | with the pin, within the largest without it plus 0.1 s | met |

Why the difference is about 0.375 s: without the pin, a loss waits for the next poll, up to 1 s and 0.5 s on average.

With the pin, it waits for the next 250 ms tick, 0.125 s on average.

The spread of the times shrinks the same way. No loss is reported in under a second, with or without the pin. The records do not split that time.

| Likely part of that second, the same in both columns | Removed by the pin |
|---|---|
| the partner's PHY keeping the link up for a while after its port is set down | no |
| this PHY declaring a 1000BASE-T link lost only once the partner's signal has stayed away | no |
| 0050's 250 ms wait before a reading of the link down is used | no |
| the wait for the next poll | yes |

Cable pulls are not in these figures: they need a person at the bench.

### Two counters that moved during the losses

`int_isr_invalid` rose by 3 over the 7 losses with the pin, and stayed still in the idle hour.

It counts the full polls whose ISR read has bit 7 or 9 set, both reserved bits.

A misread of 0xffff counts too, and a poll with such a value cannot confirm the link.

All three came at polls that changed the link, or with the link down.

`int_polls_unconfirmed` stayed 0, so they changed nothing. Whether these were reads that went wrong or values the PHY really gave is not known.

On an idle link the counter must stay still; the summary checks that.

`mdio_read_ns_max` rose during the losses: about 8.6 ms without the pin and 8.8 ms with it. On the idle link it was about 2.6 ms at most.

It is the time of the longest single PHYIDR2 check read (0052).

No `mdio_check_*` fault rose, so a long read was slow, not wrong. It happened in both runs, so it does not come from the pin.

Its cause is not known.

The bus is driven by software, so a read's time includes any wait in the middle of it, for the bus lock or of the reading thread.

## Using these results

Each result holds for the build, board and load it names.

After a change to the PHY driver, the pad setting or the device tree, repeat the procedure on a board.

Record the build ID, the load and the date with the new result, and compare it with the one here before you replace it.
