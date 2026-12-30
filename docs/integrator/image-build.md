# How the image is built

**Level: Developer**

One external tree, a few pinned sources, one version file.

## Build tree

| Piece | Path | Role |
|---|---|---|
| External tree | [`br2-external/`](../../br2-external) (name `KL_AM62X`) | Buildroot packages, configs, overlays |
| Defconfig | [`bb_pocketbeagle2_avb_defconfig`](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig) | every package of the bridge image |
| Overlays | [`board/common`](../../br2-external/board/common/rootfs-overlay) then [`board/bb-pocketbeagle2`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay) | init scripts, `avb.env`, tools |
| Post-build | [`post-build.sh`](../../br2-external/board/bb-pocketbeagle2/post-build.sh) | modules, executable bits, version stamp; then the early image file check |
| Build script | [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh#L2) | kernel, bootloader, `abcard`, `bundle`, `bootdir` actions |

Release builds run the top-level `Makefile`'s steps; `make help` lists them. [Rebuilding a release from its tag](../build/reproducible-build.md) gives the commands, and a release rebuilds byte for byte from its tag.

## No dashboard stack in an image

Grafana, Prometheus and nginx never enter an image. Grafana's AGPL-3.0 would oblige us to deliver its source with every image, bundle and release asset.

**Which control holds which property.** Each stops an accidental inclusion: a package selected by mistake, a host kit file copied into an overlay, a leftover file.

- [The package check](#the-package-check), at `make release`: no forbidden package selected or owning a file, every file accounted for, no host kit file's bytes.
- The byte guard, at each producer and at the receipt: no Grafana, Prometheus or nginx, by name or build string, in what ships.
- The receipt, [`public_receipt.py`](../../tools/public_receipt.py) and `shipped`: no private path in what is published, and the upload is exactly the checked set.
- The telemetry exporter ships, off by default: `S98telemetry` starts it only with [the diagnostics switch](../developer/diag-switch.md) on. Its host test, a boot test in QEMU and a board run hold that.
- Review and a release that rebuilds byte for byte from its tag hold the rest: a container crafted to hide bytes, which only someone with commit access can add.

The byte checks below fail closed only on the cases they know.

The check that decides runs on the bytes that ship. Every producer ends with [`final-check.sh`](../../tools/final-check.sh) on the file it wrote, and the receipt checks every asset again:

```text
 make rootfs      resolved .config ---------------------- config   stops the build early
 Buildroot        target tree, last post-build hook ----- tree     stops the build early
 make release     .config, file list, rootfs.tar.gz ----- packages stops the release before the bundle
 bundle, bootbundle, MYIR bundle   the signed .raucb ---- final  \
 abcard, spare cards, make sd, sd-sk   the card image --- final   >  a file that fails is removed
 make sd, sd-sk   each card's .img.xz ------------------- final  /
 make receipt     every asset of the version ------------ final, then sha256 of each, in the receipt
 make publication the upload folder -------------------- shipped: the publication set, as the receipt checked it
```

[`check_image_files.py final`](../../tools/check_image_files.py) reads each file by its content, whatever its name, to its last byte.

| A file that is | Is read as | With |
|---|---|---|
| a card image | its MBR, each partition's file system, the bytes outside them | Python |
| a FAT file system | every name, every file | `mdir`, `mcopy` |
| an ext2/3/4 file system | every directory by inode, every file, its length compared | `debugfs` |
| a squashfs, a RAUC bundle | its long listing, every file | `unsquashfs -lls`, `-cat` |
| tar, zip | every member; after a tar's end, zeros only; a zip member decoded from its own data, to its end; before a zip's first member, and each zip comment, read as a file | Python |
| gzip, xz, lzma, bzip2, zstd | every stream or frame, decoded, to the file's last byte | Python, `zstd` |
| a format of none of these signatures | its bytes, for each program's build strings | Python |

Every name is checked, in any case. Files of 256 kB or more are searched for build strings, so a renamed binary is found.

A container's raw bytes are searched too, from 256 kB. That covers data before, between or after its members.

Every byte of a zip after its prefix must be a record's: a member's header, data and descriptor, the directory, the end records. Any other byte is a finding.

A member's data is decoded from the span its directory gives it. Its stream must end at that span's last byte, with the member's size and CRC.

Readers stop at a deflate stream's end, or at a stored member's size. Bytes after that point are read by no one, so they are a finding.

An extra field must be a kind writers add: zip64, NTFS or Unix times, Unix ids, a Unicode name or comment, the jar marker. Each is 64 bytes at most.

**Fail closed.** Each of these is a finding, with its path:

- a tool that is missing, exits non-zero, or prints anything on stderr but its banner;
- a damaged or cut stream;
- data after a compressed stream that is neither another stream nor xz padding;
- a format whose signature the check knows but does not read: lz4, lzop, lzip, cpio, 7z, rar, GPT, an extended partition;
- an lzma stream with settings the reader cannot decode, or a dictionary over 1.6 GiB;
- a sparse tar member whose map goes past the member's size;
- bytes of a zip that no record holds: between its members, before its directory, or after its end record;
- a zip member whose stream ends before its data does, or is cut, or gives another size or CRC;
- a zip folder entry that holds data, an encrypted member, a method other than stored, deflate or bzip2;
- a zip extra field of another kind, over 64 bytes, or cut short;
- a bound reached: 8 containers deep, a million names, 64 GiB read.

A format whose signature the check does not know is no finding. Its bytes are searched for the build strings only.

lzma has no signature. A header any encoder writes is lzma. Any other header is lzma when its first bytes decode, as `lzmadec` would decode them.

A trial decode ends at the first byte other than zero. The trial counts as bytes read.

A start that decodes to zeros only is lzma when non-zero bytes go on past it, or past 64 MiB of zeros. A zero-filled file stays ordinary.

The bounds are counted while reading: each name as its listing arrives, before any directory is loaded. A sparse tar member's holes count as bytes read.

The producers take the readers from `BR_HOST/bin`, which the defconfig builds, then from `PATH`.

**The tree check runs under Buildroot's host Python.** Buildroot puts it first in `PATH` for every hook. It has `bz2` and `lzma` only with three options: `BR2_PACKAGE_HOST_PYTHON3`, `_BZIP2` and `_XZ`.

Kconfig drops `_BZIP2` and `_XZ` when their parent `BR2_PACKAGE_HOST_PYTHON3` is unset. So each defconfig sets all three, once each, to a plain `y`.

[`check-host-python.sh`](../../tools/check-host-python.sh) reads the `.config` Buildroot wrote, not the defconfig. Kconfig has already applied its rules there, so each option must read exactly `=y`.

`make rootfs` runs it before any package is built, so a dropped option stops the build in its first minute.

Local CI runs Kconfig on every defconfig into a scratch folder, then the same check ([`test-check-host-python.sh`](../../tools/test-check-host-python.sh)). It needs `BR_SRC`, a Buildroot checkout at `buildroot.pin`.

The test also resolves three wrong defconfigs, each refused: the parent unset on a later line, `_XZ` unset, and `_BZIP2="y"`.

**To modify it.** A hook that imports another optional module needs that option in each defconfig and in the check's `OPTIONS`. Every board is checked, whatever its hooks run.

**The receipt.** `make receipt` checks every asset of the version and records each sha256 under `dashboard_check`. A folder it cannot list, or a link in `images/`, stops it.

A work or `upload-` folder that is a link stops it too. Their files are not read: none of them ships, and the upload is checked whole later.

**The upload.** `make publication`, last in `make release`, stages `images/upload-VERSION/` with [`publication.py`](../../tools/publication.py). It holds the bundle and both cards' `.xz`, each with its `.sha256`, and the published receipt.

```text
 images/receipt-VERSION.json (build receipt, stays on the build host)
   |-- dashboard_check.checked: each asset's sha256 ----> the assets, their .sha256
   '-- public_receipt.py: allowlist, types, sha256s, check_privacy.py ----> upload's receipt-VERSION.json
```

The build receipt names the host's folders, so it never ships. The published receipt holds only the facts [`public_receipt.py`](../../tools/public_receipt.py) lists, the same bytes each time.

Every digest must be a sha256. The container is `null` or a `localhost/bsp-build:` tag of 12 hex digits. Tools and programs are only those the receipt records.

Free text is one line with no folder. A tool publishes its name and version only: `/usr/bin/gcc 14` becomes `gcc 14`.

Any other path in a tool's version line stops the receipt: an option joined to it (`-I/srv/x`), a relative path, a home (`~user`). A date such as `2023/03/25` is no path.

A release's loaders are exactly both boards' pin lists: none missing, none added, no other digest.

Each string must pass [`check_privacy.py`](../../tools/check_privacy.py) as decoded, then the whole text as written. Otherwise nothing is staged.

`check_image_files.py shipped RECEIPT DIR` then reads that folder whole. `RECEIPT` is the build receipt: the check derives the published one again and compares.

It fails on a missing, extra, renamed or changed file, a link, an asset the receipt never checked, or a receipt it cannot publish.

A folder that fails, for any reason, is removed. Upload that folder as it is, and nothing else.

**To modify it.** Edit `FORBIDDEN` and `SIGNATURES` in the tool. A new name can match a real file: run `final` on a built bundle and card first.

A new output format needs its signature in `kind_of`, a test that recognises it, and a reader in `container`.

Until the reader exists, list the signature as not read: the check then fails on it. A format with no signature at all is searched as bytes only.

A new producer must end with `final-check.sh` on what it writes. [`test_check_image_files.py`](../../tools/test_check_image_files.py) holds each producer to that order.

A new release asset needs its published name and its path under `images/` in `PUBLICATION` (`public_receipt.py`), and a producer that checks it before the receipt.

A new fact in the published receipt needs its line in `facts`, with its type checked. Every download then carries it: make sure it names nothing of the build host.

Add it to the download table in [Start here](../start-here.md) too.

**Impact.** The final check reads a whole card. It takes about 25 s per 1.5 GiB root on a desktop, and adds to every card build.

The telemetry kit for the USB host holds our own `prometheus.yml` and `grafana.ini`. It is never a release asset: if that changes, this check must not be weakened for the board's files.

See [Versioning](../versioning.md) and [Buildroot external tree](../build/buildroot.md).

## The package check

`make release` runs [`release_packages.py`](../../tools/release_packages.py) after the root file system step. It reads what Buildroot recorded, not the bytes.

```text
 tools/release-packages.txt  forbid NAME, made PATH WHO, modules STAGE WHO, host DIR
        |
 BR_OUT/.config ------------------- a forbidden package selected? -------------------\
 BR_OUT/build/packages-file-list.txt  each file's package                              \
 BR2_ROOTFS_OVERLAY folders --------- each overlay file                                 > refused, naming each file
 STAGE/lib/modules ------------------ each staged kernel module                          |
 BR_OUT/images/rootfs.tar.gz ------- each file and link: a package's, an overlay's,    /
                                     a staged module or a made path; no host kit bytes /
```

The list forbids the dashboard stack, the developer tracers and the host kit. A package it does not name is allowed, so a new package needs no edit.

Every file and link of the tar must be a package's, an overlay's, a staged kernel module or a `made` path. Folders, device nodes and fifos are skipped.

Buildroot takes each package's file list as the package installs. Its target-finalize step and the board hooks write later, so their files have `made` lines.

A `made` line names one path, never a pattern. The SK hook's four files are listed one by one; the rest of the SK's board profile is the milan-bridge package's.

The kernel modules are the files `make kernel` staged, without the `build` and `source` links. With `BR2_ROOTFS_MERGED_USR`, as on the PB2, they are under `usr/lib/modules`.

A name is compared as written. `etc/hostname ` with a trailing space is another file, refused unless something accounts for it.

A file a forbidden package owns is refused whatever the configuration says. So is any file with the bytes of a tracked file under `host/`.

**To modify it.** A new file from a post-build hook, or from a new package's finalize hook, needs a `made` line naming its writer. Else the release stops there.

A kernel staged elsewhere needs its `modules` line changed with `STAGE_DIR` in `boards/pb2.conf`: a test holds the two equal.

A new developer-only package needs a `forbid` line. Run `make release` once on a full build: the check lists every file it refuses.

**Impact.** It reads the tar once and hashes only files the size of a host kit file. It adds a few seconds to a release.

## Packages this tree adds

| Package | Installs | Pinned by |
|---|---|---|
| [`flexptp-gptp`](../../br2-external/package/flexptp-gptp/flexptp-gptp.mk) | `flexptpd`, `flexptpd-status` | [`flexptp.pin`](../../br2-external/package/flexptp-gptp/flexptp.pin), and the [patches](#flexptp-patches) beside it |
| [`milan-bridge`](../../br2-external/package/milan-bridge/milan-bridge.mk) | `milan-ctrld`, `milan-mediad`, `milan-dp`, `milan-bridge.sh` | [`milan-fpga.pin`](../../milan-linux/milan-fpga.pin) |
| [`milan-fpga-src`](../../br2-external/package/milan-fpga-src/milan-fpga-src.mk) | milan-fpga sources, tsn-c-stack, lwSRP | [`milan-fpga.pin`](../../milan-linux/milan-fpga.pin), sha256 checked |
| [`milan-obs`](../../milan-obs/README.md) | PRU and M4F observer, off by default | this repository |
| [`pru-binutils`](../../br2-external/package/pru-binutils/pru-binutils.mk) | the PRU assembler, host only | its hash file |

The defconfig also selects RAUC, nftables, ethtool, iperf3 and rt-tests.

See the [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig) for the full list.

## The flexPTP pin

| Rule | Source |
|---|---|
| `FLEXPTP_REPO` and `FLEXPTP_REV` name the fork revision | [`flexptp.pin`](../../br2-external/package/flexptp-gptp/flexptp.pin) |
| Moving the pin is a reviewed change | [`flexptp.pin`](../../br2-external/package/flexptp-gptp/flexptp.pin) comment |
| Rerun the fork's conformance suite at the new pin | [`flexptp.pin`](../../br2-external/package/flexptp-gptp/flexptp.pin), [suite README](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/tests/conformance/README.md) |
| A local tree: `FLEXPTP_GPTP_OVERRIDE_SRCDIR` in `local.mk` | [`flexptp-gptp.mk`](../../br2-external/package/flexptp-gptp/flexptp-gptp.mk) |
| Buildroot applies the package's patches on the pin, in name order; an override tree gets none | [`flexptp-gptp/`](../../br2-external/package/flexptp-gptp) |

## flexPTP patches

The numbers continue the series the fork took in when the pin moved to its gptp head (0001 to 0032).

| Patch | What it changes |
|---|---|
| `0033-servo-skew-variance` | the Kalman servo's skew process variance is 1E-11, not 1E-12, so the servo follows the PHC's frequency as board power changes it. Four loaded cores moved it 135 to 195 ppb in 10 s; the time error peaked at 94 to 119 ns, past the 100 ns lock limit. Replayed, those five onsets peak at 51 to 66 ns and stay locked. [`test_flexptp.py`](../../tools/test_flexptp.py) checks it |
| `0034-servo-variance-commands` | `ptp servo st`, `sg` and `stm` compare their argument with `default`; they appended to it, so any argument aborted flexptpd, also from its configuration file. `stm default` restores the start value. The fork's `tests/linux/test_servo_cli.c` checks it |
| `0035-servo-anti-windup` | the core keeps the tuning within the PHC's frequency limit (`max_adj`) and tells the Kalman servo the tuning the clock took. A new grandmaster a few ms off is slewed at the limit; patch 0036 steps to one more than 100 us off. On the first Sync after a grandmaster change, if its time moved past 1 us, the servo starts afresh, keeping the tuning. No overshoot past 1 us in the host cases tested ([finding 9](../findings/09-servo-windup.md)); other orderings: [#83](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/83). The fork's `tests/linux/test_servo_windup.c` checks it; [`test_flexptp.py`](../../tools/test_flexptp.py) prints its lines |
| `0036-servo-step-on-grandmaster-change` | a new grandmaster more than 100 us off is stepped to, once, instead of slewed (12 ms took 26 to 29 s). The servo starts afresh, keeping the tuning. Eight Syncs within 100 us end the wait for a step. Up to 100 us, and for the same grandmaster, nothing changes. `ptp gmstep NS` sets the threshold, 0 turns it off ([finding 9](../findings/09-servo-windup.md#a-step-onto-a-new-grandmaster)). A step the kernel refuses is not counted, and the next Sync tries again. The fork's `tests/linux/test_servo_windup.c`, `test_gmstep_cli.c` and `test_step_hook.c` check it |
| `0037-status-first-grandmaster` | the status block says which clock was the first grandmaster since start: none yet, this clock or another. `milan-ctrld` needs it to count a change right after boot ([#97](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/97)). It takes a spare byte that was 0, so the layout stays 3 and either program works with an earlier one. `flexptpd-status` prints it as `firstGm`. The fork's `tests/linux/test_lock_gm_change.c` and `test_pdelay_negative.c` check it |

## Kernel patches

| Set | Path | Notable patches |
|---|---|---|
| CPSW for the Ethernet Cap | [`ethcap-patches/`](../../res/tdm8-pb2/ethcap-patches) | `0011` CBS offload, `0026` strict DMA bins, `0037` admission gate, `0038` boot training, `0043` one NAPI per polled queue, `0044` no entropy timer on the isolated CPUs, `0045` no stale tick there, `0046` no panic on an AF_XDP stop under traffic, `0047` idle polling on chosen CPUs, `0062` a wait in the PTP timestamp queue, from mainline after 7.4, `0063` and `0064` two bad reads of the DP83867 caught |
| USB network | [`ncm-patches/`](../../res/tdm8-pb2/ncm-patches/0004-usb-gadget-ncm-pace-bulk-requests.patch) | `0004` paces bulk requests, at most 50 Mbit/s; `0011` ends the USB controller's wait at an endpoint's stop with the command, 1 ms at most, on DWC_usb3 3.10a or later; `0012` lets the USB controller fetch isochronous and interrupt data first; `0013` prepares the USB controller for the next control request at once; `0014` disconnects and connects again when the controller has lost the host |
| USB audio | [`uac2-patches/`](../../res/tdm8-pb2/uac2-patches) | channel counts, completion diagnostics |

The kernel command line isolates CPUs 1 to 3.

See `PB2_ETHCAP_APPEND` in [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh#L144).

## Boot path and A/B slots

![Boot path: ROM, SPL stages, U-Boot, bootchooser, slots](../diagrams/boot-rauc.svg)

*Figure 1. Boot chain and the slot choice. The table below and [Recover](../entry/recover.md#how-the-board-picks-a-slot) give the exact rules.*

| Stage | What happens | Source |
|---|---|---|
| ROM to `tiboot3.bin` | R5 SPL starts | [Boot flow](../build/boot-flow.md) |
| `tispl.bin` | TF-A, OP-TEE, then the A53 SPL | [Boot flow](../build/boot-flow.md) |
| `u-boot.img` | runs the bootchooser script | [`pb2-boot.cmd.in`](../../res/ab/pb2-boot.cmd.in) |
| Bootchooser | first slot in `BOOT_ORDER` with attempts left | [`pb2-boot.cmd.in`](../../res/ab/pb2-boot.cmd.in#L99) |
| No stored environment | U-Boot started on its built-in one: read both stored copies once more; only if neither holds `BOOT_ORDER`, write defaults and boot A | [`pb2-boot.cmd.in`](../../res/ab/pb2-boot.cmd.in#L47) |
| Slots | A is `mmcblk1p2`, B is `mmcblk1p3` | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |
| Bootloader slot | `boot-mbr-switch`, one sector write | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |
| Health | in both slots, `S99bootgood` waits up to 90 s for health, then runs `rauc status mark-good`; healthy but not markable is `uncommitted` | [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) |
| Unhealthy boot | 150 s after it starts, `S04watchdog` reboots a boot without `good` or `uncommitted`, only while the other slot has attempts left; otherwise the board stays up | [`S04watchdog`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S04watchdog) |
| Uncommitted boot | left running: no forced retry | [`S04watchdog`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S04watchdog) |
| Both slots spent | U-Boot gives each 3 attempts again and resets | [`pb2-boot.cmd.in`](../../res/ab/pb2-boot.cmd.in) |

## Factory card

![Factory card: environments, boot FAT, root slots A and B, persistent storage](../diagrams/factory-card.svg)

*Figure 2. The factory card, from [`layout.json`](../../res/sdcard/layout.json).*

| Part | Device | Label | Content | Source |
|---|---|---|---|---|
| U-Boot environment | raw, at 512 KiB and 768 KiB | | two redundant copies | [Flashing the SD image](../FLASH.md) |
| Boot | `mmcblk1p1`, FAT, 300 MiB | `BOOT` | `tiboot3.bin`, `tispl.bin`, `u-boot.img`, `boot.scr` | [`build-sdcard.py`](../../res/sdcard/build-sdcard.py#L145), [`bootdir`](../../build-tdm8-uac2-pb2.sh#L582) |
| Root slot A | `mmcblk1p2`, ext4, 1.5 GiB | `rootfs.0` | the release's root | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |
| Root slot B | `mmcblk1p3`, ext4, 1.5 GiB | `rootfs.1` | the same root on a new card | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |
| Persistent storage | `mmcblk1p4`, ext4, 256 MiB | `data` | empty; identity, SSH host keys and settings after first boot | [Owner provisioning](../owner-provisioning.md) |

`build-sdcard.py` derives every file system UUID from the image name, so copies of one image are identical; the PB2 and SK images differ ([`build-sdcard.py`](../../res/sdcard/build-sdcard.py#L141)). An update writes only the slot not booted.

The three loaders come from outside this tree and are pinned by hash: `bootdir` copies them only if they match [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256).

`bootdir` makes `boot.scr` from [`pb2-boot.cmd.in`](../../res/ab/pb2-boot.cmd.in) with Buildroot's `mkimage`, so the tag rebuilds it ([Rebuilding a release](../build/reproducible-build.md)).

## Root login

| Item | Value | Source |
|---|---|---|
| User and password | `root` / `root`, on the serial console and over ssh | [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig#L19) |
| Stored as | a SHA-256 crypt hash with a fixed salt, so the build repeats | [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig#L19) |
| A changed password | lives in the booted slot's `/etc/shadow`; an update installs a new slot with `root` again | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf), [Owner provisioning](../owner-provisioning.md) |

Prefer keys in `etc/ssh/authorized_keys` on the persistent partition: they survive updates. Keys do not turn password login off; change the password in each slot.

## Signing

| Item | Value | Source |
|---|---|---|
| Bundle command | `rauc bundle --cert --key` | [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh#L912) |
| Default certificate | `res/rauc/rauc-dev.cert.pem` | [`RAUC_CERT`](../../build-tdm8-uac2-pb2.sh#L546) |
| Default key | `res/rauc/rauc-dev.key.pem`, not in the repository | [`RAUC_KEY`](../../build-tdm8-uac2-pb2.sh#L547) |
| Board keyring | `/etc/rauc/keyring.pem` | [`system.conf`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |
| No RTC on the board | the signing time is used for validity | [`use-bundle-signing-time`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/system.conf) |

Set `RAUC_CERT` and `RAUC_KEY` to your own pair.

Then ship the matching `keyring.pem` in the overlay.

## Version to USB device revision

| Step | Result | Source |
|---|---|---|
| `VERSION` holds `MAJOR.MINOR.PATCH` | for example `4.0.0` | [`VERSION`](../../VERSION), [Versioning](../versioning.md) |
| `tools/version.py stamp` | writes `VERSION_ID` into `/etc/os-release` | [`version.py`](../../tools/version.py#L48), [`post-build.sh`](../../br2-external/board/bb-pocketbeagle2/post-build.sh#L108) |
| `usb-bcd-device` | packs 3.x as `0xMMPP` (MINOR, PATCH) and 4.x as `0xAMPP` (MAJOR, MINOR, PATCH) | [`usb-bcd-device`](../../br2-external/board/common/rootfs-overlay/usr/sbin/usb-bcd-device) |
| The gadget script | writes it to `bcdDevice` | [`tdm8-uac2.sh`](../../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh#L476) |
| Hosts see | `0x4000` for 4.0.0, `0x9642` for 3.96.42 | [Versioning: USB device revision](../versioning.md#usb-device-revision) |

A changed `bcdDevice` makes hosts reload the audio configuration. The build refuses a 4.x version the packing cannot hold ([`version.py`](../../tools/version.py#L25)).

## References

| Source |
|---|
| [Versioning](../versioning.md) |
| [Boot flow](../build/boot-flow.md) |
| [Update safely](../build/safe-update.md), [Recover](../entry/recover.md) |
| [Owner provisioning](../owner-provisioning.md) |
| [Rebuilding a release from its tag](../build/reproducible-build.md) |
| [Latest release page](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/releases/latest) |
