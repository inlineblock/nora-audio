#!/bin/sh
# Build a Linux x86-64 static executable directly from this checkout.
set -eu
export RUSTUP_AUTO_INSTALL=0
fail() { printf '%s\n' "$1" >&2; exit 2; }
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
[ "$#" -eq 1 ] || fail "usage: sh tools/portable/build.sh OUTPUT_BINARY"
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || fail "x86-64 Linux required"
OUT=$1
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac
base=${OUT##*/}
[ -n "$base" ] || fail "output needs a file name"
OUT_PARENT=$(CDPATH='' cd -P -- "$(dirname -- "$OUT")" && pwd -P) || fail "output needs an existing trusted parent"
OUT="$OUT_PARENT/$base"
[ ! -e "$OUT" ] && [ ! -L "$OUT" ] || fail "output already exists: $OUT"
RUSTC=${RUSTC:-rustc}
command -v "$RUSTC" >/dev/null 2>&1 || fail "installed rustc 1.88.0 required (set RUSTC or PATH)"
info=$("$RUSTC" -vV) || fail "cannot use selected rustc; select an installed Rust 1.88.0 toolchain"
release=$(printf '%s\n' "$info" | sed -n 's/^release: //p')
host=$(printf '%s\n' "$info" | sed -n 's/^host: //p')
[ "$release" = 1.88.0 ] || fail "Linux build requires Rust 1.88.0"
case "$host" in
    x86_64-unknown-linux-gnu|x86_64-unknown-linux-musl) ;;
    *) fail "selected rustc must be an x86-64 Linux host compiler";;
esac
toolchain=$("$RUSTC" --print sysroot) || fail "cannot locate selected rustc sysroot"
[ -n "$toolchain" ] && [ -d "$toolchain" ] || fail "invalid rustc sysroot"
sysroot=${NORA_SYSROOT:-$toolchain}
target=x86_64-unknown-linux-musl
set -- "$sysroot/lib/rustlib/$target/lib"/libstd-*.rlib
[ -f "$1" ] || fail "installed Rust 1.88.0 x86_64-unknown-linux-musl standard library required (set NORA_SYSROOT if separate)"
linker="$toolchain/lib/rustlib/$host/bin/rust-lld"
[ -x "$linker" ] || fail "selected rustc toolchain has no host rust-lld"
STAGE=$(mktemp -d "$OUT_PARENT/.nora-build.XXXXXXXX")
trap 'rm -rf "$STAGE"' EXIT HUP INT TERM
STAGED="$STAGE/${STAGE##*/}"
# One build and one link, whether or not a release operator records provenance.
set -- "$RUSTC" --edition=2021 --target "$target" \
    --sysroot "$sysroot" --remap-path-prefix "$ROOT=/nora-source" \
    -O -C strip=debuginfo -C overflow-checks=yes -C target-feature=+crt-static \
    -C link-self-contained=yes -C linker="$linker" -C linker-flavor=ld.lld
evidence=${NORA_RELEASE_LINK_EVIDENCE_DIR:-}
if [ -n "$evidence" ]; then
    case "$evidence" in /*) ;; *) fail "link evidence destination must be an absolute path";; esac
    parent=$(dirname -- "$evidence")
    [ -d "$parent" ] && [ ! -L "$parent" ] || fail "link evidence needs an existing private parent"
    [ "$(stat -c '%u:%a' -- "$parent")" = "$(id -u):700" ] || fail "link evidence parent must be owned by the caller and mode 0700"
    umask 077
    mkdir -m 700 -- "$evidence" || fail "link evidence directory must be new"
    set -- "$@" -C "link-arg=-Map=$evidence/Native.Link.map" \
        -C "link-arg=--why-extract=$evidence/Native.Why-Extract.tsv"
fi
"$@" "$ROOT/src/main.rs" -o "$STAGED"
if [ -n "$evidence" ]; then
    [ -s "$evidence/Native.Link.map" ] && [ -s "$evidence/Native.Why-Extract.tsv" ] || fail "missing same-build link evidence"
fi
# Same-filesystem publication of the complete binary without replacement.
chmod 0755 "$STAGED"
ln -T -- "$STAGED" "$OUT" || fail "cannot publish a fresh binary; the output directory must support hard links"
