# The shared host tools

**Level: Developer**

These host tools hold no product. They sit in [`common/tools`](../../common/tools), beside the common Buildroot trees, and each reads the BSP checkout it is given with `--root`.

So another BSP can run the same tool on its own checkout. A later change moves `common/` to a repository of its own.

```mermaid
flowchart LR
    E["tools/version.py<br/>this BSP's entry point"] -->|"--root this BSP"| T["common/tools/version.py<br/>names no product"]
    T --> F["the BSP's files<br/>VERSION, pins, documents"]
    T --> L["the BSP's lists<br/>tools/bsp-lists.toml"]
```

## The entry points

Each shared tool keeps an entry point in `tools/`, under its old name: `tools/version.py`, `tools/release_guard.py`, `tools/build-receipt.py`, `tools/check_privacy.py`, `tools/check_package_hashes.py` and the three document gates.

So every caller, test and document keeps its command. [`shared_tool.py`](../../tools/shared_tool.py) runs the shared tool with this checkout as `--root`.

The common Buildroot tree dates the build with the shared version tool, which it finds beside itself. It gives the tool the BSP root, `KL_BSP_ROOT`.

## What each tool reads

The product's names, limits and inputs are in [`tools/bsp-lists.toml`](../../tools/bsp-lists.toml), one table per tool. [`bsp_lists.py`](../../common/tools/bsp_lists.py) reads a table under the root; a missing file or table stops the tool.

| Tool | Reads in the root | Its table in the lists |
|---|---|---|
| [`version.py`](../../common/tools/version.py) | `VERSION`, the commit, the stamped files | `[version]`: the USB revision limits, the artifact names, the files that use the version |
| [`release_guard.py`](../../common/tools/release_guard.py) | `buildroot.pin`, `linux.pin`, the checkouts | `[release]`: the release's inputs, the ignored files a checkout may hold, the packaging tools |
| [`build-receipt.py`](../../common/tools/build-receipt.py) | the commit, its changes, `linux/`, its date | `[receipt]`: the host and Buildroot tools, the programs whose paths it records |
| [`check_doc_placeholders.py`](../../common/tools/check_doc_placeholders.py) | the documents, the placeholders table | `[docs]`: the words commands take literally |
| [`check_doc_links.py`](../../common/tools/check_doc_links.py), [`check_doc_style.py`](../../common/tools/check_doc_style.py) | the documents | none |
| [`check_package_hashes.py`](../../common/tools/check_package_hashes.py) | the defconfig, the packages and their hashes | none: its caller names the defconfig and the exempt package ([`test_package_hashes.py`](../../tools/test_package_hashes.py)) |
| [`check_privacy.py`](../../common/tools/check_privacy.py) | the commits or the tracked text | none: its word list is beside it; this BSP's entry point names the product paths |

Without `--root`, a shared tool reads the BSP whose `common/` holds it. The privacy scanner reads the current folder instead.

CI runs a copy of the scanner from another folder, with the lists of the base.

The receipt records the outputs whose names hold the version. `--artifact NAME` names them instead.

Then an output without the version in its name is recorded, and a missing one stops the receipt.

## Checks

[`test_explicit_root.py`](../../tools/test_explicit_root.py) builds two roots for each shared tool, plants a fault in one, and runs the tool from a third folder. The fault fails its own root only.

The faults: a malformed version, a kernel off its pin, a missing artifact, a broken link, a long paragraph, an unlisted placeholder, a missing archive hash, a home path.

Each stand-in root also has lists of its own. An artifact name, a release input and a literal word one root lists pass there, and fail in the other.

A root without the lists stops the tool.

The other tool tests import the shared tools from `common/tools`. Their stand-in BSPs hold the entry point, the shared tool and the lists, as this BSP does.
