# Image proofs

**Level: Developer**

A change to how the image is built carries two proofs, never one. Each answers one question and names its two commits.

The harness is in [`tools/proof`](../../tools/proof). Its tests are [`test_proof.py`](../../tools/test_proof.py) and [`test_hooks.py`](../../tools/test_hooks.py).

```mermaid
flowchart LR
    subgraph P1["Proof 1: did the change alter what the tree builds?"]
        B1["base commit"] --> F1["fresh clone<br/>identity fixture"]
        C1["candidate commit"] --> F2["fresh clone<br/>identity fixture"]
        F1 --> S1["make release's steps"]
        F2 --> S2["make release's steps"]
    end
    subgraph P2["Proof 2: does one commit build the same bytes anywhere?"]
        C2["candidate commit"] --> R1["fresh clone, one path<br/>make release"]
        C2 --> R2["fresh clone, longer path<br/>empty cache, main ahead<br/>caller in another zone<br/>make release"]
    end
    S1 --> J1["compare.py proof1"]
    S2 --> J1
    R1 --> J2["compare.py proof2"]
    R2 --> J2
    J1 --> T["hash table, both commits"]
    J2 --> T
```

*Figure 1. The two proofs. Every artifact must match exactly; no difference is allowed.*

## Why two proofs

Two commits never give the same bytes as they stand. The build ID holds the commit hash, and every date is the commit's date.

The build ID reaches `os-release`, both boot scripts and the bundle manifest. So the root archive, the bundle and both cards differ with it.

Proof 1 stamps both trees alike, then compares. Proof 2 keeps the real stamps and builds one commit twice.

No 4.2.0 artifact is called equal to a 4.1.0 artifact. Their stamps differ, so their bytes differ.

## Proof 1: structural equivalence

1. Clone the base commit and the candidate commit fresh, and run each build in the release container with `TZ=UTC`.
2. Apply the identity fixture to both: one version, one build ID, one date, before anything is stamped.
3. Give both the same PB2 and SK loader sets, the same keyring in the image, and one test signing key.
4. Run the steps of `make release` in its order, each tree in a new output folder.
5. Compare the exact sha256 of every artifact below. All must match.
6. Record both commit hashes with the result.

[`fixture.py`](../../tools/proof/fixture.py) writes `9.9.99` into `VERSION`. The card builder reads that file directly and names the card's file systems after it.

It also makes the version tool answer `9.9.99`, build ID `9.9.99+000000000000` and epoch `1797984000`. Every other reader of the identity asks the version tool.

A fixture tree is not clean, so `make release` refuses it, as it must. So proof 1 runs [`release-steps.sh`](../../tools/proof/release-steps.sh): the same make targets, in the same order.

A test holds those steps to [`release.sh`](../../tools/release.sh)'s. Another proves that `make release` refuses a fixture tree.

The base and the candidate may carry different versions. The fixture gives both the same one: a version-changing pair is the normal case.

## Proof 2: repeatability

1. Build the candidate twice with the unmodified `make release`, its real stamps and its guards.
2. Use two fresh clones in paths of different length. Give the second an empty download cache, a `main` that is ahead, and a caller in another time zone.
3. Check the stamps of each build against the commit itself, never against a branch.
4. Compare the same artifact list between the two runs.
5. Replay the signing output of the first bundle on the payload of the second.
6. Compare the two receipts field by field. Paths and signing digests are listed apart.

The time zone is fixed, `TZ=UTC`, for both, whatever the caller's zone. The boot partition's file times are local time, so two zones give cards 10 bytes apart.

## The artifacts

| Artifact | Taken from |
|---|---|
| root archive | Buildroot's `images/rootfs.tar.gz` |
| slot archive | the bundle's `rootfs.tar.gz` |
| kernel image, each device tree | the slot archive's `boot/` |
| modules | the slot archive's `usr/lib/modules` or `lib/modules`, every file and link hashed; none fails the collection |
| bundle payload | bytes `[0, N)` of the bundle |
| PB2 card, SK card | the raw card images |
| PB2 boot script, SK boot script | `boot.scr` from each card's boot partition |
| compressed card | each `.img.xz` the release makes |
| loader sets | each card's `tiboot3.bin`, `tispl.bin`, `u-boot.img` against `res/sdcard/*-loaders.sha256` |

