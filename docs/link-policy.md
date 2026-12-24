# Ethernet link policy

**Level: Developer**

The bridge neither sends nor honors PAUSE frames. EEE is disabled. Advertise the supported link speeds without flow control.

The device tree contains `eee-broken-100tx` and `eee-broken-1000t` on the DP83867 PHY. The build checks these properties in the compiled device tree.

`res/tdm8-pb2/check-ethcap-dtb.sh` rejects a missing property or wrong PHY. `validation/pb2-tsn/test-linkpol-dt.py` includes negative fixtures.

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

phylib gives the MAC the mode of the poll that brings the link up, and no other until the link goes down.

A link that comes up between those reads shows no link in PHYSTS. Its speed and duplex bits then read 10 Mb/s, half duplex (SNLS484J table 8-16).

The MAC would then stay at 10 half while the PHY runs at 100 or 1000 full.

No fault is needed: a cable plugged in, or a partner's port brought up.

So at the poll that brings a polled, autonegotiated link up, the driver checks that PHYSTS value (ethcap patch 0056):

- It shows the link up and the mode resolved: the MAC gets that mode. This is the usual case, with no extra read.
- Otherwise PHYSTS is read once more, and the mode taken from that value if it shows the link up and resolved.
- If neither does, the link stays down for this poll. The next poll, a second later, reads it again.
- A failed first PHYSTS read is an error, as before. A failed second read only holds the link down.

A value counts only if read, not 0xffff, not the reserved speed code 11, with the link and resolved bits set.

0048 to 0050 and the INT pin use the same test.

The check also holds down two link-ups 4.0.4 makes with the wire down: a missed BMSR read (0xffff) while the link is down. PHYSTS shows no link there.

### Reading `link_up_physts_again` and `link_up_held`

`ethtool --phy-statistics eth0` shows `link_up_physts_again`: the link-ups whose first PHYSTS value did not show the link resolved. `link_up_held` counts those held down for a poll.

Both stay still on a steady link, and rise at most once per link-up. Each `link_up_held` delays that link-up by a second.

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

The bench used a PocketBeagle 2 with the cap, under the soak load, at 1.25 GHz and a maximum zone near 84 C.

A reader asked for PHYIDR2 200 times a second, for 900 s per arm. Nominal and slow arms alternated, on the same image.

A slow or fast arm wrote the MDC pad register by hand after boot and set it back after the arm. A nominal arm changed nothing.

| Arms | MDC pad | Wrong reads | Per million |
|---|---|---|---|
| Nominal, three | 0x00010000 | 485 in 540000 | 898 |
| Slow, three | 0x00090000 | 0 in 540000 | 0 |
| Fast, one (another image, own baseline 1028) | 0x00110000 | 257 in 180000 | 1428 |

At nominal drive, the wrong reads were of three kinds:

- one bit late: the PHY one MDC edge ahead;
- 0xffff: the frame not taken;
- another register's value: mostly BMSR one bit late, read for PHYIDR2. Registers 1 and 3 are one address bit apart.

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

#### The reading

The MDC net has no termination. It runs through two SoC balls, the header and the cap.

A fast edge can ring back through the PHY's input threshold. The PHY then counts a second rising edge, and every later bit of the frame moves by one.

One extra edge explains all three kinds. In the data phase it gives a late bit. In the address phase it gives another register. Elsewhere it breaks the frame.

A slower edge rings less. Fast drive rings more, which fits its higher count.

No scope trace shows the ring-back. The reading fits every count, but a probe on MDC at the PHY would prove it.

