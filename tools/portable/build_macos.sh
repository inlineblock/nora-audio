#!/bin/sh
# Build a native Apple Silicon executable from this checkout without installing tools.
set -eu
export RUSTUP_AUTO_INSTALL=0
[ "$#" -eq 1 ] || { echo "usage: sh tools/portable/build_macos.sh OUTPUT_BINARY" >&2; exit 2; }
[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || { echo "Apple Silicon macOS required" >&2; exit 2; }
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
OUT=$1
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac
base=${OUT##*/}
[ -n "$base" ] || { echo "output needs a file name" >&2; exit 2; }
OUT_PARENT=$(CDPATH='' cd -P -- "$(dirname -- "$OUT")" && pwd -P) || { echo "output needs an existing trusted parent" >&2; exit 2; }
OUT="$OUT_PARENT/$base"
[ ! -e "$OUT" ] && [ ! -L "$OUT" ] || { echo "output already exists: $OUT" >&2; exit 2; }
RUSTC=$(command -v "${RUSTC:-rustc}")
case "$RUSTC" in /*) ;; *) RUSTC="$PWD/$RUSTC";; esac
STAGE=$(mktemp -d "$OUT_PARENT/.nora-build.XXXXXXXX")
trap 'rm -rf "$STAGE"' EXIT HUP INT TERM
STAGED="$STAGE/${STAGE##*/}"
"$RUSTC" --edition=2021 --target aarch64-apple-darwin \
    --remap-path-prefix "$ROOT=/nora-source" -O -C strip=debuginfo \
    -C overflow-checks=yes "$ROOT/src/main.rs" -o "$STAGED"
# Publish the complete binary without replacement. The output parent is
# trusted. If BSD ln treats a late-arriving directory as a destination,
# detect it and remove only this stage's uniquely named matching link.
chmod 0755 "$STAGED"
ln -h "$STAGED" "$OUT" || { echo "cannot publish a fresh binary; the output directory must support hard links" >&2; exit 2; }
if [ ! -f "$OUT" ] || [ -L "$OUT" ] || [ ! "$OUT" -ef "$STAGED" ]; then
    misplaced="$OUT/${STAGED##*/}"
    if [ -d "$OUT" ] && [ ! -L "$OUT" ] && [ ! -L "$misplaced" ] && [ "$misplaced" -ef "$STAGED" ]; then
        rm -f "$misplaced"
    fi
    echo "output changed before publication" >&2
    exit 2
fi