[`collect.py`](../../tools/proof/collect.py) writes these hashes to `hashes.json`. It keeps the bundle, both archives, both boot scripts and the compressed cards beside it.

## The stamps

| Field | Expected value |
|---|---|
| `/etc/bsp-version`, `os-release` `VERSION_ID` | `VERSION`, including an `-rcN` suffix |
| `os-release` `VERSION` and `BUILD_ID`, the bundle's version, `pb2.boot=`, `sk.boot=` | `VERSION` + `+` + the commit's 12 digits |

Proof 1 expects the fixture's values. Proof 2 expects the commit's own, read from that commit with git.

A stale stamp, another commit than the one named, or one differing byte fails the comparison.

## The bundle replay

The payload is bytes `[0, N)`. `N` is the SquashFS `bytes_used` field, rounded up to 4 KiB. The signing output is bytes `[N, end)`.

The signature carries the signing time, so two builds' bundles differ after `N`. Their payloads must not.

`compare.py` puts the first build's signing output after the second build's payload. The result must be the first bundle, byte for byte.

`rauc info` must verify it. An altered payload byte and a cut signing output must both fail verification.

Proof 1 signs with a test key and verifies with its certificate. Proof 2 signs with the key that matches the image's keyring.

## Hooks and options

[`hooks.py`](../../tools/proof/hooks.py) configures Buildroot from each tree, with that tree's own command line. Buildroot's `printvars` then lists every package's options, hooks and dependencies.

Paths become names, and a hook's script is named by its content. Every variable must be equal; `flexptp-gptp`'s lists are named in the result.

A change that alters a recipe on purpose differs in that recipe's variables alone. The pull request names them: a new common fix adds one hook.

## Running it

Set these first, as absolute paths:

| Variable | Holds |
|---|---|
| `KL_PROOF_LOADERS`, `KL_PROOF_SK_LOADERS` | the pinned PB2 and SK loader sets |
| `KL_PROOF_BUILDROOT` | a Buildroot clone that holds the `buildroot.pin` commit |
| `KL_PROOF_LINUX` | a kernel clone that holds the `linux.pin` commit |
| `KL_PROOF_KEY`, `KL_PROOF_CERT` | the signing key, and in proof 1 its certificate |
| `BR2_DL_DIR` | the download cache; an empty folder for the empty-cache run |
| `KL_PROOF_MAIN` | optional: a commit that `origin/main` is moved to |

The comparison runs `rauc info` on the replayed bundle, which reads it with `unsquashfs`: both must be on `PATH`. It stops before any check without them.

Then build and compare, with `$base` and `$head` the two commits and `$work` a new folder:

```sh
tools/proof/build.sh fixture "$base" "$work/p1-base"
tools/proof/build.sh fixture "$head" "$work/p1-head"
python3 tools/proof/compare.py proof1 "$work/p1-base/artifacts" "$work/p1-head/artifacts" --cert "$KL_PROOF_CERT"
python3 tools/proof/hooks.py "$work/p1-base/bsp" "$work/p1-head/bsp" "$KL_PROOF_BUILDROOT" "$work/hooks"
```

For proof 2, build `release` twice, then compare with the image's keyring:

```sh
tools/proof/build.sh release "$head" "$work/p2-a"
tools/proof/build.sh release "$head" "$work/p2-longer-path/b"
python3 tools/proof/compare.py proof2 "$work/p2-a/artifacts" "$work/p2-longer-path/b/artifacts" \
  --cert res/rauc/rauc-dev.cert.pem --repo . --commit "$head"
```

Each build takes about an hour and 30 GB. Remove `release`, `buildroot`, `bsp/linux` and `bsp/images` of a build once `hashes.json` is written.

## What a proof may claim

Proof 1: the candidate builds the same bytes as the base, when both are stamped alike. Proof 2: the candidate builds the same bytes in two places.

Neither says a 4.2.0 image equals a 4.1.0 image. Neither replaces a boot test on the boards.

## References

| Source |
|---|
| [Rebuilding a release from its tag](../build/reproducible-build.md) |
| [The common trees](../../common/README.md) |
| [The release container](../build/container.md) |
