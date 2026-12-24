# The shared host tools

**Level: Developer**

These host tools hold no product: each reads the BSP checkout it is given with `--root`. Without `--root` it reads the BSP it is in, as every caller here does.

So another BSP can run the same tool on its own checkout. A later change moves them to the common repository; nothing moves yet.

```mermaid
flowchart LR
    T["a shared tool<br/>names no product"] -->|--root| R["a BSP checkout"]
    R --> F["its files<br/>VERSION, pins, documents"]
    R --> L["its lists<br/>tools/bsp-lists.toml"]
```

## What each tool reads

The product's names, limits and inputs are in [`tools/bsp-lists.toml`](../../tools/bsp-lists.toml), one table per tool. [`bsp_lists.py`](../../common/tools/bsp_lists.py) reads a table under the root; a missing file or table stops the tool.

| Tool | Reads in the root | Its table in the lists |
|---|---|---|
| [`version.py`](../../tools/version.py) | `VERSION`, the commit, the stamped files | `[version]`: the USB revision limits, the artifact names, the files that use the version |
| [`release_guard.py`](../../tools/release_guard.py) | `buildroot.pin`, `linux.pin`, the checkouts | `[release]`: the release's inputs, the ignored files a checkout may hold, the packaging tools |
| [`build-receipt.py`](../../tools/build-receipt.py) | the commit, its changes, `linux/`, its date | `[receipt]`: the host and Buildroot tools, the programs whose paths it records |
| [`check_doc_placeholders.py`](../../tools/check_doc_placeholders.py) | the documents, the placeholders table | `[docs]`: the words commands take literally |
| [`check_doc_links.py`](../../tools/check_doc_links.py), [`check_doc_style.py`](../../tools/check_doc_style.py) | the documents | none |
| [`check_package_hashes.py`](../../tools/check_package_hashes.py) | the defconfig, the packages and their hashes | none: its caller names the defconfig and the exempt package ([`test_package_hashes.py`](../../tools/test_package_hashes.py)) |
| [`check_privacy.py`](../../tools/check_privacy.py) | the commits or the tracked text | none: the word list and the product paths are files beside it |

The privacy scanner's `--root` is the current folder by default. CI runs a copy of it from another folder, with the lists of the base.

The receipt records the outputs whose names hold the version. `--artifact NAME` names them instead.

Then an output without the version in its name is recorded, and a missing one stops the receipt.

## Checks

[`test_explicit_root.py`](../../tools/test_explicit_root.py) builds two roots for each tool, plants a fault in one, and runs the tool from a third folder. The fault fails its own root only.

The faults: a malformed version, a kernel off its pin, a missing artifact, a broken link, a long paragraph, an unlisted placeholder, a missing archive hash, a home path.

Each stand-in root also has lists of its own. An artifact name, a release input and a literal word one root lists pass there, and fail in the other.

A root without the lists stops the tool.
