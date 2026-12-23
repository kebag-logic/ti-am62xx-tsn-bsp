# The shared host tools

**Level: Developer**

These host tools hold no product: each reads the BSP checkout it is given with `--root`. Without `--root` it reads the BSP it is in, as every caller here does.

So another BSP can run the same tool on its own checkout. A later change moves them to the common repository; nothing moves yet.

| Tool | Reads in the root | Stays in this BSP |
|---|---|---|
| [`version.py`](../../tools/version.py) | `VERSION`, the commit, the stamped files | the USB revision limits, the artifact names, the consumer table |
| [`release_guard.py`](../../tools/release_guard.py) | `buildroot.pin`, `linux.pin`, the checkouts | the release's inputs and packaging tools |
| [`build-receipt.py`](../../tools/build-receipt.py) | the commit, its changes, `linux/`, its date | the host tool list |
| [`check_doc_links.py`](../../tools/check_doc_links.py), [`check_doc_style.py`](../../tools/check_doc_style.py), [`check_doc_placeholders.py`](../../tools/check_doc_placeholders.py) | the documents, the placeholders table | the literal words of its commands |
| [`check_package_hashes.py`](../../tools/check_package_hashes.py) | the defconfig, the packages and their hashes | the defconfig's name, the exempt package ([`test_package_hashes.py`](../../tools/test_package_hashes.py)) |
| [`check_privacy.py`](../../tools/check_privacy.py) | the commits or the tracked text | the word list and the product paths |

The privacy scanner's `--root` is the current folder by default. CI runs a copy of it from another folder.

The receipt records the outputs whose names hold the version. `--artifact NAME` names them instead.

Then an output without the version in its name is recorded, and a missing one stops the receipt.

## Checks

[`test_explicit_root.py`](../../tools/test_explicit_root.py) builds two roots for each tool, plants a fault in one, and runs the tool from a third folder. The fault fails its own root only.

The faults: a malformed version, a kernel off its pin, a missing artifact, a broken link, a long paragraph, an unlisted placeholder, a missing archive hash, a home path.
