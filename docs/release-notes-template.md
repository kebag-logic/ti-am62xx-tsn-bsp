# Release notes template

**Level: Developer**

Copy everything below the line into the GitHub release body. Replace each `{{PLACEHOLDER}}`, then delete the guidance comments.

Release title: `PocketBeagle 2 + Ethernet Cap rev B and SK-AM62B-P1 — {{DISPLAY_VERSION}} (Bosphorus bridge)`

Placeholders:

| Placeholder | Value |
|---|---|
| `{{VERSION}}` | The contents of `VERSION`, for example `4.0.0`. File names, tags and links use it |
| `{{DISPLAY_VERSION}}` | The title's name for it: `4.00.00` for 4.0.0 (two-digit MINOR and PATCH), otherwise `{{VERSION}}` |
| `{{PREVIOUS_TAG}}` | The tag this release supersedes, for example `v3.96.42` |
| `{{BCD}}` | The USB device revision, for example `0x4000` ([Versioning](versioning.md#usb-device-revision)) |
| `{{SHA_PAYLOAD}}` | The SHA-256 of the bundle's first N bytes, its signed payload ([Rebuilding a release](build/reproducible-build.md#prove-it-is-the-release)) |
| `{{SHA_ROOTTAR}}` | The SHA-256 of the bundle's `rootfs.tar.gz` |
| `{{IMG_BYTES}}` | The size of the uncompressed image, in bytes |
| `{{IMG_SIZE}}`, `{{XZ_SIZE}}` | Human-readable image sizes, for example `4.1 GB` and `92 MB` |
| `{{KERNEL_RELEASE}}` | `uname -r` on a board running the image |
| `{{BUILDROOT_COMMIT}}` | The Buildroot commit the image was built from |
| `{{BUILD_ID}}` | `python3 tools/version.py build-id` at the tag: the images' `BUILD_ID` and the bundle's version, for example `4.1.0+0123456789ab` |
| `{{SHA_IMG}}`, `{{SHA_XZ}}`, `{{SHA_SK_IMG}}`, `{{SHA_SK_XZ}}`, `{{SHA_RAUCB}}` | The SHA-256 of each file |

Before publishing:

- Run the banned-token check on the finished notes.
- Check every claim against the tagged tree.
- Check that the tag is on the release commit: `git show -s --format=%h v{{VERSION}}` is the SHA in the image's `BUILD_ID`.
- State the board status honestly: a build-host check is not a board boot.

After publishing:

- Move [`tools/qemu-smoke/card.pin`](../tools/qemu-smoke/card.pin) to the published PocketBeagle 2 card, its sha256 and its URL, in a pull request whose signed local run passes ([QEMU smoke test](developer/qemu-smoke.md#how-to-modify-it)).
- Before the next release, it moves once per release candidate.

---

microSD images and an A/B update bundle for the **BeagleBoard.org PocketBeagle 2** (rev A1, AM6254) wearing the **[Kebag-Logic Ethernet Cap rev B](https://github.com/kebag-logic/pocketbeagle2_ethernet_cap)**, and for TI's **SK-AM62B-P1**.

It runs as the **Bosphorus bridge**: USB audio and AVDECC control on one side, a Milan AVB Ethernet network on the other.

Supersedes `{{PREVIOUS_TAG}}`. The changes are listed in [`CHANGELOG.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/CHANGELOG.md).

<!-- Say exactly what was checked, and where. -->
> **Status.** {{WHAT_WAS_CHECKED_AND_WHERE}}. [`docs/entry/first-boot.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/entry/first-boot.md) lists the first-boot checks.

**Build ID:** `{{BUILD_ID}}`. An update checks the bundle against it, and the board shows it after the update.

## What's new in {{VERSION}}

<!-- One bullet per user-visible change. Link the issue or document. -->
* {{CHANGE}}

## Flash

| Board | Card image | Checksum |
|---|---|---|
| PocketBeagle 2 + Ethernet Cap rev B | `sdcard-{{VERSION}}.img.xz` | `sdcard-{{VERSION}}.img.xz.sha256` |
| SK-AM62B-P1 | `sdcard-sk-am62b-p1-{{VERSION}}.img.xz` | `sdcard-sk-am62b-p1-{{VERSION}}.img.xz.sha256` |

Flashing erases the card. It needs a card of **8 GB or more**; the image is {{IMG_SIZE}} uncompressed and {{XZ_SIZE}} as `.xz`.

Follow the guarded steps in [`docs/FLASH.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/FLASH.md), on Linux or Windows. They check the download, the card and every written byte.

## Update an existing board

`bosphorus-{{VERSION}}.raucb` and its `.sha256` file update both boards. The bundle installs into the inactive slot; the previous slot stays as a fallback.

Follow [`docs/build/safe-update.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/build/safe-update.md). It checks the file before installing and reboots only after a successful install.

The new slot starts with password `root` again: run `passwd` after the update.

<!-- Say here whether the entity model changes, and from which versions maps and names carry over. -->

## Boot and log in

| | |
|---|---|
| Serial console | PocketBeagle 2: `main_uart0` on **P1.30** (TX) / **P1.32** (RX). SK-AM62B-P1: `ttyS2` on the micro-USB port J15, the first of its four serial ports. Both 115200 8N1 |
| Ethernet (cap) | `eth0`, **DHCP**. This is the Milan AVB port. |
| USB-C | **CDC-NCM** network `usb0`, with an IPv6 link-local address and **no IPv4 address** by default (AVDECC needs none), plus **UAC2** audio |
| USB device revision | `{{BCD}}` (`lsusb` shows it as `bcdDevice`) |
| Login | `root` / `root`, over the console or ssh. SSH password login is enabled, also with keys installed. A changed password lasts until the next update. |
| Identity | Created on first boot on the persistent partition, and kept across updates |

> ⚠️ The default root password is not secret, and SSH accepts it on `eth0`. Run `passwd` at first login, before the board sits on any network you do not control.

## What's in it

<!-- Keep the bullets that still hold. Update the kernel and package lines. -->
* **Traffic priority:** class A audio and clock reference first, then gPTP, MRP, AVDECC/MAAP, interactive traffic, and bulk traffic. [`docs/traffic-priority.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/traffic-priority.md)
* **Link policy:** PAUSE and EEE are disabled. [`docs/link-policy.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/link-policy.md)
* **USB control bridge:** AVDECC and filtered IPv4, ARP and IPv6 cross the USB network link, at most 1,000 frames/s and 2 Mbit/s each way. [`docs/control-relay.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/control-relay.md)
* **A/B updates with RAUC,** with a generic image. [`docs/build/safe-update.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/build/safe-update.md); per-board settings in [`docs/owner-provisioning.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/owner-provisioning.md)
* Linux `{{KERNEL_RELEASE}}`
* Buildroot rootfs, commit `{{BUILDROOT_COMMIT}}`

## Windows hosts

The USB sound card and network link need no driver installation on **Windows 11**. The controller needs Npcap, which you install. The full guide is in [`docs/windows-hosts.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/windows-hosts.md).

<!-- Update this section only when the USB functions change. -->
| Function | What Windows uses |
|---|---|
| USB network | The in-box **UsbNcm** driver, selected by the device's Microsoft OS descriptor (`WINNCM`) |
| USB audio | The in-box **USB Audio 2.0** driver, through WASAPI |
| AVDECC (Hive, la_avdecc) | Install [Npcap](https://npcap.com), then select **UsbNcm Host Device** |

## Known issues

<!-- Each issue: the symptom, a workaround, and the version planned to fix it. Write "None." if there are none. -->
* **{{SYMPTOM}}.** {{WORKAROUND}}. The fix is planned for **{{FIX_VERSION}}**.

## Misc

<!-- Behaviour that looks like a fault but is not, compatibility notes, the next version. -->
* **Next version:** {{NEXT_VERSION}}. See [`docs/versioning.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/versioning.md).
* {{MISC_NOTE}}

## Sources

Every binary here is built from public sources plus this repository at tag [`v{{VERSION}}`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/tree/v{{VERSION}}).

| Component | Source | Version |
|---|---|---|
| Linux | kernel.org `torvalds/linux` | {{LINUX_VERSION}} + the patches from this repo |
| U-Boot | `openbeagle.org/beagleboard/u-boot`, the PocketBeagle 2 fork | {{UBOOT_COMMIT}} + `res/uboot/*.sh` from this repo |
| TF-A | `ARM-software/arm-trusted-firmware` | {{TFA_COMMIT}} |
| OP-TEE | `OP-TEE/optee_os` | {{OPTEE_COMMIT}} |
| TI firmware | `git.ti.com/processor-firmware/ti-linux-firmware` | {{TIFW_COMMIT}} |
| Buildroot | `gitlab.com/buildroot.org/buildroot` | `{{BUILDROOT_COMMIT}}`, with `br2-external/configs/bb_pocketbeagle2_avb_defconfig` |

Each component keeps its own license: GPL-2.0 for Linux and U-Boot, BSD-3-Clause for TF-A, BSD-2-Clause for OP-TEE, and the TI TSPA for the firmware.

The Buildroot rootfs keeps its per-package licenses. This repository is Apache-2.0 except where a file says otherwise; see its `LICENSE`, `NOTICE` and README.

## Checksums

```
{{SHA_IMG}}  sdcard-{{VERSION}}.img
{{SHA_XZ}}  sdcard-{{VERSION}}.img.xz
{{SHA_SK_IMG}}  sdcard-sk-am62b-p1-{{VERSION}}.img
{{SHA_SK_XZ}}  sdcard-sk-am62b-p1-{{VERSION}}.img.xz
{{SHA_RAUCB}}  bosphorus-{{VERSION}}.raucb
```

## Rebuild it yourself

The files compared for this release rebuild byte for byte from tag `v{{VERSION}}`; list them in the Status line. The bundle's signature differs on every signing, so compare its payload:

```
{{SHA_PAYLOAD}}  bundle payload (bytes before the signature)
{{SHA_ROOTTAR}}  rootfs.tar.gz inside the bundle
```

Recipe and what the tag does not pin: [`docs/build/reproducible-build.md`](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/v{{VERSION}}/docs/build/reproducible-build.md).
