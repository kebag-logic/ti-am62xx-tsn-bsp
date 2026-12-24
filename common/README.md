# The common Buildroot trees

**Level: Developer**

Two external trees hold the Buildroot logic that more than one BSP needs. They carry no product: no package list, board, key or version.

Beside them, [`tools`](tools) holds the host tools more than one BSP runs, each on the BSP root it is given ([the shared host tools](../docs/developer/shared-tools.md)).

| Tree | Name | Does |
|---|---|---|
| [`kl-common`](kl-common/external.mk) | `KL_COMMON` | loads first; checks the order and the BSP root; defines the logic, applies nothing |
| [`kl-common-end`](kl-common-end/external.mk) | `KL_COMMON_END` | loads last; applies that logic once |

## How it works

Buildroot includes each tree's `external.mk` in the order the trees are given. A recipe joins `PACKAGES` when its tree is read.

So a loop over every package sees only the trees read before it. The SoC tree's recipes come after `KL_COMMON`, so the loop runs in the closing tree.

```mermaid
flowchart LR
    B["Buildroot at its pin<br/>its own packages"] --> C["KL_COMMON<br/>checks, defines"]
    C --> M["KL_MILAN<br/>when the image has the daemon"]
    M --> S["one SoC tree<br/>KL_AM62X: its recipes, its fixes"]
    S --> E["KL_COMMON_END<br/>applies once"]
```

*Figure 1. The trees of one build, in loading order. `KL_MILAN` arrives with a later change.*

The BSP's [Makefile](../Makefile) gives every Buildroot call the same ordered list and the BSP root, `KL_BSP_ROOT`. So does [`dev-piece.sh`](../tools/dev-piece.sh).

A caller cannot substitute either. A tree reads the BSP's files only through `KL_BSP_ROOT`, never through a path out of itself.

## What the trees apply

| Logic | When |
|---|---|
| Refuse any Buildroot but the pinned one, unmodified | `BR2_REPRODUCIBLE=y`: always for these images |
| Date the build by the BSP commit (`SOURCE_DATE_EPOCH`) | `BR2_REPRODUCIBLE=y` |
| No build-tree RPATH in a libtool binary: a post-configure hook | every target autotools package |
| The installed RPATH from the start: a CMake option | every target CMake package |
| `bash-pipesize`: bash's pipe size the target's, not the build host's | when the SoC tree names it |
| `rauc-no-pkcs11`: RAUC without the PKCS#11 engine | when the SoC tree names it |
| `stress-ng-libs`: stress-ng's undeclared libraries | when the SoC tree names it |
| `util-linux-libs`: util-linux's libraries over util-linux-libs' copies | when the SoC tree names it |

The SoC tree names its fixes in `KL_COMMON_FIXES`. The AM62x names all four. It applied the last three before.

bash measures its pipe size on the build host, and a host whose user holds many pipes measured a smaller one. The same commit then built a different bash: `bash-pipesize` gives the probe the target's answer.

## What a build refuses

- A list that does not start with `KL_COMMON` and end with `KL_COMMON_END`.
- More than one SoC tree, or another tree than `KL_MILAN` before it.
- No `KL_BSP_ROOT`, a relative one, or one without a `VERSION`.
- The closing tree read twice, or a fix name it does not know.
- An SoC tree without `KL_COMMON` loaded first.

## How to change it

- A fix for one Buildroot package: define it in `kl-common`, apply it in `kl-common-end` under its switch name, list the name in `KL_COMMON_KNOWN_FIXES`.
- Logic for every package: the same, applied in `kl-common-end` only. An SoC tree adds hooks to named packages only.
- Anything that names a board, key or product stays in the SoC tree.

## Impact and checks

A change here changes every image that loads these trees. It carries the [image proofs](../docs/developer/image-proofs.md).

[`test_hooks.py`](../tools/test_hooks.py) loads these trees around a stand-in SoC tree whose last recipes are a CMake and an autotools package. It runs in `make check`.

[`hooks.py`](../tools/proof/hooks.py) compares the real per-package options and hooks of two commits in Buildroot itself.
