# Install or build the Nora preview

Build current source to use the current MCP tools, editable `.norie`
projects, and repository examples. The historical download below is not
the current feature set.

## Linux x86-64: build current source

On a trusted x86-64 Linux host, use an already installed Rust 1.88.0
compiler and its matching official x86_64-unknown-linux-musl standard
library. The wrapper selects rustc from PATH; RUSTC may name an absolute
standalone compiler. If a rustup proxy is on PATH, select an already
installed toolchain:

    RUSTUP_TOOLCHAIN=1.88.0 sh tools/portable/build.sh ./nora
    ./nora selftest

If the matching target standard library is already installed in a separate
official sysroot, set NORA_SYSROOT to that directory. The host rust-lld
still comes from the selected compiler's toolchain. Verify the compiler
and target component provenance before use.

The wrapper disables rustup automatic installation and compiles the
checked-in Rust source directly. Linux uses a static musl build with
optimization and overflow checks. There is no Cargo dependency graph or
Python build step. Different SDK or compiler metadata can change the
executable bytes, so verify source, toolchain and output checksums.

Both wrappers need an existing trusted output directory that supports hard
links. A completed executable is published without replacing an existing
output. A failed build does not stream partial bytes to the final path.

A release maintainer can set NORA_RELEASE_LINK_EVIDENCE_DIR to an absolute,
nonexistent directory below a caller-owned mode-0700 parent. The same
Linux link writes Native.Link.map and Native.Why-Extract.tsv there.
Ordinary builds produce neither file. Treat this evidence, which can
include local paths, as private.

## Apple Silicon: build current source

Use an existing arm64 Rust compiler and the Apple command-line linker. The
native executable uses the standard macOS system libraries.
This local build does not install anything or require an account:

    sh tools/portable/build_macos.sh ./nora
    ./nora selftest

Select an installed compiler with `RUSTC` if needed. A locally built executable
is not an Apple-notarized download. The wrapper disables rustup automatic
installation here too. FFmpeg is optional for reference codec tests, not a
runtime dependency.

## Start an editable project

Run the stdio MCP server with two existing, separate directories. Add
`--writable-assets` only if the caller should be allowed to edit and pack assets.

    ./nora mcp --assets /absolute/path/to/your/assets --outputs /absolute/path/to/your/outputs

[Agent quickstart](agent-quickstart.md) covers first authoring and a cold import.
[Rainlight Crossing](../examples/rainlight-crossing/README.md) is a complete
sample-free example. Render it from its editable score using either the
[streaming CLI or MCP](stream-eval.md). A hosted service and account tokens
are not needed.

## Historical Linux download: v0.1.0

The [v0.1.0 release](https://github.com/inlineblock/nora-audio/releases/tag/v0.1.0)
offers a static Linux x86-64 executable and its checksum. Verify the checksum
before running it. Basic runtime use does not require a Rust compiler or external
codecs. This version predates the current indexed archives and library API.

The binary archive alone does not include the examples. To run its old
technical demo, also download the **source code archive from the same tag**,
unpack it, change into that source directory, and point to the extracted binary:

    /absolute/path/to/nora selftest
    python3 examples/make_demo.py
    /absolute/path/to/nora eval examples/demo.nora --out demo-v1.wav --channels 1

The script generates original synthetic PCM with Python's standard library.
Use a fresh output filename: Nora does not overwrite an existing file.

