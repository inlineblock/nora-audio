#!/bin/sh
set -eu
# Run from unpacked projection bundle, with an official Rust 1.88 installer
# component already extracted. No rustup target/toolchain installation.
sysroot=$1
rustup_bin=${RUSTUP:-rustup}
toolchain=$("$rustup_bin" run 1.88.0 rustc --print sysroot)
host=$("$rustup_bin" run 1.88.0 rustc -vV | sed -n 's/^host: //p')
linker="$toolchain/lib/rustlib/$host/bin/rust-lld"
"$rustup_bin" run 1.88.0 rustc --edition=2021 --target x86_64-unknown-linux-musl \
  --sysroot "$sysroot" --remap-path-prefix "$PWD=/nora-portable" \
  -O -C strip=debuginfo -C overflow-checks=yes -C target-feature=+crt-static \
  -C link-self-contained=yes -C linker="$linker" -C linker-flavor=ld.lld \
  projection/main.rs -o nora
