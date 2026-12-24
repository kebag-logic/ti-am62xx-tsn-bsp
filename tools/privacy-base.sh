#!/bin/bash
# privacy-base.sh BASE DIR: put the privacy scanner, its word list and the
# repository's product paths of the commit BASE into DIR.
# The privacy workflow runs it (.github/workflows/privacy.yml). Only the
# base's: a pull request cannot weaken the scan of its own commits.
#
# The base's layout says where they are. The scanner and its words sit in
# tools/ in the original layout, or in common/tools/ beside the common trees.
# The product paths are the repository's own, in tools/. A base without one of
# the three fails: the head's copy is never taken.
#
# The head, the checkout this runs in, may add a listed word but not drop
# one: the scan after the merge would be weaker.
#
# Exit 0 with the three files in DIR, 1 otherwise.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

set -euo pipefail
[ $# -eq 2 ] || { sed -n '2,3p' "$0" | sed 's/^# //' >&2; exit 2; }
base=$1 out=$2

fail() { echo "privacy-base: $*" >&2; exit 1; }
in_base() { git cat-file -e "$base:$1" 2>/dev/null; }

if in_base tools/privacy-words.sha256; then
	scanner=tools
elif in_base common/tools/privacy-words.sha256; then
	scanner=common/tools
else
	fail "the base holds no word list, in tools/ or common/tools/"
fi
for file in "$scanner/check_privacy.py" "$scanner/privacy-words.sha256" tools/privacy-product-paths; do
	in_base "$file" || fail "the base has no $file"
	git show "$base:$file" > "$out/${file##*/}"
done

# The head's word list, where its own layout keeps it.
words=common/tools/privacy-words.sha256
[ -f "$words" ] || words=tools/privacy-words.sha256
[ -f "$words" ] || fail "the head holds no word list"
dropped=$(grep -v -e '^#' -e '^$' "$out/privacy-words.sha256" | grep -cvxFf "$words" || true)
[ "$dropped" = 0 ] || fail "the head drops $dropped listed word(s) from $words"
echo "privacy-base: the scanner and lists of ${base:0:12}, from its $scanner/"
