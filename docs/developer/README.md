# Developer guide

**Level: Developer**

These pages change the software itself: a script, a daemon, the kernel or the whole image.

Each one says how its part works, how to change it, and what a change can break.

Read [Change one setting](../medium/README.md) first if a setting would do: it needs no build.

```mermaid
flowchart LR
    Host[Prepare a build host] --> Sim[Simulate on the PC]
    Sim --> Piece[Build and deploy one piece]
    Piece --> Image[Build your own card]
    Image --> Tests[Offline tests and CI]
    Tests --> Refs[Component references]
```

*The route. Most changes stop at one piece; a lasting one needs a card.*

## Modify and rebuild

| Order | Page | You end with |
|---|---|---|
| 1 | [Prepare a build host](host.md) | a checkout, the sibling folders and a checked host |
| 2 | [Run the bridge without a board](simulation.md) | a passing loop on the PC |
| 3 | [Build and deploy one piece](build-one-piece.md) | one changed script or program on a running board, undone by a reboot |
| 4 | [Try a kernel or device tree](deploy-kernel.md) | a kernel on the spare slot, and the way back |
| 5 | [Build your own card](build-image.md) | a bench card, signed with your own pair |
| 6 | [Offline tests](offline-tests.md) | the suites of your change passing |
| 7 | [Continuous integration](ci.md) | the checks a pull request must pass |

The local CI also boots the release card under QEMU: the [QEMU smoke test](qemu-smoke.md).

The build itself: [the container](../build/container.md), [configuration map](../build/config-map.md), [Buildroot](../build/buildroot.md), [boot flow](../build/boot-flow.md) and [U-Boot](../build/uboot.md).

For release work only: [Rebuilding a release](../build/reproducible-build.md), [Versioning](../versioning.md) and the [release notes template](../release-notes-template.md).

## Component references

Open these when you change that part.

| Page | Part |
|---|---|
| [Media path](media.md) | talker, listener, maps, the clock reference stream and the USB timing |
| [Playout horizons](playout-horizons.md) | which frames an input may still write into the playout ring |
| [Control path](control.md) | discovery, the entity model, connections and reservations |
| [Saved state](state.md) | the controller journal on `/data` and how it is written |
| [Media tests](../testing/media.md) | which host test covers which part of the daemons |
| [Admission and CPU layout](../integrator/invariants.md) | when the stack may start, and which CPU runs what |
| [Traffic priority](../traffic-priority.md) | the order of traffic at every queue |
| [Packet filters](../traffic-priority.md#reading-and-debugging-the-filters) | where each BPF filter comes from, and how to read it |
| [Ethernet link policy](../link-policy.md) | why the link is kept or dropped, without PAUSE frames or EEE |
| [PHY measurements](phy-measurements.md) | the register readings, link timings and bench procedures behind the link policy |
| [USB control bridge](../control-relay.md) | control traffic between the USB host and Ethernet |
| [Local entity on USB](../usb-entity-visibility.md) | why the entity stays visible over USB |
| [SK porting](../integrator/porting-sk-am62b.md) and [SK bring-up](../integrator/bring-up-sk-am62b.md) | what differs on the SK, and its checks |
| [RNDIS qualification](usb-rndis-qualification.md) | the Windows USB network test campaign |

## Inspect and debug

| Page | Read it to |
|---|---|
| [Debug audio](audio-debug.md) | trace a sample from the host to a stream and back |
| [Tools and logs](tools.md) | read every trace, status block and log in the image |
| [USB discontinuity diagnostics](../media-diagnostics.md) | find a missed USB request |
| [Developer kernel](trace-kernel.md) | build a kernel with tracers, perf and a panic log, never a release |
| [Classic issues](classic-issues.md) | reproduce link flaps, grandmaster changes and rapid reopens, on a bench |
| [Findings](../findings/README.md) | past failures, each with its cause and test |
| [Documentation checks](../testing/documentation.md) | run the link, style and placeholder checks |

Ethernet PHYs: [two PHYs, one image](../network/two-phys.md), [at boot](../network/phy-at-boot.md) and [the PHY ID check](../network/phy-id-check.md).

Boards and wiring: [PB2 Ethernet Cap](../network/pb2-ethcap.md), [silicon variants](../boards/silicon.md), [MYIR](../boards/myir-am62x.md), and the TDM8 wiring of the [PB2](../audio/tdm8-pb2.md), [SK](../audio/tdm8-sk-am62b.md) and [MYIR](../audio/tdm8-uac2.md).

The daemons' own source guide is the [milan-linux README](../../milan-linux/README.md). The board tests are in the [validation kit](../../validation/pb2-tsn/README.md).
