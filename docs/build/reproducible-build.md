# Rebuilding a release from its tag

**Level: Developer**

Since 3.96.42, one release commit gives the same bytes in any directory.

This holds for the kernel, the root file system, the update bundle's payload and the factory card.

The PocketBeagle 2 and SK loaders that [`build.sh`](../../build.sh) makes repeat too.

This page tells you what the tag fixes, what your build host still supplies, and how to prove that your build is the release.

![Tag, pins, build host, outputs and the hashes to compare](../diagrams/reproducible-build.svg)

*Figure 1. What the tag pins, what the host adds, and what to compare.*

## What the tag pins

| Input | Pinned by | Source |
|---|---|---|
| This tree | the tag `vX.Y.Z`, set on the release commit itself | [Versioning](../versioning.md#tagging-and-merging) |
| Buildroot | `BUILDROOT_REV` on branch `2026.08.x`; the build refuses any other revision or local changes | [`buildroot.pin`](../../buildroot.pin), [`external.mk`](../../br2-external/external.mk#L50) |
| gPTP daemon | the fork revision in `flexptp.pin` | [`flexptp.pin`](../../br2-external/package/flexptp-gptp/flexptp.pin) |
| milan-fpga sources | `milan-fpga.pin`, sha256 checked | [`milan-fpga.pin`](../../milan-linux/milan-fpga.pin) |
| Kernel | [`linux.pin`](../../linux.pin): the `v7.3` tag that the `fetch` phase clones into an empty `linux/`, and its commit, the `linux` gitlink's too. `make release` refuses any other; the build scripts do too, unless `KVER` names another tag | [`linux.pin`](../../linux.pin), [`KVER`](../../build-tdm8-uac2-pb2.sh#L73), [the check](../../scripts/lib/board-build.sh) |
| Every build date | `SOURCE_DATE_EPOCH` = the release commit's committer date, from `tools/version.py epoch`; the kernel's version string gives it in UTC | [`version.py`](../../tools/version.py), [`build-date.sh`](../../res/build-date.sh), [`external.mk`](../../br2-external/external.mk#L61) |
| Build ID | `VERSION` + the commit's 12-digit SHA | [`version.py`](../../tools/version.py#L44) |
| Card loaders | `tiboot3.bin`, `tispl.bin` and `u-boot.img` of each board, by sha256 only: they are built outside the release clone | [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256), [`sk-loaders.sha256`](../../res/sdcard/sk-loaders.sha256) |

## What makes the bytes repeat

| Mechanism | Effect | Source |
|---|---|---|
| `BR2_REPRODUCIBLE=y` | Buildroot's own reproducibility mode: dates, locale, sorted archives | [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig#L5), [Buildroot manual, "Reproducible builds"](https://buildroot.org/downloads/manual/manual.html#reproducible) |
| Per-package directories | each package sees only the packages it declares, so the order packages build in cannot change the image; a build without them gives the same root file system | [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig#L10), [Buildroot](buildroot.md#per-package-directories-and-parallel-build) |
| Only the release's inputs, a new output folder, clean checkouts at their pins | `make release` runs under `env -i`, in an output folder it makes, from checkouts it has checked ([below](#what-make-release-guarantees)) | [`release.sh`](../../tools/release.sh), [`release_guard.py`](../../tools/release_guard.py) |
| Root password as a fixed-salt hash | the password is still `root`; a clear-text value got a random salt on every build | [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig#L19) |
| bash's pipe size | bash's build measured a pipe of the build host, 65536 bytes or, for a user with many pipes, 8192; a patch gives 65536, a board's own | [`0001-builtins-do-not-measure-the-build-hosts-pipe.patch`](../../br2-external/board/bb-pocketbeagle2/patches/bash/0001-builtins-do-not-measure-the-build-hosts-pipe.patch) |
| `-ffile-prefix-map` on the kernel | the tree's path leaves the debug info that build IDs hash | [`kernel-build-stamps.sh`](../../res/kernel-build-stamps.sh) |
| libtool and CMake build RPATHs | no build-directory bytes stay in a binary | [`libtool-no-build-rpath.py`](../../br2-external/board/common/libtool-no-build-rpath.py) |
| Slot archive | `tar --sort=name --mtime=@SOURCE_DATE_EPOCH`, `gzip -n` | [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh#L861) |
| Factory card | FAT serial, ext4 UUIDs and hash seeds derived from the image name | [`build-sdcard.py`](../../res/sdcard/build-sdcard.py#L141) |
| Boot script | `bootdir` makes `boot.scr` with Buildroot's `mkimage` and `dtc`, dated by `SOURCE_DATE_EPOCH` | [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh#L599) |
| Bundle squashfs | `mksquashfs` dates the file system `SOURCE_DATE_EPOCH`, clamps every file's date to it and sorts each directory; it refuses `-mkfs-time` or `-all-time` beside `SOURCE_DATE_EPOCH` | [`build-date.sh`](../../res/build-date.sh) |
| Loader dates | U-Boot, TF-A and OP-TEE take their build date from `SOURCE_DATE_EPOCH` | [`build.sh`](../../build.sh), [`build-date.sh`](../../res/build-date.sh) |
| Loader certificates | binman's TI certificates: the serial from the sha256 of each certificate's configuration, valid 30 days from `SOURCE_DATE_EPOCH` | [`fix-binman-cert-date.sh`](../../res/uboot/fix-binman-cert-date.sh) |
| Rerun of the root file system | `post-build.sh` leaves `sshd_config` as it is and replaces the kernel modules it installed, and no others, so a rerun on the same tree changes nothing | [`post-build.sh`](../../br2-external/board/bb-pocketbeagle2/post-build.sh), [`install-kernel-modules.sh`](../../br2-external/board/common/install-kernel-modules.sh) |
| MYIR kernel stamps | `build-tdm8-uac2.sh` sets the same build user, host, date and `-ffile-prefix-map` as the PocketBeagle 2 script | [`kernel-build-stamps.sh`](../../res/kernel-build-stamps.sh) |

Two consequences show on the board. Every file carries the commit date. Every card of one release carries the same file system UUIDs. Nothing on the board reads either: `fstab` names `/dev/mmcblk1pN`.

No two MYIR builds have been compared yet: the MYIR row says what is set, not what was measured.

## What the tag does not pin

| Item | Why it matters | What to do |
|---|---|---|
| Host tools outside Buildroot | the kernel's `aarch64-linux-gnu-gcc` and GNU ld, GNU tar and gzip (slot archive), e2fsprogs and mtools (card), xz, fakeroot, python 3: another version can change bytes | build in [the container](container.md), which pins them; `make release` records them in the receipt |
| Host programs that target packages look for | Buildroot's target `tar` records the build host's `rsh` path, OpenSSH its `xauth` and `passwd` paths: a host without them, or with `/usr/sbin` first on `PATH`, gives other bytes in 6 programs | build in [the container](container.md), which has them; or install `inetutils` and `xorg-xauth` and keep `/usr/sbin` off `PATH`; the receipt records the three paths |
| The time zone | mtools writes the boot partition's file times in local time: hosts in two zones give cards 10 bytes apart | build in the release's zone, which its receipt records; [the container](container.md) takes the host's |
| The bundle's signature | RAUC's CMS signature carries the signing time, so the bytes after the payload differ on every signing | compare the payload, not the whole `.raucb` ([below](#prove-it-is-the-release)) |
| The loaders | `tiboot3.bin`, `tispl.bin`, `u-boot.img` come from outside this tree; the tag holds only their sha256 | take them from the release; `bootdir` refuses any other |
| The loaders' EFI capsule | `tiboot3-capsule.bin`'s PKCS#7 signature carries `mkeficapsule`'s signing time | nothing: no card or bundle carries it |
| MYIR loaders | `u-boot-official`'s binman certificates still date from now(), with a random serial | nothing: no release carries them |
| OpenSSL below 3.4 | the loader certificates take their dates from `openssl req -not_before`, new in 3.4; without it they carry the build time | build the loaders with OpenSSL 3.4 or later; `build.sh` says so at its end |
| PB2 loader sources | `fetch.sh` clones u-boot-pb, optee_os and ti-linux-firmware at branch heads, and `build.sh PB2` checks no commit | check them out at the commits in [`loaders.pin`](../../res/uboot/loaders.pin), which `build.sh SK` requires |
| The MYIR kernel's `config` with a reachable `BOARD` | it reads a live board's kernel configuration when `BOARD` answers ssh | nothing for the release: the PB2 and SK kernel takes [its configuration files](config-map.md#kernel-configuration) only |
| A tree without git metadata | an archive download has no commit date, so every date is the build time; the build scripts say so | build from a clone of the tag |
| A rebased or merged copy | another commit has another date and SHA, so other bytes | build from the tagged commit, not from a merge commit |

## Build from the tag

Run in fresh clones, with [uppercase placeholders](../README.md#placeholders) replaced. Keep the loaders and the key outside the clones: `make release` refuses a checkout with any file git does not track.

```sh
git clone -b vX.Y.Z https://github.com/kebag-logic/ti-am62xx-tsn-bsp.git bsp && cd bsp
git clone -b 2026.08.x https://gitlab.com/buildroot.org/buildroot.git ../buildroot
git -C ../buildroot checkout --detach "$(sed -n 's/^BUILDROOT_REV=//p' buildroot.pin)"
RAUC_KEY=YOUR_KEY make release LOADERS=LOADER_DIR SK_LOADERS=SK_LOADER_DIR
```

`YOUR_KEY` must be the private key of the release certificate, [`res/rauc/rauc-dev.cert.pem`](../../res/rauc/rauc-dev.cert.pem). `make release` signs with that certificate and takes no other: it refuses `RAUC_CERT` on the command line and drops it from the environment.

Without that key, build a bench card with a pair of your own instead ([Build your own card](../developer/build-image.md)).

`make release` runs [`tools/release.sh`](../../tools/release.sh): kernel, root file system, bundle, both cards, receipt, upload, in that order. Each step is the [`Makefile`](../../Makefile) target of that name.

### What make release guarantees

| Guarantee | How | Refused |
| --- | --- | --- |
| Only its inputs | It starts `release.sh` under `env -i` with `PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin`, `LANG=C`, `CCACHE_DISABLE=1`, `HOME`, and the inputs `LOADERS`, `SK_LOADERS`, `RAUC_KEY`, `BR_SRC`, `BR2_DL_DIR`, `BR_JOBS`, `KL_RELEASE_ROOT`, `TZ` (and `BUILD_CONTAINER` in the container). Nothing else of the environment reaches a step: `HOSTCC`, `BR2_` symbols, `*_OVERRIDE_SRCDIR`, `KSRC`, `KL_MODDIR` are dropped. | Any other variable on the command line or in `MAKEFLAGS`; `release` with another target; `release.sh` started with anything else in its environment. |
| The pinned loaders | Before anything is built, every file that `pb2-loaders.sha256` and `sk-loaders.sha256` list, in `LOADERS` and `SK_LOADERS`, with its sha256. The receipt records them (`inputs.loaders`). | A missing `SK_LOADERS`; a missing or different loader. |
| Its own output folder | `mktemp -d KL_RELEASE_ROOT/buildroot-XXXXXXXX` (by default `../release`), printed and recorded in the receipt (`release.output_dir`). Every package builds there from its pinned source, each download checked against its hash (`BR2_DOWNLOAD_FORCE_CHECK_HASHES`); the defconfig enables no ccache. | A `KL_RELEASE_ROOT` inside the BSP or Buildroot checkout. |
| Clean checkouts at their pins | Before anything builds, `git status --porcelain --ignored` and `git ls-files -v` of the BSP, `BR_SRC` and `linux/`, and their HEADs, recorded in the receipt (`release.checkouts`). | Any changed, untracked or ignored file but `__pycache__` and Buildroot's `dl/`; a tracked file hidden from `git status`: a sparse checkout, an index entry marked skip-worktree or assume-unchanged; a Buildroot HEAD other than `buildroot.pin`; a `linux/` HEAD other than `linux.pin`, before and after the kernel step. `linux/` may be empty: the kernel step clones it. |
| This run's tools | After the root file system, `rauc`, `mksquashfs`, `unsquashfs`, `mkimage`, `dtc` and `genimage` must resolve to the run's `host/bin`. | A missing one. |

A second release needs fresh clones: the first leaves `images/` and a built `linux/`.

The outputs go to `images/`: the bundle `bosphorus-X.Y.Z.raucb`, and the [receipt](container.md#the-receipt) `receipt-X.Y.Z.json`.

The cards go there too, each with its `.xz`: `sd/sdcard-X.Y.Z.img` for the PocketBeagle 2, `sk/sdcard-sk-am62b-p1-X.Y.Z.img` for the SK.

A release publishes both cards, so it needs `SK_LOADERS`. Without it, `make release` stops before it builds anything.

The upload is `images/upload-X.Y.Z/`: [what may be published](../integrator/image-build.md#no-dashboard-stack-in-an-image), staged by `make publication`.

`LOADER_DIR` holds the release's `tiboot3.bin`, `tispl.bin` and `u-boot.img`. They are built outside this tree and pinned by hash only.

Take them from the boot partition of a released PocketBeagle 2 card, `sdcard-X.Y.Z.img.xz`, then check them as below.

The list is unchanged since 4.0.1, and `bootdir` puts only its files on that partition.

`bootdir` copies them only if they match [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256). It adds `boot.scr`, made from the tree.

[`build.sh`](../../build.sh) `PB2` does not rebuild those loaders. It builds TF-A at the `v2.16.0` that [`fetch.sh`](../../fetch.sh) pins, without `EARLY_CONSOLE`; the pinned loaders predate both. `bootdir` refuses what it builds.

Two builds of one commit give the same three loaders, for `PB2` and for `SK`, in any directory.

`SK_LOADER_DIR` holds the SK's three, which [`sk-loaders.sha256`](../../res/sdcard/sk-loaders.sha256) pins. Build them in a clone of their own, never the release clone, which must stay clean:

1. `./fetch.sh`, which puts the loader trees at the commits of [`loaders.pin`](../../res/uboot/loaders.pin);
2. `SK_AB_ENV=on ./build.sh SK`, which builds them;
3. `./build-tdm8-uac2-sk.sh loaders SK_LOADER_DIR`, which copies them into that new folder under their card names, then prints their sha256.

Then check the folder as below. A different sha256 means another source or toolchain: `make release` refuses it.

`make release` checks both folders against their lists before it builds anything. A missing or different file stops it.

The receipt records each loader's sha256 under `inputs.loaders`, as `pb2/NAME` or `sk/NAME`. To check a folder yourself, from the BSP checkout:

```sh
(cd LOADER_DIR && sha256sum --check --strict "$OLDPWD/res/sdcard/pb2-loaders.sha256")
(cd SK_LOADER_DIR && sha256sum --check --strict "$OLDPWD/res/sdcard/sk-loaders.sha256")
```

A developer build needs no SK loaders: only `make release` asks for both boards. `make sd-sk` and each card step check just the loaders they take.

Start from fresh source trees: TF-A and OP-TEE keep the date of a tree's first build, and OP-TEE counts its builds. `build.sh` notes a reused tree at its end.

A PB2 loader rebuild needs a new pin list, after a boot test of the new loaders on a PocketBeagle 2.

Buildroot builds `mkimage` and `dtc` for `bootdir` (host-uboot-tools in the [defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig)); nothing of it goes on the board.

The system `mke2fs` and `mtools` must come first on `PATH` for the card step.

`bundle` checks the version against `origin/main`, which a clone from GitHub has.

The two Buildroot clone lines do what [`fetch.sh`](../../fetch.sh) does for Buildroot.

[Build your own card](../developer/build-image.md) explains each build step, and [Try a kernel](../developer/deploy-kernel.md) the kernel phases.

## Prove it is the release

The release page lists four hashes. Compare yours.

First find `N`, where the bundle's signature starts: the squashfs size, rounded up to 4 KiB.

```sh
N=$(python3 -c "import struct,sys;f=open(sys.argv[1],'rb');f.seek(40);print((struct.unpack('<Q',f.read(8))[0]+4095)//4096*4096)" images/bosphorus-X.Y.Z.raucb)
```

| File | Command |
|---|---|
| Bundle payload | `head -c "$N" images/bosphorus-X.Y.Z.raucb \| sha256sum` |
| Root archive | `sha256sum images/work-X.Y.Z/raucb/rootfs.tar.gz` |
| Card image | `sha256sum images/sd/sdcard-X.Y.Z.img` |
| Compressed card | `sha256sum images/sd/sdcard-X.Y.Z.img.xz` |

The squashfs superblock stores `bytes_used` at offset 40 ([squashfs format](https://dr-emann.github.io/squashfs/squashfs.html#_the_superblock)).

`rauc info` with the signing certificate as its keyring checks the signature of `images/bosphorus-X.Y.Z.raucb`. A different signing key changes only the bytes after `N`.

## References

| Source |
|---|
| [Versioning](../versioning.md) |
| [How the image is built](../integrator/image-build.md) |
| [Flashing the SD image](../FLASH.md) |
| [Changelog, 3.96.42](../../CHANGELOG.md#39642) |