Whether an extra edge caused the PHY that stopped answering is not known. The reset in [a PHY that stops answering](#a-phy-that-stops-answering) stays.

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

A wedge can be made without a PHY register write: hold MDC low at the SoC pad for 10 s, with the port up.

- Read the MDC pad register (MDIO0_MDC, `0x000f4160`) and keep its value.
- Set the restore first, so that every exit of the shell writes it back: `trap 'devmem 0x000f4160 32 <kept>' EXIT INT TERM`.
- Write `0x00000007`: GPIO mode, pull-down on, receiver off. MDC stays low, so the PHY sees no edge and every read returns 0xffff.
- After 10 s, write the kept value back.

With the INT pin armed and the link up, hold MDC 16 s instead. A poll then reads the PHY only every 10 s.

The hold must also cover the two silent polls a second apart before the reset. A 10 s hold can end before the first silent poll, and no reset follows.

Expect `Link is Down` at the first silent poll, the reset line logged at the third, and the link back a few seconds after MDC returns.

The PHY was reset while MDC was held, so it is set up at the first poll it answers.

A held MDC makes no edge: no frame, and so no write, can reach the PHY.

This test shows the reset path and the set-up on the board. It does not show that a pulse ends a wedge inside the PHY: only a real wedge can.

Result on the board: not run yet.

`validation/pb2-tsn/test-dp83867-mdio-check.py` covers the model cases. Its set-up is a stub: it shows when the set-up runs and what it reads back, not what it writes.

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

### A forced link

Before ethcap patch 0058, the pin was used only with autonegotiation on. A forced speed and duplex, set with `ethtool`, was read in full every second.

With 0058 a forced link uses the pin too. Polls are skipped, and the mode check runs, as with autonegotiation.

The check holds for a forced mode: PHYSTS's mode is resolved at once. Its bit 11 is 1 when autonegotiation has completed or is disabled (datasheet table 8-16).

0056's second PHYSTS read acts with autonegotiation on only. A forced link up between a poll's PHYSTS and BMCR reads is still given to the MAC at 10 half.

With the pin, the mode check at the next poll, 250 ms later, takes that link down. The poll a second later brings it up at the PHY's mode.

Without the pin the MAC keeps 10 half until the link changes. The host model shows both cases (M41).

A diagnostic read of ISR (register 0x13), with `milan-phyreg` for one, takes the PHY's events.

The next safety poll, up to 10 s later, finds only what they left: a link still down, or back at another mode.

A loss the pin missed is found by the next safety poll if the link is still down, or came back at another speed or duplex.

A drop over by then, at the same mode, is not reported, as without the pin (0049).

### What it changes

From the host model (`validation/pb2-tsn/test-dp83867-mdio-check.py`), not measured on the board:

| | Without the pin | With the pin |
|---|---|---|
| MDIO reads in an idle hour | 14400 | 1800 |
| A link loss reported after | up to 1 s, plus 0050's 250 ms wait | up to 250 ms, plus the wait; up to 1 s after 8 full polls running (Faults) |
| A loss the pin did not signal, reported after | up to 1 s, plus the wait | up to 10.25 s, plus the wait |
| A link back reported after | up to 1 s | up to 1 s |
| A PHY that stops answering, the link up, found after | 1 s | up to 10.25 s (the safety poll) |

The pin column holds with autonegotiation on, and off since ethcap patch 0058. The pin not armed is polled as without the pin.

With a forced mode, 0050's wait does not apply: a loss is reported within 250 ms.

The board's figures are in [Results on the board](#results-on-the-board).

With the link up and nothing changed, a safety poll makes 5 reads: ISR, PHYSTS, BMCR, BMSR and PHYIDR2.

A poll that keeps the link up makes 9 reads at most: one more PHYSTS read for the mode check, and 0048 to 0050's second reads.

The kernel's timer rounds the 250 ms up: about 256 ms at 1000 Hz. A real hour then has about 14062 polls, 13711 of them skipped and 351 safety polls.

Fewer reads mean fewer chances of a bad read. The link policy's other checks, 0048 to 0053, still run at each poll that reads the PHY.

The MDIO check (0052) runs at each poll that reads the PHY. On an idle link that is about 360 polls an hour, not 3600.

So `mdio_check_*` counters rise about ten times slower for the same bus. Compare them against `mdio_check_reads`, or boot with `dp83867.int_poll=0` for an MDIO soak.

### Faults

There is no fault state: the pin stays armed until the next `config_init`, and each fault only changes what the next poll does.

- 8 full polls running, 2 s, with the line asserted at each: stuck low, an ISR that cannot be read, or a partner flapping faster than the poll.
- Or 8 full polls running with the line released, none confirming the link: a PHYSTS never resolved, or a counter of 0048 to 0052 moving at each poll.
- Then polls are a second apart until one is skipped, and `int_full_runs` counts the run once.
- A safety poll finds a link change the pin missed: counted in `int_missed_changes`, nothing else.

When the arm test fails, the driver writes MICR 0 and CFG3 0x0280 (`INT_OE` set, `FORCE_INTERRUPT` clear) and reads each back, 3 tries:

- Both read back: the pin is a masked, released output. `int_poll_state` 2, a warning.
- One or both did not: `int_poll_state` 3, an error naming them. The pin may be an input, held asserted, or unmasked.
- Either way, every poll is full and a second apart, as without the pin, until the next `config_init`.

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

With 0 at boot the GPIO is not taken, so a later 1 changes nothing until the next boot.

With the pin in use, the driver holds the line. `gpioget` can no longer read E19; `gpioinfo` shows it in use.

### Reading the counters

`ethtool --phy-statistics eth0` shows the pin's counters after the others. Reading them reads no PHY register.

| Counter | Counts | On an idle link |
|---|---|---|
| `int_poll_state` | 0: no pin, or `int_poll` 0 at boot; 1: the pin armed; 2: not armed, the pin masked and released (a failed arm, or `int_poll` 0); 3: not armed, the pin's state not known (Faults). 2 and 3: the PHY polled every second | 1 |
| `int_polls_skipped` | polls that read nothing over MDIO | about 13711 an hour |
| `int_polls_event` | full polls the pin asked for | still |
| `int_polls_safety` | full polls with the pin released, the next full poll due | about 351 an hour |
| `int_polls_unconfirmed` | full polls with the link up before and after that did not confirm it | still |
| `int_missed_changes` | safety polls that changed the link | still |
| `int_full_runs` | runs of 8 full polls at 250 ms | still |
| `int_arm_failures` | arm tests that failed | still |
| `int_isr_invalid` | ISR values read with a reserved bit set | still |
| `int_mode_mismatch` | links taken down because PHYSTS showed another mode twice | still |
| `int_link_down_flagged` | losses reported at a poll the pin asked for | still |
| `int_link_down_unflagged` | losses reported at a safety poll: the pin did not signal them | still |

Missed changes that repeat, or runs of full polls, point at the pin's wiring, the pull-up or the PHY's set-up, not at the Ethernet link.

A safety poll that changes the link counts as missed whatever the cause:

- another reader of ISR;
- 0048's own change on a misread BMCR;
- a change at the poll after one that did not confirm the link, a safety poll too: a loss 0049 or 0050 held up at an event poll.

### Testing it on the bench

`sh validation/pb2-tsn/bench-intpoll-sample.sh eth0 60` records the MDIO reads and the counters once a minute, on an idle link.

It stops with an error, exit 1, if a read fails: the run counts only if it exits 0.

`bench-intpoll-summary.py` reads that file. It rejects a record that is not a whole 60-minute run:

- fewer than 61 samples, or less than 60 minutes;
- a gap over 90 s, a missing column, or a counter going back.

The kernel's fixed-link bus (`fixed-0`) has no real PHY and is never read: its column is printed, not checked.

It fails on:

- `int_poll_state` other than 1 in a sample;
- a counter that stays still on an idle link and rose: the MDIO faults, 0048 to 0050's counters, and seven of the pin's (`int_polls_event`, `int_polls_unconfirmed`, `int_missed_changes`, `int_full_runs`, `int_arm_failures`, `int_isr_invalid`, `int_mode_mismatch`);
- more than 1900 MDIO reads an hour, or fewer than 5 for each safety poll;
- fewer than 13500 or more than 14500 polls an hour, or fewer than 95 % of them skipped;
- fewer than 300 or more than 400 safety polls an hour.

`--baseline` reads an image without the pin. It checks the MDIO fault counters and that the bus counts, and prints the rates as recorded, not as a pass.

Link drops and stream gaps are not in that record: they need the board's log and the stream checks.

### Results on the board

Measured on 2026-12-23 on a PocketBeagle 2 with the Ethernet Cap rev B, linked at 1000 Mb/s full duplex to another PocketBeagle 2.

The 4.1.0 image with the pin was compared with 4.0.4 final, without it.

One hour each, both records whole, the link up throughout. The two hours did not carry the same traffic:

- During the 4.0.4 hour, the board received a stream from the partner, about 8000 frames a second.
- The stream stopped with the reboot into 4.1.0, so the hour with the pin was idle.

| Per hour | Without the pin (with the stream) | With the pin (idle) |
|---|---|---|
| MDIO reads | 14065 | 1757 |
| Polls: skipped, safety | | 13712, 351 |
| Summary | recorded | PASS |

The reads fall to an eighth, as the host model expects.

The received stream should not change the read count. This is from the drivers, not measured:

- In both images the polls come from a timer, and each makes a fixed set of reads while the link stays up.
- Received frames are looked at only after a reading of the link down (0050).
- No such reading came in either hour: `link_down_debounced` and `link_down_vetoed_rx` stayed 0.

Seven link losses each: the partner's port set down for 10 s, then up. Both boards' link events were stamped on one host clock.

- A loss is timed from the partner's own link-down line to this board's.
- A return is timed from the partner's port-up line to this board's link-up line.
- A return includes the autonegotiation: 2.7 to 2.9 s pass before the partner itself has the link.

| | Without the pin | With the pin |
|---|---|---|
| Loss reported, mean (min to max) | 1.756 s (1.351 to 2.288) | 1.380 s (1.085 to 1.464) |
| Link back, mean (max) | 6.119 s (6.511) | 6.046 s (6.556) |

With the pin, over the 7 losses:

- `int_polls_event` rose by 7: each loss was read through the pin.
- `int_missed_changes`, `int_polls_unconfirmed` and `int_full_runs` stayed 0: no safety poll found a loss, and no run of full polls started.

The test compares the two columns:

- **Losses:** with the pin they are reported at least 0.3 s sooner on average. Measured: 0.376 s.
- **Returns:** with the pin they come within the largest without it plus 0.1 s. Both are met.

Why the difference is about 0.375 s:

- Without the pin, a loss waits for the next poll: up to 1 s, 0.5 s on average.
- With the pin, it waits for the next 250 ms tick: 0.125 s on average.
- The spread of the times shrinks the same way.

No loss is reported in under a second, with or without the pin. The records do not split that time. The likely parts, the same in both columns:

- the partner's PHY keeping the link up for a while after its port is set down;
- this PHY declaring a 1000BASE-T link lost only once the partner's signal has stayed away;
- 0050's 250 ms wait before a reading of the link down is used.

The pin removes only the poll's share.

Cable pulls are not in these figures: they need a person at the bench.

### 0050's wait with the pin

0050's 250 ms wait stays with the pin. It adds 250 ms to each real loss, and the loss test above passed with it.

The pin says that an enabled event has latched. It does not say that this poll's BMSR read is right, and the wait guards that read.

Skipping the wait on ISR's link bit would trust one more MDIO read. During the 7 losses above, 3 ISR reads were invalid.

`int_link_down_flagged` and `int_link_down_unflagged` count the losses by the poll that found them, for the next bench (ethcap patch 0057).

Two counters moved during the losses.

`int_isr_invalid` rose by 3 over the 7 losses with the pin. It stayed still in the idle hour.

- It counts the full polls whose ISR read has bit 7 or 9 set, both reserved bits. A misread of 0xffff counts too.
- A poll with such a value cannot confirm the link.
- All three came at polls that changed the link, or with the link down: `int_polls_unconfirmed` stayed 0. So they changed nothing.
- Whether these were reads that went wrong while the link changed, or values the PHY really gave, is not known.
- On an idle link the counter must stay still, and the summary checks that.

`mdio_read_ns_max` rose during the losses: about 8.6 ms without the pin and about 8.8 ms with it. On the idle link it was about 2.6 ms at most.

- It is the time of the longest single PHYIDR2 check read (0052).
- No `mdio_check_*` fault rose: the values read were right. A long read was slow, not wrong.
- It happened in both runs, so it does not come from the pin.
- Its cause is not known.
- The bus is driven by software, so a read's time includes any wait in the middle of it, for the bus lock or of the reading thread.
