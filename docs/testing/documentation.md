# Documentation checks

**Level: Developer**

Three checks guard the guides: links, style and placeholders. Run them on every documentation change, before you push.

## Run the checks

From the repository root, with Python 3.10 or later and its `venv` module.

The first three lines make a virtual environment and install the pinned Markdown parser into it, once; after them, no network is needed.

```sh
python3 -m venv ../bsp-venv
. ../bsp-venv/bin/activate
python3 -m pip install --require-hashes -r tools/requirements.txt
python3 tools/check_doc_links.py
python3 tools/check_doc_style.py
python3 tools/check_doc_placeholders.py
python3 tools/test_doc_checks.py
```

In a new shell, run only `. ../bsp-venv/bin/activate` before the checks. [Prepare once](../developer/offline-tests.md#prepare-once) uses the same environment for all offline tests.

Each check prints one line per finding, then a summary with `OK` or `FAIL` and the number of documents read. It exits 1 on a finding, 0 otherwise.

The last line tests the checkers themselves, on fixtures. It does not read the guides, so it never replaces the three checks.

Without the parser, each check prints the install command and exits 1.

## What each one catches

| Check | Reads | Fails on |
|---|---|---|
| Links | every Markdown file Git tracks | a link to a file or a heading anchor that does not exist; a `docs/` path named in any tracked file that does not exist |
| Style | the root `*.md` files and every `*.md` under `docs/` and `host/` | a paragraph over 30 words |
| Placeholders | the same files | an uppercase word in a shell code block that the [placeholders table](../README.md#placeholders) does not list |

All three read what the Markdown renders, through [markdown-it-py](https://github.com/executablebooks/markdown-it-py), a CommonMark parser with GitHub's tables. `tools/requirements.txt` pins it, with hashes.

External URLs are not checked. Code spans and code blocks are never links and never count as words.

## Examples

A link to a moved page:

```text
docs/developer/README.md:12: missing target: simulation.md
```

Point the link at the new page, or keep a one-line pointer page at the old path.

A paragraph that is too long:

```text
docs/build/buildroot.md:97: 31 words (maximum 30): What can break. A missing dependency ...
```

Split it into two short paragraphs, or move a list of things into a table.

A placeholder that is not in the table: the check names the word and its line.

Add the word to the [placeholders table](../README.md#placeholders) with its meaning, or quote it in the command if it is a literal.

Each listed placeholder must appear in some other page's code, so a stale row fails too.

## Rules worth knowing

A heading's anchor is GitHub's: the heading's text in lower case, spaces as `-`, most punctuation dropped. A repeated heading gets `-1`, `-2` and so on.

A word is a run of letters or digits. A hyphenated compound counts once. Link labels count; link targets, code and images do not.

Text in table cells and headings is not a paragraph, so the word limit does not apply there.

Every guide lives under `docs/`. Scripts and configuration name the `docs/` page in their comments; the link check catches those when a page moves.

## Figures

Mermaid figures sit in the page, in a `mermaid` code block, and GitHub draws them. Check that each one parses before you push, with the Mermaid parser of your choice.

The SVG figures under `docs/diagrams/` come from a source file beside each: `NAME.gen.py` writes a draw.io file, `NAME.wavedrom.json` a timing diagram.

[`docs/diagrams/render.sh`](../diagrams/render.sh) regenerates them. It needs the draw.io desktop program under `xvfb-run`, and `wavedrom-cli`. Commit the source and the SVG together.

## Change a checker

The shared code is [`tools/doc_common.py`](../../tools/doc_common.py), with one script per check beside it. [`tools/test_doc_checks.py`](../../tools/test_doc_checks.py) has a test for each behaviour, including Markdown forms that once hid a link or words.

**Impact.** A checker change changes what every later pull request must pass. A looser rule lets broken links through, and a stricter one fails pages that passed before.

**Retest.** Add a fixture that fails without your change, then run all four commands above on the whole tree.

**Undo.** Revert the checker and its test together.

## Impact on a page

A broken link sends a reader to a 404 or the top of a page.

A wrong placeholder can make a reader run a command with a literal they should have replaced.

`make check` runs all four commands, so the [signed CI](../developer/ci.md) of a pull request fails on any finding.
