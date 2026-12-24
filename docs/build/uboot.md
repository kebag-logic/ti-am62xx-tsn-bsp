# Loader sources

[Board configurations](config-map.md) select the R5 and A53 defconfigs. [Boot flow](boot-flow.md) shows where each loader runs.

| Target | Source and limitation |
|---|---|
| `make loaders-pb2` | BeagleBoard fork in `u-boot-pb` |
| `make loaders-sk` | Same fork, EVM defconfigs and [pinned dependencies](../../res/uboot/loaders.pin) |
| `make loaders-myir` | `u-boot-official` with the MYIR port. [fetch.sh](../../fetch.sh) fetches upstream v2026.04. Supply the port separately for the two `myc_am62x` defconfigs. |

For a factory card use the [release loaders](reproducible-build.md#build-from-the-tag). Check the [silicon variant](../boards/silicon.md) before considering a replacement.

## Each board's stages

Each stage a board boots, with the configuration it is built from and the list that pins its bytes. A release card takes only pinned loaders.

| Board | Stage | Configuration | Pinned by |
|---|---|---|---|
| PocketBeagle 2 | `tiboot3.bin`: R5 SPL and the TI firmware | `am6232_pocketbeagle2_r5_defconfig` | [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256) |
| PocketBeagle 2 | `tispl.bin`: A53 SPL, TF-A, OP-TEE | `am6232_pocketbeagle2_a53_defconfig` | [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256) |
| PocketBeagle 2 | `u-boot.img`: U-Boot | `am6232_pocketbeagle2_a53_defconfig` | [`pb2-loaders.sha256`](../../res/sdcard/pb2-loaders.sha256) |
| PocketBeagle 2 | `Image`: Linux | [`bosphorus_am62x_defconfig`](../../res/kernel/bosphorus_am62x_defconfig) | the release's commit |
| SK-AM62B-P1 | `tiboot3.bin`: R5 SPL and the TI firmware | `am62x_evm_r5_defconfig` | [`sk-loaders.sha256`](../../res/sdcard/sk-loaders.sha256) |
| SK-AM62B-P1 | `tispl.bin`: A53 SPL, TF-A, OP-TEE | `am62x_evm_a53_defconfig` | [`sk-loaders.sha256`](../../res/sdcard/sk-loaders.sha256) |
| SK-AM62B-P1 | `u-boot.img`: U-Boot | `am62x_evm_a53_defconfig` | [`sk-loaders.sha256`](../../res/sdcard/sk-loaders.sha256) |
| SK-AM62B-P1 | `Image`: Linux | [`bosphorus_am62x_defconfig`](../../res/kernel/bosphorus_am62x_defconfig) | the release's commit |
| MYIR MYD-YM62X | `tiboot3.bin`: R5 SPL and the TI firmware | `myc_am62x_r5_defconfig` | none: developer only |
| MYIR MYD-YM62X | `tispl.bin`: A53 SPL, TF-A, OP-TEE | `myc_am62x_a53_defconfig` | none: developer only |
| MYIR MYD-YM62X | `u-boot.img`: U-Boot | `myc_am62x_a53_defconfig` | none: developer only |
| MYIR MYD-YM62X | `Image`: Linux | the running board's, with [`kl-tdm8-uac2.config`](../../res/kl-tdm8-uac2.config) | none: developer only |

The PocketBeagle 2 and the SK run one kernel, so both name one defconfig. A release merges no other kernel file. [`test_configs.py`](../../tools/test_configs.py) holds this table to the board files.

The SK's TF-A and OP-TEE are at the PocketBeagle 2 loaders' commits ([`loaders.pin`](../../res/uboot/loaders.pin)). No release builds the MYIR board.

## Host prerequisites for loaders and MYIR

Build loaders on the host. The [release container](container.md) covers the shared kernel and root filesystem. For the MYIR kernel use the first row and the [vendor DTB](install-kernel.md).

| Task | Arch packages | Debian or Ubuntu packages |
|---|---|---|
| Kernel and common tools | `base-devel git bc dtc python openssl aarch64-linux-gnu-gcc` | `build-essential git bc device-tree-compiler python3 libssl-dev gcc-aarch64-linux-gnu bison flex pkg-config` |
| Loaders and binman | `swig gnutls openssl-3 python-setuptools python-pyelftools python-jsonschema yamllint` | `swig libgnutls28-dev python3-dev python3-setuptools python3-pyelftools python3-jsonschema yamllint gcc-arm-linux-gnueabihf` |
| Card tools | `mtools e2fsprogs util-linux` | `mtools e2fsprogs util-linux` |

[build.sh](../../build.sh) expects `CC64=aarch64-linux-gnu-` and `CC32=arm-none-linux-gnueabihf-`. The R5 and OP-TEE builds need the 32-bit compiler.

On Arch put the Arm GNU Linux hard-float toolchain's `bin` directory on `PATH`. On Debian or Ubuntu pass `CC32=arm-linux-gnueabihf-` to any `loaders-*` target, for example `make loaders-sk CC32=arm-linux-gnueabihf-`.

Check binman's Python environment with `python3 -c 'import setuptools, elftools, jsonschema, yamllint'`. A missing import names the dependency to install.

| Symptom | Action |
|---|---|
| `Unknown entry type 'ti-board-config'` | Check `yamllint` in the interpreter running binman. For missing `pkg_resources` check the [binman fix](../../res/uboot/fix-binman-pkg-resources.sh) run by the loader build. |
| `PyInt_AsLong` or `PyString_FromString` undeclared | Check that the [pylibfdt fix](../../res/uboot/fix-pylibfdt-swig.sh) ran on the selected U-Boot tree before regenerating SWIG bindings. |
| Undefined `ENGINE_*` symbols | Check `pkg-config --modversion libcrypto`. With OpenSSL 4 the script looks for OpenSSL 3 for U-Boot tools. |
| Missing `pahole` | Check `CONFIG_DEBUG_INFO_BTF` in the kernel configuration. BTF generation needs pahole. |
| Loop device setup fails after a host kernel update | Check `uname -r` against installed modules. Boot the matching kernel and retry the [card preflight](../../build-spare-sd-ab.sh). |
| Missing `mformat` | Install `mtools`. The card builder relies on the full FAT sector count for ROM boot. |
