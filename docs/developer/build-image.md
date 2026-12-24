# Build your own card

**Level: Developer**

This page builds a whole image of your own: kernel, root file system, update bundle and a factory card.

Use it for a change that must last, or that the [one-piece deploy](build-one-piece.md) cannot carry.

The result is a *bench card*: for your own boards, signed with your own key. It is not a release. [Rebuilding a release](../build/reproducible-build.md) is a separate recipe.

```mermaid
flowchart LR
    Src[Source and sibling folders] --> Kernel[make kernel]
    Kernel --> Root[make rootfs]
    Root --> Bundle[make bundle: signed]
    Loaders[Pinned loaders] --> Card[make sd or make sd-sk]
    Bundle --> Card
```

*The build order. Each step is a Makefile target; the card is made from the bundle.*

Start on a [prepared build host](host.md) with the pinned Buildroot in `../buildroot` (`./fetch.sh` clones it).

## 1. Get the pinned loaders

The cards carry three loader files that this tree does not build: `tiboot3.bin`, `tispl.bin` and `u-boot.img`. The tree pins them by sha256.

The card step refuses any others. So take them from a verified release card of the same board: its first partition holds them.

Check the release image first as in [Flash the card](../FLASH.md). Keep it outside the checkout, here in `..`.

On the **build host**, from the repository root, with `LOADER_DIR` a new empty folder:

```sh
xz -dk ../sdcard-X.Y.Z.img.xz
mcopy -i ../sdcard-X.Y.Z.img@@1048576 ::tiboot3.bin ::tispl.bin ::u-boot.img LOADER_DIR/
(cd LOADER_DIR && sha256sum --check --strict) < res/sdcard/pb2-loaders.sha256
```

The first partition starts at sector 2048, byte 1048576 ([card layout](../../res/sdcard/layout.json)). `mcopy` reads the image; nothing mounts it.

All three lines must print `OK`. For the SK, use the SK release image and `res/sdcard/sk-loaders.sha256`, in a second folder.

A loader folder that fails the check is the wrong set. [U-Boot](../build/uboot.md) explains where the pinned loaders come from.

## 2. Make a signing pair

A bundle must be signed, and a board installs only bundles its keyring trusts. The release key is not in this tree: only its certificate is, in [`res/rauc`](../../res/rauc).

Make a pair of your own, outside the checkout. If `../bench-key.pem` exists already, keep it: a card built with a pair trusts only that pair.

The first line makes a new one only when there is none:

```sh
[ -e ../bench-key.pem ] || [ -e ../bench-cert.pem ] ||
openssl req -x509 -newkey rsa:4096 -nodes -days 365 \
    -subj "/O=Bench/CN=bench signing" \
    -keyout ../bench-key.pem -out ../bench-cert.pem
```

Keep the pair as long as a card built with it needs updates. Keep the key private and out of every commit.

`make release` refuses a checkout with any file Git does not track.

## 3. Decide what the card trusts

```mermaid
flowchart LR
    Pair[Your pair] --> Sign[Sign your bundle]
    Pair --> Cert[Your certificate] --> Keyring[Keyring of your bench card]
    Sign --> Keyring
    Release[Release bundle] --> Stock[Stock keyring: release boards]
```

*Two trust domains. A bundle installs only where its certificate is in the keyring.*

The image's keyring is [`keyring.pem`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/keyring.pem) in the PB2 overlay. It is the release certificate, so stock boards install only release bundles.

Your bundle builds with the stock keyring too. Then the bench card boots, but it installs only release bundles, not yours.

First note what `git status --short` lists: those are your own changes, which the restore at the end must keep.

For a bench card that takes your later bundles, copy your certificate over that file before `make rootfs`:

```sh
cp ../bench-cert.pem br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/keyring.pem
```

That card then refuses release bundles. To go back to release updates, flash a release card.

`git status` now shows the keyring as changed. Never commit it, and keep it until the last bundle for that card is built: the second bundle needs it too.

That change also matters to `make bundle`. It compares the tree with `origin/main`, and any change outside `docs/` needs a `VERSION` above main's. `make kernel` can add some too, as it rewrites the four tracked device trees `res/tdm8-pb2/*.dtb`.

Without a higher number, it stops with `Changes outside docs/ require VERSION above the base`. For a bench build, write one into `VERSION`, such as `4.1.1-rc0` when main is at `4.1.0`.

A release candidate sorts before its release, so `4.1.0-rc1` is not enough. Never commit this change either.

