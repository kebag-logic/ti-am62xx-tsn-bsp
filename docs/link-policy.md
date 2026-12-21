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

## Link drops on a polled PHY

The DP83867 has no interrupt on either board, so the kernel polls it once a second. On the AM62x the kernel drives the MDIO bus itself, bit by bit, and a read the PHY does not answer returns `0xffff`.

The kernel's generic code takes such a BMCR read for an autonegotiation restart, and so for a link going down. One bad read took the port down until the next poll: every stream stopped for a second and started again, and the controller counted a `LINK_DOWN`.

The DP83867 driver now reports a link that was up as down only when a second read, made at once, agrees (ethcap patch 0048).

- A real loss is still reported at the same poll: after a failure, autonegotiation keeps the link down for `break_link_timer`, at least 1.2 s (IEEE 802.3 clause 28), so the second read sees it down too.
- A drop that the second read does not confirm keeps the link up. It is counted in `ethtool --phy-statistics eth0` (`link_down_unconfirmed`), which reads no PHY register, and logged as `a link drop read once was not read again`.
- A count that keeps rising points at the MDIO wiring (MDC/MDIO on the cap's header pins), not at the Ethernet link.
