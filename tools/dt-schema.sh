#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The pinned device tree schema checker (tools/dt-schema/*.txt): prints a
# folder of the tool cache that holds dtschema and all it needs, fetched once
# from PyPI, each file checked against its pinned sha256.
# Distributions' own dt-schema is often older than the pinned kernel asks for.
#
# Callers put the folder on PYTHONPATH and run python3 FOLDER/bin/dt-validate
# (validation/pb2-tsn/test-dt-schema.py).
#
# usage: tools/dt-schema.sh
#   KL_DTSCHEMA_CACHE  the tool cache; by default $RUNNER_TOOL_CACHE/kl-bsp-dtschema
#                      on a CI runner, else ${XDG_CACHE_HOME:-~/.cache}/kl-bsp/dtschema
#   KL_DTSCHEMA_FETCH  0: never fetch; fail when it is not in the cache
#   KL_DTSCHEMA_PINS   another folder of pin files (the tests' own)
# Needs Python 3.12 or later with pip and its C headers (python3-pip and
# python3-dev on Debian and Ubuntu), a C compiler and flock.
# Exit 0 = the folder printed.

set -eu
pins=${KL_DTSCHEMA_PINS:-$(cd "$(dirname "$0")" && pwd)/dt-schema}
version=$(sed -n 's/^dtschema==\([0-9.]*\) .*/\1/p' "$pins/requirements.txt")

fail() {
	echo "dt-schema: $*" >&2
	echo "dt-schema: the device tree schema check needs dtschema ${version:-?}, pinned in tools/dt-schema:" \
		"let tools/dt-schema.sh fetch it from PyPI, or fill its cache" >&2
	exit 1
}
[ -n "$version" ] || fail "$pins/requirements.txt pins no dtschema"

if [ -n "${KL_DTSCHEMA_CACHE:-}" ]; then
	cache=$KL_DTSCHEMA_CACHE
elif [ -n "${RUNNER_TOOL_CACHE:-}" ]; then
	cache=$RUNNER_TOOL_CACHE/kl-bsp-dtschema
elif [ -n "${XDG_CACHE_HOME:-}${HOME:-}" ]; then
	cache=${XDG_CACHE_HOME:-$HOME/.cache}/kl-bsp/dtschema
else
	fail "no tool cache: set KL_DTSCHEMA_CACHE, RUNNER_TOOL_CACHE, XDG_CACHE_HOME or HOME"
fi
case $cache in
/*) ;;
*) cache=$PWD/$cache ;;
esac

# One entry per pins and Python: two of its modules are compiled for one Python.
key=$({ cat "$pins/requirements.txt" "$pins/build-requirements.txt"
	python3 -c 'import sys, sysconfig; print(sys.version_info[:2], sysconfig.get_platform())'; } | sha256sum | cut -c1-16)
entry=$cache/dtschema-$version-$key

# The caller's Python settings must not add or replace a module.
clean_python() { # <PYTHONPATH> <python arguments>...
	path=$1
	shift
	env -u PYTHONHOME -u PYTHONSTARTUP PYTHONNOUSERSITE=1 PYTHONPATH="$path" python3 "$@"
}
works_in() { [ "$(clean_python "$1" "$1/bin/dt-validate" --version 2>/dev/null)" = "$version" ]; }

if works_in "$entry"; then
	echo "$entry"
	exit 0
fi

[ "${KL_DTSCHEMA_FETCH:-1}" != 0 ] || fail "not in $cache, and KL_DTSCHEMA_FETCH=0 forbids fetching it"
command -v flock >/dev/null || fail "flock (util-linux) is needed to fill the tool cache $cache"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' ||
	fail "the pinned files need Python 3.12 or later, and this is $(python3 --version 2>&1)"
python3 -c 'import os, sys, sysconfig; sys.exit(not os.path.isfile(sysconfig.get_path("include") + "/Python.h"))' ||
	fail "Python's C headers are missing, and one library is built here: install python3-dev"
python3 -m pip --version >/dev/null 2>&1 || fail "Python's pip is missing: install python3-pip"

# Each fetch works in a folder of its own, as tools/go-toolchain.sh does: a
# stalled one holds up no other job. What a killed one left goes after an hour.
tmp=$cache/.tmp
mkdir -p "$tmp" || fail "cannot write in the tool cache $cache"
find "$tmp" -mindepth 1 -maxdepth 1 -type d -name 'fetch.*' -mmin +60 -exec rm -rf {} + || :
work=$(mktemp -d "$tmp/fetch.$$.XXXXXX") || fail "cannot write in the tool cache $cache"
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

echo "dt-schema: fetching dtschema $version from PyPI into $cache (each file's sha256 is pinned in tools/dt-schema;" \
	"KL_DTSCHEMA_FETCH=0 forbids it)" >&2
# No settings of the caller's pip: another index or an extra package is not ours.
pip_install() { # <PYTHONPATH> <folder> <pip arguments>...
	path=$1 folder=$2
	shift 2
	PIP_CONFIG_FILE=/dev/null clean_python "$path" -m pip --isolated --disable-pip-version-check --quiet --timeout 20 \
		install --no-cache-dir --no-deps --require-hashes --target "$folder" "$@" >&2
}
# pylibfdt is built here, with pinned tools: pip would fetch its own, unpinned.
pip_install "" "$work/build" --only-binary :all: -r "$pins/build-requirements.txt" || fail "cannot fetch the build tools"
PATH=$work/build/bin:$PATH pip_install "$work/build" "$work/entry" --no-build-isolation --only-binary :all: --no-binary pylibfdt \
	-r "$pins/requirements.txt" || fail "cannot fetch or build dtschema"
works_in "$work/entry" || fail "what was fetched is no dtschema $version"

# Only the rename is under the lock. Another job may have placed the entry
# meanwhile: it is kept. A broken one is set aside first.
exec 9>>"$tmp/lock" || fail "cannot write in the tool cache $cache"
flock -w 60 9 || fail "the tool cache $cache stayed locked for a minute"
if ! works_in "$entry" 9>&-; then
	[ ! -e "$entry" ] || mv -T "$entry" "$work/broken"
	mv -T "$work/entry" "$entry" || fail "cannot put dtschema in $entry"
fi
echo "$entry"
