# Integrator guide

**Level: Developer**

Build, configure, verify and port the USB-to-Milan bridge image.

Start with the product page, then your task.

| Page | Read it to |
|---|---|
| [How it works](product.md) | learn what the board does and what runs on it |
| [Image build](image-build.md) | build, pin, sign and version an image; the factory card and root login |
| [Rebuilding a release](../build/reproducible-build.md) | rebuild a release from its tag and prove the bytes match |
| [Invariants](invariants.md) | find the file that enforces each owner rule |
| [Porting to SK-AM62B-P1](porting-sk-am62b.md) | understand the port to TI's starter kit |
| [Bring-up checklist](bring-up-sk-am62b.md) | verify every rule on the new board |
| [USB network on Windows: RNDIS](usb-rndis.md) | select RNDIS for a Windows host without NCM, and check it by hand |
| [Media mode: loops or threads](media-mode.md) | see which mode the streams run in, why, and how to get the loops back |
| [A direct link without SRP](direct-link.md) | connect a peer without SRP, and know when an input must be bound again |

By task:

| Task | Pages |
|---|---|
| Flash and provision a board | [Start here](../start-here.md), [Flash the card](../FLASH.md), [First boot](../entry/first-boot.md), [Owner provisioning](../owner-provisioning.md), [USB audio names](../usb-names.md), [The AVB stream-port loopback](../avb-loopback.md) |
| Build a release image | `make help` lists one target per build step; [Rebuilding a release from its tag](../build/reproducible-build.md) runs them in order; [Building in a container](../build/container.md) runs them with pinned host tools and writes a receipt |
| Set up the build host | [Build container](../build/container.md), [Configuration map](../build/config-map.md) |
| Build the loaders | [Loader sources](../build/uboot.md), [Silicon variants](../boards/silicon.md), [Boot flow](../build/boot-flow.md) |
| Build the kernel and root | [Build your own card](../developer/build-image.md), [Buildroot external tree](../build/buildroot.md) |
| Update and recover | [Update safely](../build/safe-update.md), [Recover](../entry/recover.md) |
| Audio per board | [PocketBeagle 2](../audio/tdm8-pb2.md), [SK-AM62B-P1](../audio/tdm8-sk-am62b.md), [MYIR](../audio/tdm8-uac2.md), [MYIR hardware facts](../boards/myir-am62x.md) |
| Network | [Ethernet Cap](../network/pb2-ethcap.md), [Two PHYs, one image](../network/two-phys.md), [Traffic priority](../traffic-priority.md), [Link policy](../link-policy.md) |
| Publish a release | [Versioning](../versioning.md), [Release notes template](../release-notes-template.md) |

Other guides:

| Guide | For |
|---|---|
| [Live numbers](../manager/live-numbers.md) | reading the board's health numbers |
| [Developer guide](../developer/README.md) | tracing, diagnostics and offline tests |
| [Findings](../findings/README.md) | defects found and fixed, with timing diagrams |
| [Related project](../related-projects.md) | how this BSP uses the milan-fpga project |

## References

| Source |
|---|
| [Documentation index](../README.md) |
| [Buildroot external tree](../build/buildroot.md) |
| [Versioning](../versioning.md) |