The number also sets the USB device revision a host sees: `4.1.1-rc0` shows as 4.1.1 ([USB device revision](../versioning.md#usb-device-revision)).

## 4. Build

Give the image an output folder of its own. A folder that built a [single piece](build-one-piece.md) keeps that package as built, even after you undo the source edit.

Set it once, as an absolute path, and keep it for every step below. The card steps take Buildroot's host tools from it too.

```sh
export BR_OUT="$PWD/../buildroot-bench"
```

Then, from the repository root, in this order:

```sh
make kernel
make rootfs
RAUC_CERT="$PWD/../bench-cert.pem" RAUC_KEY="$PWD/../bench-key.pem" make bundle
make sd LOADERS=LOADER_DIR
RAUC_CERT="$PWD/../bench-cert.pem" make sd-sk LOADERS=SK_LOADER_DIR
```

The last line makes the SK card, from the SK loaders. It checks the bundle again with `RAUC_CERT`, so it needs your certificate too. Leave it out for a PB2 only.

| Step | Output | Notes |
|---|---|---|
| `make kernel` | `linux/arch/arm64/boot/Image.gz`, the modules and both boards' device trees | clones the kernel into an empty `linux/` |
| `make rootfs` | `BR_OUT/images/rootfs.tar.gz` and Buildroot's host tools | without `BR_OUT`, in `../buildroot-pb2` |
| `make bundle` | `images/bosphorus-X.Y.Z.raucb` | refuses to overwrite an existing bundle |
| `make sd` | `images/sd/sdcard-X.Y.Z.img` and `.img.xz` | the PB2 card |
| `make sd-sk` | `images/sk/sdcard-sk-am62b-p1-X.Y.Z.img` | the SK card |

`make bundle` checks the new bundle with `RAUC_CERT` and removes it if that fails. Times are on [Prepare a build host](host.md#time-and-space).

`make bundle` also refuses to overwrite a bundle in `images/`. For a second bundle, move the first one away or set `IMAGES` to another folder.

Prefix `make kernel`, `make rootfs` or `make sd` with `tools/in-container.sh` to run it in the [container](../build/container.md), as the release host does. The container takes only absolute paths: an absolute `LOADER_DIR`, also listed in `CONTAINER_MOUNTS`.

Run `make bundle` and `make sd-sk` on the host: the container passes `RAUC_KEY` on, but not `RAUC_CERT`.

## 5. Try the card

The flash helper and the update both check a `.sha256` file next to each file. The build writes none, so make them, from the repository root:

```sh
v=$(python3 tools/version.py version)
(cd images/sd && sha256sum "sdcard-$v.img.xz" > "sdcard-$v.img.xz.sha256")
(cd images/sk && sha256sum "sdcard-sk-am62b-p1-$v.img" > "sdcard-sk-am62b-p1-$v.img.sha256")
(cd images && sha256sum "bosphorus-$v.raucb" > "bosphorus-$v.raucb.sha256")
```

Leave out the line of a card you did not build. These sums show only that a copy arrived whole.

Flash the card on a spare card, not on the card of a working board, with [Flash the card](../FLASH.md).

Use your file and its `.sha256` in place of the download. Then run [First boot](../entry/first-boot.md) and [First sound](../entry/first-sound.md).

### A second bundle, for the update

To try an update on the bench card, build a second bundle with the same pair and keyring. Give it a higher number in `VERSION`, such as `4.1.1-rc1` after `4.1.1-rc0`.

Move the first bundle out of `images/`, then run `make rootfs` and the `make bundle` line again, and make its `.sha256` as above.

Install it with [Update safely](../build/safe-update.md), using your two files in place of the download.

The build ID it asks for is the output of `python3 tools/version.py build-id`, run in the checkout that built the bundle.

> **To be verified on hardware:** a bench card built this way, with its own keyring, booting and then installing a second bundle signed with the same pair.

## Impact

**What can break.** A card that does not boot, from a wrong loader set or a broken kernel.

A card that refuses every update, from a keyring that does not match your key.

**What to retest.** First boot and First sound. If you changed the keyring, install one of your bundles with [Update safely](../build/safe-update.md) and check that the board refuses a release bundle.

**How to undo.** Flash a release card. In the checkout, after the last build for that card, restore only the files this recipe changed:

```sh
git checkout -- VERSION br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/rauc/keyring.pem $(git ls-files 'res/tdm8-pb2/*.dtb')
```

If one of these files was in your first `git status` list, restore it by hand instead. Other files under `res/tdm8-pb2/` keep your edits.

Remove this card's files from `images/`: their names carry its `VERSION`. Remove `../buildroot-bench` too, the output folder you made for it.

Delete the bench key and certificate only when no card built with them needs another update.
