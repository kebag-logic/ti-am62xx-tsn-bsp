# Building in a container

**Level: Developer**

The tag pins the sources, not the host tools that build them ([what the tag does not pin](reproducible-build.md#what-the-tag-does-not-pin)).

The build container pins those too, and the receipt records them next to the images.

## What the container holds

[`tools/Containerfile`](../../tools/Containerfile) starts from an Arch Linux base image pinned by digest.

Every package comes from one day's snapshot of the Arch Linux Archive, so a rebuild of the file installs the same versions.

Those are the versions the release images were built with on the host: the cross compiler, binutils, xz, e2fsprogs, mtools, fakeroot and Python among them.

It also has the host programs and the `PATH` that change bytes in the root file system ([the list](reproducible-build.md#what-the-tag-does-not-pin)).

The loaders are not built in it. The cards take the pinned ones, as on the host, and the loaders' 32-bit Arm toolchain is not an Arch package.

## Build the release in it

Prefix the [release recipe](reproducible-build.md#build-from-the-tag)'s `make` line with [`tools/in-container.sh`](../../tools/in-container.sh), in the same clean clone:

```sh
RAUC_KEY=YOUR_KEY CONTAINER_MOUNTS="LOADER_DIR SK_LOADER_DIR" tools/in-container.sh make release LOADERS=LOADER_DIR SK_LOADERS=SK_LOADER_DIR
```

The script runs the command in the container, as you, from the repository root. It builds the image first when it is missing.

It mounts the repository, the Buildroot tree and output folder, `../buildroot` and `../buildroot-pb2`, and the release output root, `../release`.

Set `BR_SRC`, `BR_OUT` or `KL_RELEASE_ROOT` in the environment to move them. A development build outside the container defaults to another `BR_OUT`: export one for both ([Build and deploy one piece](../developer/build-one-piece.md#example-2-daemon-code)).

It also mounts `RAUC_KEY` read-only, and `BR2_DL_DIR`, `BR2_CCACHE_DIR` and each `CONTAINER_MOUNTS` folder read-write. Every path must be absolute.

Each folder appears at its own path, so every path a build records is the one a host build records.

The host's `/etc/localtime` is mounted read-only, for the time zone. Nothing else of the host is visible.

It passes on `SOURCE_DATE_EPOCH`, `JOBS`, `BR_JOBS`, `BR2_JLEVEL`, `BR_PER_PACKAGE`, `KL_DEVELOPER` and `TZ` when they are set, so the container sees what a host build would.

It does not pass `BOARD` or `RAUC_CERT`. Give `BOARD` on make's command line, and sign a bench bundle on the host ([Build your own card](../developer/build-image.md#4-build)).

The command runs on the script's own CPUs: `taskset` in the container sets them. Podman and Docker do not pass the caller's affinity on.

So `taskset -c 8-15 tools/in-container.sh make release ...` builds on those 8 CPUs, and `nproc` in the container counts 8 ([parallel build](buildroot.md#the-numbers)).

A clone made with `git clone --shared` or `--reference` keeps its objects in another repository; outside the mounts, git in the container cannot read them. Clone as the recipe does.

Podman runs it by default. `CONTAINER=docker` runs it with Docker instead.

## The receipt

`make release` writes `images/receipt-X.Y.Z.json` after both cards, with [`tools/build-receipt.py`](../../tools/build-receipt.py). It runs in the same shell as the build, so its host and tools are the build's.

`make publication` then stages the upload from it. The upload carries the [published receipt](../integrator/image-build.md#no-dashboard-stack-in-an-image), its public facts only: this one names the host's folders and stays on it.

The receipt is written to a new file, then moved into place. A link at its path stops it.

`make receipt` writes it alone, and then describes the shell it runs in.

| Part | Holds |
|---|---|
| `bsp` | the version, the commit, `changes` (the `git status` lines, untracked files included), and the date the build stamps |
| `host` | the container's image tag, or `null` on a host; the UTC offset at that date; the `rsh`, `xauth` and `passwd` that `PATH` finds |
| `inputs` | the commits the Buildroot and kernel trees are at, the kernel's tag, the sha256 of each loader |
| `release` | `make release` only: its output folder, the checkouts and the loader folders, as its checks found them before the build |
| `tools` | the version line of each host tool and Buildroot host tool the recipe runs, or `not found`, or `exit N` |
| `images` | the sha256 of each output of this version under `images/`, the work folders and the `upload-` folder aside, their files unread; a link in `images/` stops the receipt, those folders included |
| `dashboard_check` | the sha256 of each asset as the check read it; the upload must hold those bytes |
| `raucb_payloads` | the sha256 of each bundle without its signature |

The pins are in the commit. In a release, each loader is its board, `pb2/` or `sk/`, then the name its pin list gives.

Each is read by that name again after the build, and must still match. Other files in the folders are never recorded.

In a developer receipt, each loader is named by the last folder of its path, or more of the path when two folders share that name.

The script stops when git cannot give the commit or the changes, rather than write a receipt that guesses.

Two runs on one build give the same receipt. Two builds of one commit differ in the bundle's hash, which carries the signing time: compare `raucb_payloads`.

Attach the published receipt, `images/upload-X.Y.Z/receipt-X.Y.Z.json`, beside the images. `images/receipt-X.Y.Z.json` names the host's folders: it stays on the build host.

The published receipt gives each tool as its name and version only. A version line that holds any other path stops it ([the upload](../integrator/image-build.md#no-dashboard-stack-in-an-image)).

When two builds' images disagree, compare their receipts first: `host`, `inputs` and `tools` show what changed.

## Proved

A container build and a host build of one commit gave identical files: the kernel and its modules, the root file system, the boot script and both cards.

Each was one `make release` run, one after the other on one host. The bundles' payloads are identical; only their signatures differ.

The scripts run `rauc info` on a copy of the bundle in their temporary folder. rauc refused the bundle on the mounted folder: it trusts tmpfs, not a bind mount.

## Impact

**What can break.** A path outside the mounts is invisible in the container: the build stops with a missing file. A relative path is refused before the container starts.

**What to retest.** For a change to the Containerfile, a whole `make release` in the new image, and a comparison of its receipt and images with the last release's.

**How to undo.** An edited Containerfile gets a new image tag, so the old image stays. Revert the file and the old tag is used again.
