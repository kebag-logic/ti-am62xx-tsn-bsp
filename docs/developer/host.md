# Prepare a build host

**Level: Developer**

This page sets up the PC that builds and tests the BSP: the *build host*. Every other Developer page starts from it.

The build host is a Linux PC. The release is built there, in a container that pins the host tools ([Building in a container](../build/container.md)).

## Get the source

Clone the branch you work on. Keep its Git history: the version check and several tests read it.

```sh
git clone --branch release-4.1.0 https://github.com/kebag-logic/ti-am62xx-tsn-bsp.git bsp
cd bsp
```

To rebuild a published release instead, clone its tag: `git clone -b vX.Y.Z` and the same URL. [Rebuilding a release](../build/reproducible-build.md) explains why the tag, not a branch.

The build expects a few folders next to `bsp`, at the same level:

```mermaid
flowchart LR
    Parent[Parent folder] --> BSP[bsp: this repository]
    Parent --> BR[buildroot: pinned Buildroot]
    Parent --> Out[buildroot-pb2: image build output]
    Parent --> Dev[buildroot-dev-...: one-piece build output]
    Parent --> Flex[flexptp: clock daemon clone, for tests]
    Parent --> Rel[release: make release output]
```

*The sibling folders. `BR_SRC`, `BR_OUT`, `FLEXPTP_TREE` and `KL_RELEASE_ROOT` move them.*

`./fetch.sh` clones the pinned Buildroot to `../buildroot`, and the loader sources inside `bsp`. The kernel is the `linux/` submodule; the first kernel build clones it when empty.

## What the host needs

| Task | Needs |
|---|---|
| Simulation and host tests | a C compiler, make, ALSA headers, Python 3, iproute2 with tc, curl, tar, patch; user and network namespaces |
| Kernel and device tree | the cross compiler `aarch64-linux-gnu-gcc`, bc, cpio, kmod, libelf |
| Root file system, one package | Buildroot's needs: wget, rsync, unzip, Python's setuptools and pyelftools |
| Cards | mtools, e2fsprogs, dosfstools, squashfs-tools, fakeroot, xz |
| The release build | Podman or Docker: the container brings the release build's tools |

The full list is [`tools/Containerfile`](../../tools/Containerfile). It is the release host's package list, on Arch Linux.

The loaders are not built in the container: their 32-bit Arm toolchain is not in it. The cards take the pinned loaders ([U-Boot](../build/uboot.md)).

### Check the host first

Run these from `bsp`. Each should print nothing and exit 0.

```sh
unshare -rn true
command -v aarch64-linux-gnu-gcc >/dev/null
```

The first fails when the kernel forbids unprivileged namespaces. The simulation and many tests need them.

A few test fixtures need root. They use `sudo -n`, which never asks for a password: give that user passwordless sudo, or skip those fixtures.

## Time and space

| Task | Time measured | Where |
|---|---|---|
| `make sim`, prepared host | about a minute | [Simulation](simulation.md) |
| `make release`, fresh trees, 8 CPUs, container | 47 to 61 minutes | [Buildroot: measured](../build/buildroot.md#measured) |
| Root file system step alone, 8 CPUs | 35 to 38 minutes | the same |
| Board script self-test, full | 10 minutes more than `--skip-v13`, for the ramp check | [Offline tests](offline-tests.md) |

Downloads come on top. Buildroot fetches every package source on the first build; `BR2_DL_DIR` keeps them for the next.

> **To be measured on a build host:** the peak disk use and RAM of a first `make release`, with downloads and the ccache. The repository gives no figure yet.

Fewer CPUs make the build slower, not different: `taskset -c 0-3 make rootfs` builds on 4 ([the numbers](../build/buildroot.md#the-numbers)).

## From a Windows PC

Use a Linux PC or a Linux virtual machine. The build scripts are Bash scripts for Linux, and the tests need Linux namespaces.

> **To be verified on hardware:** a build in a Linux virtual machine on Windows. No such build is recorded.

## Impact

A wrong host shows up early. A missing tool stops the first build with its name. A missing namespace permission stops `make sim` at setup.

The bytes depend on the host tools. Only the container build matches the release byte for byte ([what the tag does not pin](../build/reproducible-build.md#what-the-tag-does-not-pin)).

To undo, remove the sibling folders and the container image. A developer build's ccache stays in `BR2_CCACHE_DIR` ([ccache](../build/buildroot.md#developer-builds-ccache)).

## Next

[Run the bridge without a board](simulation.md), then [offline tests](offline-tests.md).
