#!/bin/sh
# Build a native Apple Silicon executable from this checkout without installing tools.
set -eu
[ "$#" -eq 1 ] || { echo "usage: sh tools/portable/build_macos.sh OUTPUT_BINARY" >&2; exit 2; }
[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || { echo "Apple Silicon macOS required" >&2; exit 2; }
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
OUT=$1
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac
[ ! -e "$OUT" ] && [ ! -L "$OUT" ] || { echo "output already exists: $OUT" >&2; exit 2; }
RUSTC=$(command -v "${RUSTC:-rustc}")
PYTHON=$(command -v "${PYTHON:-python3}")
case "$RUSTC" in /*) ;; *) RUSTC="$PWD/$RUSTC";; esac
case "$PYTHON" in /*) ;; *) PYTHON="$PWD/$PYTHON";; esac
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
cd "$TMP"
mkdir projection
ln -s "$ROOT/src" src
"$PYTHON" "$ROOT/tools/portable/project_linux.py"
"$RUSTC" --edition=2021 --target aarch64-apple-darwin \
    --remap-path-prefix "$TMP=/nora-portable" -O -C strip=debuginfo \
    -C overflow-checks=yes projection/main.rs -o nora
# Reserve a new destination atomically. Never replace an existing binary.
(set -C; cat nora > "$OUT")
chmod 0755 "$OUT"
