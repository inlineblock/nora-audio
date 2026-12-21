#!/bin/sh
# Build a Linux x86-64 static executable from this checkout. No installation or download here.
set -eu
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
[ "$#" -eq 1 ] || { echo "usage: sh tools/portable/build.sh OUTPUT_BINARY" >&2; exit 2; }
OUT=$1
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac
[ ! -e "$OUT" ] || { echo "output already exists: $OUT" >&2; exit 2; }
RUSTUP=${RUSTUP:-rustup}
export RUSTUP
sysroot=${NORA_SYSROOT:-$("$RUSTUP" run 1.88.0 rustc --print sysroot)}
[ -d "$sysroot/lib/rustlib/x86_64-unknown-linux-musl/lib" ] || { echo "Rust 1.88.0 x86_64-unknown-linux-musl standard library is required (set NORA_SYSROOT if separate)" >&2; exit 2; }
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
cd "$TMP"
mkdir projection
ln -s "$ROOT/src" src
python3 "$ROOT/tools/portable/project_linux.py"
sh "$ROOT/tools/portable/build_linux.sh" "$sysroot"
# Reserve the output atomically so this cannot overwrite an existing artifact.
(set -C; cat nora > "$OUT")
chmod 0755 "$OUT"
