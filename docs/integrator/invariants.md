# Invariants and where they are enforced

**Level: Developer**

Each rule below holds in every release image.

The table names the enforcing file and the check.

![Strict transmit order, class A first](../diagrams/traffic-priority.svg)

*Figure 1. The transmit order on eth0, highest first.*

## The rules

| Rule | Enforced by | Checked by |
|---|---|---|
| Strict order: class A, gPTP, MRP, ATDECC and MAAP, best effort | [`avb-shaper.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-shaper.sh#L78) queue layout, [`avb-prio.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-prio.sh) classifiers, [`ti,tx-dma-strict-priority`](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts#L249) with ethcap patches `0024` to `0034` | [`check-prio.sh`](../../validation/pb2-tsn/check-prio.sh), [Traffic priority](../traffic-priority.md) |
| CBS on class A only | [`AVB_SHAPER=cbs`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L40), [`AVB_CLASS_B_MBIT=0`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L60), [CBS offload patch](../../res/tdm8-pb2/ethcap-patches/0011-am65-cpsw-cbs-offload.patch) | [`avb-shaper.sh verify`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-shaper.sh#L565), [`check-shaper.sh`](../../validation/pb2-tsn/check-shaper.sh) |
| PAUSE and EEE off | [`eee-broken-*`](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts#L312) in the device tree, [`avb-link.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-link.sh), [`avb-pause`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/network/if-pre-up.d/avb-pause) | [`check-ethcap-dtb.sh`](../../res/tdm8-pb2/check-ethcap-dtb.sh), `avb-link.sh check`, [Link policy](../link-policy.md) |
| USB entity visible without an Ethernet link | [`usb_control.c`](../../milan-linux/src/usb_control.c) gives the entity a usb0 socket | [USB entity visibility](../usb-entity-visibility.md) tests |
| usb0 at most 50 Mbit/s each way | [NCM patch `0004`](../../res/tdm8-pb2/ncm-patches/0004-usb-gadget-ncm-pace-bulk-requests.patch) caps `bulk_mbps` at 50, [`0005`](../../res/tdm8-pb2/ncm-patches/0005-usb-gadget-f_rndis-pace-bulk-requests.patch) for RNDIS; [`TDM8_NCM_BULK_MBPS=50`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env#L17) | read back by [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh#L586) |
| Entity visible in under 20 s | early start by [`S07avb-early`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S07avb-early); ADP at link-up after the 0 to 4 s LINK_UP draw, then every 5 to 9 s (Milan v1.2 5.6.3.5.3, Table 5.50); at a start with the link up, a service restart too, after the 0 to 2 s startup draw (5.6.3.5.2) | measured, see the [release page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases/latest); the ADP timing by `make -C milan-linux check-adp-link-return` |
| Diagnostics off by default | [`avb-diag`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-diag): a missing file means off | [Runtime diagnostics](../runtime-diagnostics.md) |

The 20 s rule is measured, not gated. Each release page gives its own measurement, for its build; a figure from one build says nothing about another.

## Admission: the gate behind the rules

The kernel holds the port closed after every open.

`S95avb` opens it only after the checks pass.

| Step | Script action | Source |
|---|---|---|
| Match the Ethernet PHY with the device tree | `avb-phy.sh check` ([the Ethernet PHY at boot](../network/phy-at-boot.md)) | [`admit_port`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L174) |
| Place NAPI threads on their CPUs | `avb-irq.sh napi` | [`admit_port`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L174) |
| Verify queues, shaper and PHY policy | `avb-shaper.sh verify`, `avb-link.sh check` | [`check_port`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L126) |
| PHY not attached yet | `avb-link.sh check` returns `PENDING`: the port is admitted, and a verifier checks the PHY policy once it attaches | [`verify_later`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L136) |
| Arm the port for this open | `avb-shaper.sh admit <open id>` | [`admit_port`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L174) |
| On failure | the port goes down | [`port_failed`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L104) |

```mermaid
flowchart LR
    Open[New open of the port] --> Place[Place NAPI threads]
    Place --> Check{Queue, shaper and PHY checks}
    Check -->|fail| Down[Port down]
    Check -->|pass| Admit[Admit this open]
    Check -->|PHY not attached yet| Later[Admit, verify the PHY later]
    Later -->|violation| Down
```

*Admission at each open of the port.*

A refused admission never leaves the port open. `PENDING` is not a failed check: a later violation found by the verifier takes the port down too.

## CPU plan

| CPU | Work | Source |
|---|---|---|
| 0 | housekeeping, `flexptpd`, `milan-ctrld`, every NAPI thread, interrupts, usb0 receive | [CPU placement comment](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L176) |
| 1 | playout to the gadget, USB capture, USB controller interrupt, `u_ether/1` queueing usb0's bulk requests | [`AVB_PLAYOUT_CPU=1`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L186), [`TDM8_NCM_SUBMIT_CPU=1`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env#L26) |
| 2 | listener loop, with the CRF input | [`AVB_RX_CPU=2`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L186) |
| 3 | talker loop, with the CRF output | [`AVB_RT_CPU=3`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L185) |

```mermaid
flowchart LR
    SoC[AM62x, four A53 cores] --> C0[CPU 0: control, clock, NAPI, interrupts, usb0 receive; waits when idle]
    SoC --> C1[CPU 1: playout, USB capture, USB interrupt, usb0's submit thread; polls]
    SoC --> C2[CPU 2: listener loop; polls]
    SoC --> C3[CPU 3: talker loop; polls]
```

*Which CPU runs what, with the loops on, the default.*

If a loop's start-up check fails, `milan-mediad` runs with threads instead, on the same CPUs ([Media mode](media-mode.md)).

The kernel command line isolates CPUs 1 to 3. They poll while they are idle; CPU 0 waits in WFI ([the two loops](../traffic-priority.md#the-two-loops)).

See [`PB2_ETHCAP_APPEND`](../../build-tdm8-uac2-pb2.sh#L144).

## Out of memory

When the whole board runs out of memory, the kernel ends the process with the most memory, corrected by its `oom_score_adj`.

| Process | Score | Set by |
|---|---|---|
| the telemetry exporter, normally among the first to go | 1000 | [`telemetry-supervise`](../../milan-linux/telemetry/init/telemetry-supervise) |
| `avb-tm-save`, which saves a [file at a fault](../../milan-linux/telemetry/README.md#a-file-at-a-fault) | 1000 | [itself](../../milan-linux/src/avb_tm_save.c) |
| logins, bulk work, the other services | 0 | nobody |
| `milan-mediad`, `milan-ctrld`, spared | -1000 | [`milan-bridge.sh`](../../milan-linux/scripts/milan-bridge.sh) |
| `flexptpd`, spared | -1000 | [`avb-gptp.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-gptp.sh) |
| `udevd`, and `sshd` that waits for logins, spared | -1000 | themselves |

The start scripts ask for the score at every start. If the kernel refuses it, they warn and start the daemon without it.

A script that a daemon runs sets its own score back to 0.

If a spared daemon itself takes all the memory, the kernel ends everything else first, logins and the watchdog's feeder too.

With nothing left to end it panics, and the board restarts. The log in `/var/log` is then lost.

## Impact of a change

**What can break.** A rule broken in a script or patch: a port that is refused at every open, or one admitted without its checks.

A changed CPU or priority can starve the playout: [Traffic priority](../traffic-priority.md) records gaps of about 100 ms of silence from one such change.

**What to retest.** On the host, `sh validation/pb2-tsn/selftest.sh --skip-v13` covers admission, the shaper, the link check and IRQ placement ([Offline tests](../developer/offline-tests.md)).

On a board, `/etc/init.d/S95avb status` shows each part. Then [First sound](../entry/first-sound.md), and a cable pull and reconnect: the port must be admitted again.

**How to undo.** Revert the change and rebuild. A CPU setting in `local.env` is undone with `env_undo` and a reboot ([Settings files](../medium/settings.md)).

## References

| Source |
|---|
| [Traffic priority](../traffic-priority.md) |
| [Link policy](../link-policy.md) |
| [USB control bridge](../control-relay.md) |
| [USB entity visibility](../usb-entity-visibility.md) |
| [Runtime diagnostics](../runtime-diagnostics.md) |
| IEEE 802.1Q-2018 8.6.8.2: CBS, cited in [patch `0011`](../../res/tdm8-pb2/ethcap-patches/0011-am65-cpsw-cbs-offload.patch) |
| IEEE 802.1Q-2018 34.3, Milan v1.2 4.3.3.2: cited in [`avb-shaper.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-shaper.sh#L19) |
| [Latest release page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases/latest), known issues |
