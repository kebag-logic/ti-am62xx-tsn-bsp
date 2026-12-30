# Ethernet link policy

**Level: Developer**

The bridge neither sends nor honors PAUSE frames. EEE is disabled. Advertise the supported link speeds without flow control.

The device tree contains `eee-broken-100tx` and `eee-broken-1000t` on the PHY, a DP83867 or an RTL8211F ([two PHYs](network/two-phys.md)). The build checks these properties in the compiled device tree.

`res/tdm8-pb2/check-ethcap-dtb.sh` rejects a tree that differs from [its table](network/two-phys.md#what-the-build-checks), so also one without them. `validation/pb2-tsn/test-linkpol-dt.py` includes negative fixtures.

On the ethcap boot, S05avb-link installs the strict TX layout, opens eth0 held, and programs RX rules while the PHY trains.

With an automatic static IPv4 or DHCP profile, S40 adds the IP configuration to the prepared port.

Profiles with custom pre-up commands or MAC settings retain their ifup order.

The shaper programs the attached PHY.

At attach the PHY can briefly advertise PAUSE.

Its steady-state advertisement must have both PAUSE bits clear and EEE disabled.

S95avb checks the local PHY registers before starting the stack.

A failed policy check takes eth0 down: PAUSE or EEE read back from the PHY, or a register `milan-phyreg` cannot read.

Only a PHY not attached to eth0 yet shows no policy: `SIOCGMIIPHY` fails with `EINVAL`, `EOPNOTSUPP` or `ENODEV`. Any other error is a failure.

While eth0 is open, the check reads such a PHY again for 3 s, then reports `PENDING` (exit 3). The boot spends that wait once; later checks go on at once.

`PENDING` stops neither the boot nor the stack, and does not fail the boot gate. The policy is already set: PAUSE off at attach, EEE off in the device tree.

`PENDING` goes to syslog as a warning, not to the kernel log.

After each admission with a `PENDING` check, `avb-link.sh verify-pending` checks that open of eth0 again every second, for 300 s at most.

One verifier runs at a time; the next admission's replaces it, and `S95avb stop` ends it. It ends too when eth0 closes or opens again.

A violation it reads then takes eth0 down and keeps the stack, if that open is still current. A PHY never attached is logged as an error.

A port closed between S05 and admission is opened again before admission.

If the check fails after an early start, S95 stops the bridge and gPTP before S99bootgood checks the slot.

With no carrier the local checks still run, and the USB gadget and controller endpoint can start.

Run `avb-link.sh check` with carrier to collect the partner registers as well.

`milan-phyreg` reads Clause 22 and indirect MMD registers. It checks for interference with PHY-driver accesses and rejects inconsistent reads.

Do not change link settings while collecting register evidence. Capture PAUSE counters before and after traffic when validating a peer.

PAUSE uses EtherType `0x8808`, opcode `0x0001`. Priority flow control uses opcode `0x0101`; neither is enabled by this release.

```mermaid
flowchart LR
    Read{BMSR reads link down, link was up} -->|PHYSTS shows new speed or duplex| Down[Link down at this poll]
    Read -->|otherwise| Wait[Count good frames over 250 ms]
    Wait --> Rose{Count rose, PHYSTS matches the MAC?}
    Rose -->|yes| Keep[Keep the link]
    Rose -->|no| Again[Read BMSR again, check PHYSTS]
    Again -->|up, complete, matching| Keep
    Again -->|otherwise| Down
    Silent[Three silent polls, 2 s or more] -->|reset line given| Reset[Pulse reset, set the PHY up again]
```

*How a link-down reading is checked before the link goes down, and what a silent PHY gets. Each step is explained below.*

## Bad reads on a polled PHY

The DP83867 has no interrupt on either board, so the kernel polls it.

On the Ethernet Cap a poll reads the PHY only when its INT pin asks, or on a timer ([the INT pin](#the-int-pin)).

On the AM62x the kernel drives the MDIO bus bit by bit. A read the PHY does not answer returns `0xffff`.

In BMCR, `0xffff` has the autonegotiation restart bit set. The kernel's generic code takes that for a link going down, until the next poll.

Such a drop stops every stream on the port for a second, and the controller counts a `LINK_DOWN`.

A 4.0.4-rc2 soak on the PocketBeagle 2 had five such drops. A bad BMCR read is the suspected cause; no MDIO trace was taken.

The DP83867 driver now reads BMCR once more in one case only (ethcap patch 0048): the link was up, and the value shows a restart and reserved bits.

- The second value is used only if it is valid and the BMSR read that follows shows the link up. Otherwise the link goes down, as before.
- It is not used either when PHYSTS shows the link at a speed or duplex the MAC does not have.
- The link then goes down once, and comes back up with the MAC at the new speed.
- BMSR is read once, as at a clean poll, only after a valid second BMCR value.
- Everything else is as before: PHYSTS, MDIO errors, a link that was down, a forced link.
- `ethtool --phy-statistics eth0` reads no PHY register. `mdio_invalid_bmcr_seen` counts BMCR values with a reserved bit; `mdio_invalid_bmcr_repaired` counts those replaced.
- Each BMCR re-read is logged, rate limited, with both BMCR values and the BMSR value or error.
- A count is a number of invalid register values, not of link drops. Attributing a drop needs its log line, the carrier change and the link partner's view.
- A count that keeps rising points at the MDIO bus (its wiring or its manual-mode timing), not at the Ethernet link.

## A link-down BMSR reading, read again

4.0.4 soaks on the PocketBeagle 2 Ethernet Cap show one `Link is Down` every 10 to 20 minutes, and `Link is Up` at the next poll.

At those drops `mdio_invalid_bmcr_seen` stays 0: BMCR read correctly. The PHY's own status register, PHYSTS, showed the link up in every sample, with no receive errors.

So BMSR, read once per poll, read the link down while the link was up.

The AM62x drives MDIO in manual mode on purpose: erratum i2329 (SPRZ487) reports false link-down status from the hardware MDIO engine.

That engine stays off, and MDC stays at full speed.

The DP83867 driver now reads BMSR once more in one case only (ethcap patch 0049).

- The PHY is polled with autonegotiation on, and the link was up before the poll.
- BMCR read valid at once, so 0048 did not read it again.
- The BMSR value shows the link down or autonegotiation not complete.

The link stays up only if the second value shows the link up, autonegotiation complete and no fixed-zero bit (15, 10, 9, 7).

It also needs PHYSTS to show the link up, at the speed and duplex the MAC has.

A link back at a new speed or duplex goes down, then up at the next poll.

PHYSTS's link bit does not latch. So a real loss whose second BMSR read is itself misread as up still goes down at this poll (ethcap patch 0050).

In every other case the first value is used, and the link goes down at this poll, as before.

The SK-AM62B-P1 boots the same kernel. Its DP83867 PHYs are polled and its MDIO runs in manual mode too, so ethcap patches 0048 to 0052 act there as well.

0053 needs a PHY reset line, which the SK's device tree does not give.

### Why at once, and not at the next poll

BMSR's link bit latches low until read (IEEE 802.3 22.2.4.2.13). The first read clears the latch; the second shows the link as it is now.

- A real loss reads down twice and goes down at the same poll. Waiting for the next poll would delay every real loss by one second.
- A 1000BASE-T link that fails stays down for `break_link_timer`, 1.2 to 1.5 s (802.3 clause 28), before it can come back.
- A real loss is therefore still down when the second read runs, after the 250 ms wait of the next section.
- The extra read happens only on a link-down reading. A clean poll still makes its four reads: PHYSTS, BMCR, BMSR and PHYIDR2 (the MDIO check).
- With the INT pin, a full poll reads ISR before them.
- Nothing is kept from one poll to the next.

### What it does not hide, and what it cannot catch

- A cable pull goes down at the first poll after it, and comes back at the poll after the cable is back.
- A new speed or duplex is never hidden.
- Two bad BMSR reads in a row still drop the link for one poll, unless the MAC is receiving frames (next section).
- A real drop that is over by the poll, at the same speed and duplex, is not reported. Its frames are lost either way; the counter and log record it.
- After a second BMCR read (0048), BMSR is not read again: the first read has taken the latch.

### Reading the counter

`ethtool --phy-statistics eth0` shows `link_down_debounced`: the BMSR readings not used. It reads no PHY register.

Each second read is logged, rate limited, with both BMSR values: `link kept up`, or `link down` with the reason.

A rising `link_down_debounced` with PHYSTS up and no receive errors points at BMSR reads on the MDIO bus, not at the Ethernet link.

`validation/pb2-tsn/test-dp83867-mdio-check.py` runs the driver against a model of the PHY. It checks a single bad reading, a real loss, a short drop, a speed change and a cable pull.

## Frames received: the link is up

A link that is down receives no frames. Before BMSR is read again, the driver asks the MAC whether frames still arrive (ethcap patch 0050).

- It reads the MAC's count of good frames received, waits 250 ms, then reads PHYSTS and the count again.
- If the count rose, and PHYSTS shows the link up and resolved at the MAC's speed and duplex, the reading is not used.
- Otherwise BMSR is read again, as in the previous section, and checked against the PHYSTS just read.
- When the poll's PHYSTS already shows a new speed or duplex, there is no wait: the link goes down at once.

### The 250 ms window

A Milan link receives class A stream frames 8000 times a second: 250 ms holds some 2000 of them.

Without streams, a port whose link partner is the gPTP master receives Sync 8 times a second. 250 ms is two Sync intervals, so one lost Sync does not matter.

A port that is itself the master may receive only Pdelay messages, once a second. Then the count may not rise, and the second BMSR read decides.

### Where the count comes from

The driver reads the MAC through its ethtool `get_eth_mac_stats`, the IEEE 802.3 `aFramesReceivedOK` counter, as `ethtool -S eth0 --groups eth-mac` reads it.

On the AM62x that is the CPSW port's hardware `rx_good_frames`. It counts every good frame the port receives, whichever queue or socket takes it.

- Counting needs no MDIO read, and no change to phylib or to the Ethernet driver.
- Phylib has not taken the link down yet, so the MAC port is still enabled while the driver counts.
- The counter is 32 bits wide; the difference is taken modulo 2^32, so a wrap in the window is harmless.
- A MAC that reports no such count, or a PHY with no network device, gets the second BMSR read only.

### The cost

- A real loss receives nothing in the window, so it still goes down at the poll that first reads it.
- It goes down about 0.25 s later than before: `msleep(250)`, then two MDIO reads (PHYSTS, BMSR).
- With the read times measured under load (up to 12 ms each), that is at most some 0.3 s, on top of the poll's one second.
- The wait happens only on a link-down reading. A clean poll does not wait.
- During the wait phylib holds the PHY's lock: `ethtool` queries on the PHY and stopping the port wait too. The MDIO bus stays free.
- An `ethtool` query holds rtnl, so every other user of rtnl waits with it.

### What it does not hide

- A new speed or duplex: PHYSTS is read after the wait, so a link back at a new mode during it goes down.
- A PHYSTS read that fails after the wait takes the link down, as before.
- A PHYSTS read after the wait that shows the link down takes it down, even if the second BMSR read is misread as up.
- A real drop that is over by the poll, at the same speed and duplex, is not reported, as with the second read.

### Reading `link_down_vetoed_rx`

`ethtool --phy-statistics eth0` shows `link_down_vetoed_rx`: the link-down readings not used because frames arrived.

Each is logged, rate limited, with the BMSR value, the number of frames and PHYSTS, ending `link kept up`.

A rising `link_down_vetoed_rx` while streams run cleanly confirms that the link-down readings came from MDIO, not from the wire.

## A link coming up

A poll reads PHYSTS first, then BMCR and BMSR.

phylib gives the MAC the mode of the poll that brings the link up. While the link stays up it gives no other.

The one exception is PHY_UP with the link kept up (`ethtool -s` with no autonegotiation restart, a resume). Only the INT pin's mode check covers that case.

A link that comes up between those reads shows no link in PHYSTS (SNLS484J table 8-16).

Its speed and duplex bits then read 10 Mb/s half duplex, or the mode of the link before: 0xa802 is 1000 full with the link bit clear.

The MAC would then keep that mode while the PHY runs at another. No fault is needed: a cable plugged in, or a partner's port brought up.

One misread on this bus can also show a valid, wrong mode: read one bit late, 1000 full (0xaf02) is 0x5e05, 100 half.

So at the poll that brings a polled link up, autonegotiated or forced, the driver checks PHYSTS (ethcap patch 0056):

- A value counts if it shows the link up and resolved, at phylib's mode or at the mode of the value read just before it.
- phylib's mode comes from the partner's abilities, or from BMCR with autonegotiation off. PHYSTS's bit 11 is then set too (datasheet table 8-16).
- The PHY's mode can differ from phylib's: after a downshift, or with a partner found by parallel detection. Two values in a row then decide.
- The poll's own value counts in the usual case, with no extra read. Otherwise PHYSTS is read up to twice more.
- If none counts, the link stays down for this poll. The next poll, a second later, checks again.
- After two such polls running, two of a poll's three values at one mode, link bit set, take the link up at that mode. Bit 11 may be clear.
- The driver logs that, rate limited. A PHYSTS that never shows the mode resolved still gets a link, two seconds late.
- With no two such values, the link stays down and the next poll decides again.
- A value showing no link, read as 0xffff or at the reserved speed code never takes the link up. One misread value never sets the mode.
- A failed first PHYSTS read is an error, as before. A failed later read does not count.

A value shows the link up and resolved if read, not 0xffff, not the reserved speed code 11, with the link and resolved bits set.

0048 to 0050 and the INT pin use the same test.

A missed BMSR read (0xffff) with the link down brought the link up in 4.0.4.

PHYSTS shows no link there, so it is now held down, however many polls running miss that read. The next poll reads BMSR again.

A link coming up is given to the MAC up to a second after it is up, at the first poll. Each held poll adds a second.

### Reading `link_up_physts_again`, `link_up_held` and `link_up_unresolved`

`ethtool --phy-statistics eth0` shows three counters. The first two count link-up polls, not link-ups:

- `link_up_physts_again`: link-up polls whose first PHYSTS value did not count, so PHYSTS was read again.
- `link_up_held`: those of them where no value counted, and the link was held down. Each delays the link by a second.
- `link_up_unresolved`: links taken up after two held polls running, at a mode no second value confirmed.

All three stay still on a steady link. A link-up whose values agree by the hold limit adds at most 3, 2 and 1.

More held polls follow while no two values agree. A poll that reads the link down in between starts the count again.

A missed BMSR read with the link down adds 1 to the first two, with no link-up.

### A missed read that looks like a fault

Bit 15 of STAT1000 says that the two PHYs could not agree on master and slave. phylib then stops the PHY until eth0 is closed and opened.

On a full status check the driver reads STAT1000 for the role. Only completed autonegotiation adds the partner read covered here. A valid fault on that read stops polling.

A full check is any poll that does not find the link up before and after. A missed read (`0xffff`) has bit 15 set too:

| The missed read falls | Without the guard |
|---|---|
| as the link comes up | no link |
| at the poll after a drop and return within a second | the PHY is off, but eth0 still shows a carrier |
| with the cable out, a BMSR read missed too | no link when the cable comes back |

So a polled DP83867 reads STAT1000 in its own driver (ethcap patch 0061). A read clears bit 15, so the first readable value decides:

- With bit 15 set it is a real fault, and the PHY stops as before. `dmesg` says `Master/Slave resolution failed`, then a warning with `returned: -67`.
- `0xffff`, or a reserved bit set beside bit 15, is no answer. The driver reads once more. Unless that shows a real fault, the link is held down for this poll.
- Bit 15 without the partner's offer of 1000 Mb/s (bits 11 and 10) is treated the same way (ethcap patch 0063). See below.

A word read one bit late can have bit 15 set, and nothing in the reserved bits:

| Read | Late, it looks like | Why |
|---|---|---|
| `0x7800`, this board is master | `0xf001` | bit 14, the role, moves into bit 15 |
| register 13 instead of 10, `0x401f` | `0x803f` | the extra clock edge fell in the register address |
| register 5 instead of 10, `0xc001` | `0x8003` | the same, with a partner that offers no 100 Mb/s |

The PHYs choose master and slave only once both have offered 1000 Mb/s. So a fault without the partner's offer is a bad read.

**What stays:** some late words show the partner's offer too. Nothing in them shows that they are wrong:

| Read | Late, it looks like | When |
|---|---|---|
| `0x7c00` | `0xf801` | this board is master, and the partner also offers 1000 Mb/s half duplex |
| register 5 instead of 10, `0xc401` | `0x8803` | the partner offers PAUSE, and no 100 Mb/s |
| the same, `0xcc01` | `0x9803` | such a partner, with both PAUSE bits |

They stop the PHY, as in 4.1.0. Close and open eth0.

PAUSE is bit 10 of register 5. One bit late it looks like bit 11 of register 10, the offer of 1000 Mb/s.

An offer of 100 Mb/s lands in the reserved bits, so that such a word is known as a bad read.

The low digits vary: they count idle errors. `0x7801` reads as `0xf003`, and is known as a bad read too.

A held poll reports no speed, duplex or role. The next one, a second later, reads everything again. The link comes back once these reads are good.

`link_up_fault_unread` counts the held polls, and `dmesg` says `STAT1000 not read, then` with the second value. On a steady link the counter stays still.

Normal successful polls are unchanged. A valid fault skips the kernel's second, diagnostic CTRL1000 read. A read that ends with an error stops the PHY as before.

### The training at probe and register 9

With `kebag-logic,boot-training` the DP83867 starts training before eth0 opens. The driver then changes two bits of register 9 (CTRL1000) and writes the word back.

If it wrote back a missed read, the PHY would get `0xfeff`: a test mode in bits 15 to 13, and the role of master forced.

In 4.1.0 this stayed until eth0 was closed and opened.

Now the driver reads until two reads running give the same word, four times at most (ethcap patch 0064). It never takes a word with a test mode.

- If no two reads agree, it does not write the register. `dmesg` says `CTRL1000 not read at probe`, and training starts when eth0 opens.
- When eth0 first opens, the whole word must be what the driver wrote. If not, the PHY is reset and set up in full.
- Until now only the offer was compared.

**What stays:** two reads running that are wrong in the same way are believed. Two late ones give `0x0601`: the right offer, and a wish to be master.

And the kernel's own code changes the same two bits each time eth0 opens, without this check. That needs a change in the kernel itself.

`validation/pb2-tsn/test-boot-training.py` gives the driver each kind of bad read, on a model. No board has shown this fault.

## MDIO timing at the pins

On the AM62x the kernel drives MDIO by software, through one register of the MDIO module (`MANUAL_IF`): MDC, the MDIO data bit and its output enable.

mdio-bitbang spaces the changes with fixed delays: 250 ns around each MDC rising edge when sending, 350 ns from the rising edge to the sample when receiving.

IEEE 802.3 sets MDC high and low to at least 160 ns (22.2.2.11), and MDIO's timing against MDC's rising edge (22.3.4).

22.2.4.5 sets the frame: preamble, start, opcode, PHY and register address, turnaround, data.

The DP83867 is far more tolerant (SNLS484J 6.8): MDC up to 25 MHz, and its MDIO output valid 0 to 10 ns after the rising edge.

### What the soaks showed

Under the loops, some reads come back shifted: BMCR 0x1140 as 0x2281 or 0x1281, PHYSTS 0xaf02 as 0x5e05, 0xae05 or 0xbe05.

From some bit down, each bit holds the next one, and bit 0 holds the released bus (1). The PHY was one MDC rising edge ahead of the host.

Later the PHY stopped answering MDIO altogether for 40 minutes. The link partner saw no drop, but the kernel reported the link down all that time.

0048 reads BMCR as 0xffff twice and takes the link down before 0049 or 0050 act. Those patches do not change it.

A reboot cleared it. A reboot pulses the PHY's reset line, and also starts the SoC's MDIO module afresh.

The driver now pulses that line itself ([a PHY that stops answering](#a-phy-that-stops-answering)).

### Posted writes: what they can and cannot do

Each MDC or MDIO change was a read of `MANUAL_IF`, then a posted write. The CPU runs the next delay while the write may still be on its way.

- Under load, an edge can land late, and the interval after it shrinks. The read of the next change still bounds it: at least one register read.
- A late edge can only shorten a pulse or make a sample early. Writes reach the module in order: the pins get no edge the host did not send.
- So posting cannot make the PHY one edge ahead: it cannot explain the shifted reads above.
- With the DP83867's 10 ns output delay, one register read between edges is enough. Posting alone does not corrupt its reads.

Ethcap patch 0051 removes the doubt anyway. The driver keeps the register's value, writes it, then reads it back, so each delay starts once the write has reached the module.

- The register is read once per change, as before: the same number of register accesses per pin change, and no added delay.
- Enabling the MDIO output first sets the idle level, as the old read of the pin did.
- A read-back that does not show the MDC or output-enable bit just written is logged.

The places where a posted write came before a timing delay (Linux 7.3):

- `mdiobb_send_bit`: the data write before the 250 ns setup delay; the MDC rising write before the 250 ns high time.
- `mdiobb_get_bit`: the MDC rising write before the 350 ns from the edge to the sample.
- The turnaround: `set_mdio_dir(0)` before the first receive bit, in both read and write frames.
- The start of a frame: `set_mdio_dir(1)` before the first preamble bit.
- davinci_mdio's own register writes have no timing delay after them.

### Can a shifted frame become a write?

A slipped edge in the command shifts the bits the PHY decodes.

For the cap's PHY at address 0, no one or two slips in a read frame make a write.

The slipped frame reads another register, carries an invalid opcode or start, or is not taken. Three slips in one frame would be needed for a write.

### The MDIO check

Once a poll, the DP83867 driver reads PHYIDR2, whose value is known, and times the read (ethcap patch 0052). It adds one read to each poll that reads the PHY.

`ethtool --phy-statistics eth0` shows these counters:

- `mdio_check_reads`;
- `mdio_check_bit_late`: one MDC edge more at the PHY;
- `mdio_check_bit_early`: an edge missed, or a sample taken before the PHY's output;
- `mdio_check_no_answer`: 0xffff;
- `mdio_check_other`;
- `mdio_read_ns_min` and `mdio_read_ns_max`.

Each wrong read is logged with both values and the read's time. MDC runs 64 periods per read, so 64 divided by `mdio_read_ns_min` bounds its average rate.

If `mdio_check_bit_late` keeps rising with 0051, the extra edges come from the MDC line itself, not from software timing.

It did. The next section shows the pad change that removed them on the bench.

`validation/pb2-tsn/test-mdio-manual-timing.py` runs the kernel's MDIO code against a model of posted writes and of a PHY, with and without 0051.

### The MDC pad's drive strength

The Ethernet Cap's device tree sets the MDC pad (ball AD24, pad 0x160) to slow drive. The pad word is 0x00090000: the kernel's `PIN_OUTPUT | PIN_DRIVE_STRENGTH_SLOW`.

The drive strength field is bits 20:19: 0 nominal, 1 slow, 2 fast. The impedance of each code on this pad is not in any document here.

The SK-AM62B-P1 keeps nominal drive. Its MDIO bus is the board's own, with another layout, and was not measured.

#### The measurement

This part moved: [MDC pad: the measurement](developer/phy-measurements.md#mdc-pad-the-measurement).

#### The reading

This part moved: [MDC pad: the reading](developer/phy-measurements.md#mdc-pad-the-reading).

#### Checking it

- At build: `res/tdm8-pb2/check-ethcap-dtb.sh` refuses a cap DTB whose MDC pad is not 0x00090000.
- On the board: `validation/pb2-tsn/board-linkpol-check.sh`, check 4, reads the pad register with `devmem 0x000f4160 32`. It must read 0x00090000.
- The mdio_check counters above should stay at or near 0 under load.

Every bench arm and the soak wrote the pad by hand after boot. On a board booted with this device tree, check 4 shows that the tree set it.

## A PHY that stops answering

Once, under load, the cap's DP83867 stopped answering MDIO: every read returned 0xffff, the released bus, for 40 minutes. The link stayed down until a reboot.

The driver now resets such a PHY through its reset line and sets it up again (ethcap patch 0053).

Expected, not yet shown: that the pulse ends a wedge inside the PHY.

A reboot ended the one wedge seen. A reboot also restarts the SoC's MDIO module, so that evidence does not tell the two apart.

The reset path has not run on hardware yet: the bench test below is the plan. If a wedge outlasts the resets, a reboot remains the fallback.

### What the driver does

- A poll is silent when its first status read (PHYSTS) and its last read (PHYIDR2, the MDIO check) both return 0xffff, with the link down.
- With the INT pin, ISR is read before PHYSTS and not counted.
- After three silent polls running, at least 2 s after the first, the driver pulses the PHY's reset line.
- The pulse takes the device tree's delays: 100 µs asserted, then 1 ms before the first read.
- Once PHYIDR2 answers, the driver sets the PHY up again as phylib does at attach: soft reset, RGMII delays, FIFO depth, lane swap, then the advertisement, and autonegotiation restarts.
- Nothing is written to the PHY before it answers.

A write on this bus reports no error, so the driver reads the set-up back: the RGMII delays, then PHYIDR2.

Until the set-up reads back, the link is held down, even if the PHY links on its reset values.

A set-up that does not take is made again at the next two polls, then every 30 s.

phylib then brings the link up as after any loss.

### Why three polls

Under load the bench sees a few wrong reads an hour, never two polls running. Three silent polls are six reads in a row with no answer.

The link is already down at the first silent poll: BMCR read as 0xffff has the restart bit set. Waiting costs time, not frames.

A poll that `ethtool -r` makes counts too. The 2 s floor keeps three such polls in one second from resetting the PHY.

### The cost

- The link is down from the first silent poll. The reset comes at the third, about 2 s later.
- A 1000BASE-T link then needs some seconds of autonegotiation. The bench test gives the time on the board.
- A downshift count, a forced MDI or MDI-X, Wake-on-LAN or loopback set through `ethtool` go back to their defaults, as at attach.
- On other boards, LED modes set at probe and an SGMII in-band setting are not set again.

### A PHY that stays silent

Resets are at least 30 s apart. While the PHY stays silent the gap doubles: 30, 60, 120, 240, then 480 s.

A dead PHY therefore costs one reset pulse every 8 minutes, and its link stays down. A PHY that answers again returns the gap to 30 s.

The SK-AM62B-P1's device tree gives its PHYs no reset line: the driver never resets them.

Only the 0xffff signature is handled. A bus held low, with every read 0x0000, takes the link down and is never reset.

By hand, `ip link set eth0 down`, then `up`, also pulses the reset line: closing the port detaches the PHY, which asserts it.

On the SK there is no line, so there it is only a soft reset.

### What the log shows

`ethtool --phy-statistics eth0` shows `mdio_wedge_resets`, the resets made. `mdio_check_no_answer` rises by one each silent poll.

A silent run logs the link going down, its first unanswered PHYIDR2 read, one line per reset, and one line when the PHY answers again:

`MDIO: no answer for 2000 ms (3 polls): PHY reset through its reset line (1 in all), the next no sooner than 30 s later`

`MDIO: answers again after 4000 ms of silence`

A dead PHY logs some 190 lines a day.

### Testing it on the bench

This part moved: [PHY reset: testing it on the bench](developer/phy-measurements.md#phy-reset-testing-it-on-the-bench).

## The INT pin

On the Ethernet Cap, the PHY's INT/PWDN pin has a GPIO line of its own: ball E19, header pin P1.06, `GPIO1_13`, with a 2.2 kΩ pull-up.

The SoC's GPIO controller interrupts on edges only, and the pin is a level. So the PHY stays polled, but the driver reads the line first (ethcap patch 0055).

The cap's device tree names the line: `kebag-logic,int-poll-gpios`. The SK-AM62B-P1 shares its PHYs' pins with the PMIC, has no such property, and is polled as before.

### What the driver does

- When it sets the PHY up (`config_init`: attach, `ip link set eth0 up`, a reset), the driver arms the pin and tests it.
- Arming enables four events on the pin: link status, speed and duplex changed, and autonegotiation complete.
- The test: released, the line must read high; forced by the PHY (CFG3 `FORCE_INTERRUPT`), low; released again, high.
- The test shows that the line is this PHY's pin, at the device tree's polarity.

With the pin armed and the link up, phylib polls every 250 ms. Each poll reads the line first:

- Asserted: a full poll.
- Released, and the next full poll not yet due: the poll ends there. One GPIO read, nothing on MDIO.
- Released, the next full poll due: a full poll, the safety poll.

A full poll reads ISR first, which releases the pin, then the link status as before: 0048 to 0053 unchanged.

An event during the poll latches in ISR again and asserts the pin for the next one.

With the link down, or the pin not armed, every poll is full and a second apart, as without the pin.

### When the next full poll is due

A full poll confirms the link when all of these hold:

- the link was up before the poll and is up after it;
- the poll's PHYSTS shows the link up, resolved, at the mode the MAC was given;
- ISR was read, with no reserved bit set;
- none of 0048 to 0052's counters moved during the poll.

After a confirming poll, the next full poll is due 10 s later. After any other full poll, it is due at once: the next poll reads the PHY.

A PHYSTS value counts only if it is valid: read, not 0xffff (no answer), not the reserved speed code 11.

### The MAC's mode

phylib gives the MAC a mode only when the link comes up. The driver keeps that mode, also through settings applied with `ethtool` while the link is up.

ISR and BMSR's link bit are latches, and a read takes them. Another reader, or a misread, can take a loss's latch.

The link then seems up throughout, while it came back at another speed or duplex. The MAC keeps the old mode.

So at each full poll with the link up before and after, the driver compares PHYSTS with the MAC's mode:

- PHYSTS up at another mode, and read again up at the same mode: the link goes down for this poll. The log names both modes.
- The next poll, a second later, brings it up at the PHY's mode.
- Anything else keeps the link and the MAC's mode. This check never takes the link down on one PHYSTS read.
- 0048 to 0050 decide as without the pin: 0049 can take the link down on a latched BMSR and one PHYSTS read.
- phylib's speed and duplex stay the MAC's while the link stays up.

This check runs at every full poll, armed or not.

A link that comes up between a poll's PHYSTS and BMCR reads is checked at that poll, pin or not: see [A link coming up](#a-link-coming-up).

A diagnostic read of ISR (register 0x13), with `milan-phyreg` for one, takes the PHY's events.

The next safety poll, up to 10 s later, finds only what they left: a link still down, or back at another mode.

A loss the pin missed is found by the next safety poll if the link is still down, or came back at another speed or duplex.

A drop over by then, at the same mode, leaves only BMSR's latch. With autonegotiation, 0049 reads BMSR again and keeps the link, as without the pin.

With a forced link the latch takes the link down for one poll. A latch another reader took, or a misread, leaves no trace: that drop is not reported.

### A forced link

The pin is used with autonegotiation on or off. A forced 10 or 100 link (`ethtool -s eth0 speed 100 duplex full autoneg off`) skips polls and has its mode checked, as an autonegotiated one.

PHYSTS shows the forced mode with bit 11 set: it is 1 when autonegotiation has completed or is disabled (datasheet table 8-16).

phylib does not force 1000: asked for it, it negotiates with only that mode advertised. phylib still records that link as forced, so the driver treats it as one.

On such a link 0048 to 0050 do not act, a safety poll makes 8 reads, and there is no 0050 wait.

PHYSTS bit 11 then comes from a real negotiation.

The check keeps the MAC at the PHY's mode, not at the partner's.

A forced full-duplex end facing an autonegotiating partner, which falls back to half, shows nothing in PHYSTS or on the pin.

A forced half-duplex end can match that fallback. Only both ends forced alike are sure to give a matched link.

`ethtool -s` changing a forced link's duplex: if the PHY keeps its link, the mode check at that poll takes it down. It comes back a second later at the new duplex.

That drop counts in `int_mode_mismatch` and as a loss (see [Reading the counters](#reading-the-counters)).

Whether the PHY keeps its link at such a change is not measured; the host model assumes it does.

Without the pin, the GPIO not taken at the probe, the MAC keeps the old duplex until the link next changes.

With the pin switched off at run time the mode check still runs at each full poll.

The same drop is then counted as unsampled, and the link comes back at the new duplex a second later.

A forced link coming up is checked by 0056, as with autonegotiation.

The host model has a forced link's losses, faults and mode changes (M41), and switches to and from autonegotiation (M42).

### What it changes

From the host model (`validation/pb2-tsn/test-dp83867-mdio-check.py`), not measured on the board:

| | Without the pin | With the pin |
|---|---|---|
| MDIO reads in an idle hour, autonegotiated | 14400 | 1800 |
| MDIO reads in an idle hour, forced | 25200 | 2880 |
| A link loss reported after | up to 1 s, plus 0050's 250 ms wait | up to 250 ms, plus the wait; up to 1 s after 8 full polls running (Faults) |
| A loss the pin did not signal, reported after | up to 1 s, plus the wait | up to 10.25 s, plus the wait |
| A link back reported after | up to 1 s | up to 1 s |
| A PHY that stops answering, the link up, found after | 1 s | up to 10.25 s (the safety poll) |

The pin column holds with autonegotiation on or off. The pin not armed is polled as without the pin.

With a forced mode, 0050's wait does not apply.

A loss the pin signals is then reported at the next tick, about 250 ms, or up to 1 s after 8 full polls running.

The board's figures are in [Results on the board](#results-on-the-board).

With the link up and nothing changed, a safety poll makes 5 reads: ISR, PHYSTS, BMCR, BMSR and PHYIDR2.

A forced link's makes 8: CTRL1000, STAT1000 and BMCR again too. genphy's shortcut for a link that stays up is for autonegotiation only.

A poll that keeps the link up makes 9 reads at most: one more PHYSTS read for the mode check, and 0048 to 0050's second reads.

A forced link's also makes 9 at most: 0048 to 0050 do not act on it.

Switched off at run time, each poll also reads ISR: 5 reads a second autonegotiated, 8 forced. Off at boot, 4 and 7, as without 0055.

The first poll after a write of `int_poll` also makes its set-up's reads (below).

The kernel's timer rounds the 250 ms up: about 256 ms at 1000 Hz. A real hour then has about 14062 polls, 13711 of them skipped and 351 safety polls.

Fewer reads mean fewer chances of a bad read. The link policy's other checks, 0048 to 0053, still run at each poll that reads the PHY.

The MDIO check (0052) runs at each poll that reads the PHY. On an idle link that is about 360 polls an hour, not 3600.

So `mdio_check_*` counters rise about ten times slower for the same bus. Compare them against `mdio_check_reads`, or boot with `dp83867.int_poll=0` for an MDIO soak.

### Faults

There is no fault state: the pin stays armed until the next set-up (`config_init`, or a write of `int_poll`), and each fault only changes what the next poll does.

- 8 full polls running, 2 s, with the line asserted at each: stuck low, an ISR that cannot be read, or a partner flapping faster than the poll.
- Or 8 full polls running with the line released, none confirming the link: a PHYSTS never resolved, or a counter of 0048 to 0052 moving at each poll.
- Then polls are a second apart until one is skipped, and `int_full_runs` counts the run once.
- A safety poll finds a link change the pin missed: counted in `int_missed_changes`, and a loss in `int_link_down_unflagged`. Nothing else changes.
- A read of the line fails: the GPIO returns an error, not a level. That poll is full and counts in the run of 8.
- Such a poll counts in neither `int_polls_event` nor `int_polls_safety`, and a loss it finds in `int_link_down_unsampled`.

When the arm test fails, the driver writes MICR 0 and CFG3 0x0280 (`INT_OE` set, `FORCE_INTERRUPT` clear) and reads each back, 3 tries:

- Both read back: the pin is a masked, released output. `int_poll_state` 2, a warning.
- One or both did not: `int_poll_state` 3, an error naming them. The pin may be an input, held asserted, or unmasked.
- Either way, every poll is full and a second apart, as without the pin, until the next set-up: `config_init`, or a write of `int_poll`.
- A read of the line that fails during the test fails the arm, logged as "line not read".

On a bus that loses every write, no driver can set the pin. The second-apart polls still hold.

After 0053's reset pulse, `int_poll_state` reads 3 until the PHY is set up again. The pulse left INT/PWDN an input.

4.0.4 has the pin an input all the time, and 0053 holds the link down until the set-up.

INT/PWDN is a power-down input while CFG3 `INT_OE` is clear. Held low then (a short, another device), it powers the PHY down.

So the driver never clears `INT_OE`. After a soft reset, which clears it, the driver sets it again as its first access, before it arms the pin.

A power-down that a line held low latched while the reset left the pin an input is not cleared by the driver. The link stays down.

phylib clears it at the next start of the port: `ip link set eth0 down`, then `up`. Without the pin the line is an input all the time, so this is no worse.

0055 writes only MICR 0x0000 or 0x6c00 and CFG3 0x0080, 0x0280 or 0x02c0, never a value it read. It adds no BMCR access.

The status reads, 0048's repair and phylib's resume still read or write BMCR, as without the pin.

The kernel log has one line per arm: armed, a warning, or the error above.

0042's "INT/PWDN output not confirmed" comes before it for each CFG3 write that did not read back.

The log also has one line when a run of 8 full polls starts, and one per mode the MAC was taken off.

Wake-on-LAN is refused on a PHY using the pin: MICR is the pin's, and a wake event would have no handler.

### Switching it off

`dp83867.int_poll=0` on the kernel command line switches the pin off at boot: the driver does not take the GPIO, and each poll is as without 0055, every second.

At run time, `echo 0 > /sys/module/dp83867/parameters/int_poll` switches it off (ethcap patch 0057). The next poll masks and releases the pin, each register read back.

The pin stays an output: INT_OE is never cleared. As an input, a line held low by another device would power the PHY down (SNLS484J 7.5.6.1).

The PHY is then polled every second, every poll full, as after a failed arm: `int_poll_state` 2.

`echo 1` arms the pin again at the next poll, with the same test as at set-up. A port taken down and up keeps the switch's value.

Each write counts, the same value too. So `echo 1` retries a failed arm, and `echo 0` a release that did not read back (`int_poll_state` 3).

Writes between two polls count as one, at the last value. A write during a poll sets the pin up once, at that poll or the next.

Read `int_poll_state` after the next poll to see the outcome. That poll is 250 ms or a second away, plus scheduling delay: a second is typical, not a bound.

With 0 at a PHY's probe the GPIO is not taken, so a later 1 changes nothing until the PHY is probed again: in practice, the next boot.

A bare `dp83867.int_poll` on the kernel command line sets it to 1, as for any bool parameter.

A write while the PHY is being probed may come before or after the probe's read of it.

With the pin in use, the driver holds the line, switched off at run time too. `gpioget` can no longer read E19; `gpioinfo` shows it in use.

### Reading the counters

`ethtool --phy-statistics eth0` shows the pin's counters after the others. Reading them reads no PHY register.

| Counter | Counts | On an idle link |
|---|---|---|
| `int_poll_state` | 0: no pin, or `int_poll` 0 at the PHY's probe (the GPIO not taken); 1: the pin armed; 2: not armed, the pin masked and released (a failed arm, or `int_poll` 0); 3: not armed, the pin's state not known (Faults). 2 and 3: the PHY polled every second | 1 |
| `int_polls_skipped` | polls that read nothing over MDIO | about 13711 an hour |
| `int_polls_event` | full polls the pin asked for | still |
| `int_polls_safety` | full polls with the pin released, the next full poll due | about 351 an hour |
| `int_polls_unconfirmed` | full polls with the link up before and after that did not confirm it | still |
| `int_missed_changes` | safety polls that changed the link | still |
| `int_full_runs` | runs of 8 full polls at 250 ms | still |
| `int_arm_failures` | arm tests that failed | still |
| `int_isr_invalid` | ISR values read with a reserved bit set | still |
| `int_mode_mismatch` | links taken down because PHYSTS showed another mode twice | still |
| `int_link_down_flagged` | losses found with the line read asserted: at an event poll, at the first poll after a write, or read before an `ethtool -s` set-up. A mode check's drop after the pin's event counts too. The line asserts for any event, so a set-up's own drop counts here if the pin was already asserted | still |
| `int_link_down_unflagged` | losses found with the line read deasserted: the pin had not signalled them by then | still |
| `int_link_down_unsampled` | losses found with the line not read: the pin not armed (switched off, a failed arm), the poll not gated, or the read failed. Also at an `ethtool -s` set-up's poll with the line deasserted before it: a drop the set-up itself caused, an autonegotiation restart or a duplex change | still |

Each loss a poll reports to phylib is in one of the three. A loss whose poll failed with an error, and a PHY without the pin, count in none.

At the first poll after a write of `int_poll`, an unflagged loss is not in `int_missed_changes`, which counts safety polls only.

Missed changes that repeat, or runs of full polls, point at the pin's wiring, the pull-up or the PHY's set-up, not at the Ethernet link.

A safety poll that changes the link counts as missed whatever the cause:

- another reader of ISR;
- 0048's own change on a misread BMCR;
- a change at the poll after one that did not confirm the link, a safety poll too: a loss 0049 or 0050 held up at an event poll.

### Testing it on the bench

This part moved: [INT pin: testing it on the bench](developer/phy-measurements.md#int-pin-testing-it-on-the-bench).

### Results on the board

This part moved: [INT pin: results on the board](developer/phy-measurements.md#int-pin-results-on-the-board).

### 0050's wait with the pin

0050's 250 ms wait stays with the pin. It adds 250 ms to each real loss, and the [loss test on the board](developer/phy-measurements.md#int-pin-results-on-the-board) passed with it.

The pin says that an enabled event has latched. It does not say that this poll's BMSR read is right, and the wait guards that read.

Skipping the wait on ISR's link bit would trust one more MDIO read. During that test's 7 losses, 3 ISR reads were invalid.

`int_link_down_flagged`, `int_link_down_unflagged` and `int_link_down_unsampled` count each loss by the line read at the poll that found it, for the next bench (ethcap patch 0057).

## Impact of a change

**What can break.** A check that is too loose hides a real link loss: the stack keeps sending into a dead link.

One that is too strict drops a good link, and every stream with it.

**What to retest.** On the build host, with a patched kernel tree as `KERNEL_DIR` and new folders as `NEWDIR`:

```sh
python3 validation/pb2-tsn/test-dp83867-mdio-check.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-mdio-manual-timing.py KERNEL_DIR NEWDIR
python3 validation/pb2-tsn/test-linkpol-dt.py NEWDIR
```

Each needs its own new `NEWDIR`. On a board: a cable pull and reconnect, a soak under load, and the counters this page explains.

**How to undo.** The policy is in the kernel patches and the device tree: revert, rebuild, and [try the kernel](developer/deploy-kernel.md) on the spare slot first.
