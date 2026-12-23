# Developer guide

**Level: Developer**

[Build and deploy one piece](build-one-piece.md) or [simulate audio on a host](simulation.md).

| Page | Read it to |
|---|---|
| [Debug audio](audio-debug.md) | trace a sample from the host to a stream and back |
| [The DIAG switch](diag-switch.md) | turn qualification diagnostics on and off safely |
| [Developer kernel](trace-kernel.md) | build a kernel with tracers, perf and a panic log, never a release |
| [Tools and logs](tools.md) | read every trace, status block and log in the image |
| [Classic issues](classic-issues.md) | reproduce link flaps, grandmaster changes, rapid reopens |
| [Offline tests](offline-tests.md) | run the host suites and add a regression test |
| [Continuous integration](ci.md) | run the mandatory signed local CI, see what runs on each pull request, and keep private words out of it |
| [Rebuilding a release](../build/reproducible-build.md) | trace a board's files back to the tagged commit |
| [Image proofs](image-proofs.md) | prove a build change leaves the image's bytes as they were |
| [Shared host tools](shared-tools.md) | run the version, release, receipt, document, hash and privacy tools on another checkout |
| [The common trees](../../common/README.md) | change the Buildroot logic every BSP shares |

Design and history:

| Page | Read it to |
|---|---|
| [Traffic priority](../traffic-priority.md) | see why each arbitration point is strict |
| [Ethernet link policy](../link-policy.md) | see why the bridge uses no PAUSE frames and no EEE |
| [USB control bridge](../control-relay.md) | trace AVDECC control between the USB host and Ethernet |
| [Documentation checks](../testing/documentation.md) | run the link, style and placeholder checks on your doc change |

Each fixed defect has a page under [findings](../findings/README.md).

## References

| Source |
|---|
| [Runtime diagnostics](../runtime-diagnostics.md) |
| [USB discontinuity diagnostics](../media-diagnostics.md) |
| [Integrator guide](../integrator/README.md) |
| [Live numbers](../manager/live-numbers.md) |
| [milan-linux README](../../milan-linux/README.md) |
| [Validation kit README](../../validation/pb2-tsn/README.md) |
