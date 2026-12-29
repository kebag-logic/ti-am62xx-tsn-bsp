# Bosphorus: USB audio to Milan AVB

**Level: Entry**

Bosphorus makes a small board a USB audio interface for your PC that plays and records on a Milan AVB network. One USB cable carries 32 channels each way.

```mermaid
flowchart LR
    PC[PC: audio app and controller] <-->|one USB data cable| B[Bosphorus bridge]
    B <-->|Ethernet| N[Milan network]
    N <--> P[Other Milan devices and speakers]
```

The same cable gives the PC a network link for the controller program. Two boards run this software: the PocketBeagle 2 with Ethernet Cap (PB2) and the SK-AM62B-P1 (SK).

New words are explained in the [glossary](docs/glossary.md).

## Start here

| I want to | Go to |
|---|---|
| Set up a board for the first time and hear sound | [Start here](docs/start-here.md) |
| Update a board that already runs Bosphorus | [Update safely](docs/build/safe-update.md) |
| Fix a problem or report one | [Help](docs/entry/help.md) |
| Change one setting | [Medium guides](docs/README.md#medium-change-one-setting) |
| Build or modify the software | [Developer guides](docs/README.md#developer-modify-and-rebuild) |

Download images and update files from the [Releases page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases). The [documentation index](docs/README.md) lists every guide by reading level.

## Source

[VERSION](VERSION) names this checkout's version. [CHANGELOG](CHANGELOG.md) records the changes. Run `make help` at the repository root to list the build targets.

The [MYIR MYD-AM62x](docs/boards/myir-am62x.md) has its own TDM8 build. Its port to the shared image is pending.

## Development

AI tools were used to help review and improve this project.
Architecture decisions, verification and testing are done by the maintainers.

## License

See [NOTICE](NOTICE) for copyright and attribution. The [Apache License 2.0](LICENSE) applies unless a file's own `SPDX-License-Identifier` specifies other terms.

| Files | License |
|---|---|
| build and helper scripts already carrying an `MIT` header (`build-*.sh`, `res/uboot/*.sh`, `res/tdm8*/apply-*.sh`, `tdm8-uac2.sh`, `S05growrootfs`, ...) | MIT, as they were published before this repository had a license |
| device trees (`res/tdm8-pb2/*.dts`, `res/tdm8-sk/*.dts`) | `GPL-2.0-only OR MIT`, the kernel's device-tree convention |
| Linux kernel code: `res/tdm8/kl-tdm8-dummy.c`, `res/tdm8/patches/*.patch` | GPL-2.0-only |

Third-party material in this repository is **not** covered by the Apache
license and keeps its own terms:

* `res/ethernetgadget.pdf` ;  *USB Ethernet Gadget: A Beginner's Guide*,
  copyright 2021-2024 its author, CC BY-NC-SA 4.0
* `res/bootprocess.png`, `sram_layout_R5.png` ;  screenshots of the U-Boot K3
  and TI Processor SDK documentation, copyright their owners
* `res/k3-am625x-myd-6254.dts` ;  decompiled from MYIR's MYD-YM62X vendor
  device tree
* `host/telemetry/launcher/vendor/golang.org/x/crypto/` ;  Go's x/crypto
  bcrypt and blowfish packages, copyright The Go Authors, BSD-3-Clause
  (`LICENSE`), with Google's patent grant (`PATENTS`)

The `linux` submodule, and the U-Boot, TF-A, OP-TEE, TI firmware and Buildroot trees that `fetch.sh` clones, keep their own licenses.

So does everything a release image is built from; each release's notes list those sources.
