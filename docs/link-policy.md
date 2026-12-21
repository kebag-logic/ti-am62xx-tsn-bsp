# Ethernet link policy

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

The DP83867 has no interrupt on either board, so the kernel polls it once a second.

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

It also needs PHYSTS to show the speed and duplex the MAC has. A link back at a new speed or duplex goes down, then up at the next poll.

In every other case the first value is used, and the link goes down at this poll, as before.

### Why at once, and not at the next poll

BMSR's link bit latches low until read (IEEE 802.3 22.2.4.2.13). The first read clears the latch; the second shows the link as it is now.

- A real loss reads down twice and goes down at the same poll. Waiting for the next poll would delay every real loss by one second.
- A 1000BASE-T link that fails stays down for `break_link_timer`, 1.2 to 1.5 s (802.3 clause 28), before it can come back.
- A real loss is therefore still down some 34 µs later, when the second read runs at the default MDIO timing.
- The extra read happens only on a link-down reading. A clean poll still makes its three reads.
- Nothing is kept from one poll to the next.

### What it does not hide, and what it cannot catch

- A cable pull goes down at the first poll after it, and comes back at the poll after the cable is back.
- A new speed or duplex is never hidden.
- Two bad BMSR reads in a row still drop the link for one poll.
- A real drop that is over by the poll, at the same speed and duplex, is not reported. Its frames are lost either way; the counter and log record it.
- After a second BMCR read (0048), BMSR is not read again: the first read has taken the latch.

### Reading the counter

`ethtool --phy-statistics eth0` shows `link_down_debounced`: the BMSR readings not used. It reads no PHY register.

Each second read is logged, rate limited, with both BMSR values: `link kept up`, or `link down` with the reason.

A rising `link_down_debounced` with PHYSTS up and no receive errors points at BMSR reads on the MDIO bus, not at the Ethernet link.

`validation/pb2-tsn/test-dp83867-mdio-check.py` runs the driver against a model of the PHY. It checks a single bad reading, a real loss, a short drop, a speed change and a cable pull.
