# Install or build the Nora preview

Build current source to use the current MCP tools, editable `.norie`
projects, and repository examples. The historical download below is not
the current feature set.

## Linux x86-64: build current source

On a trusted build host, obtain Rust 1.88.0 with the official
`x86_64-unknown-linux-musl` standard library and Python 3.10 or later.
A Linux x86-64 host can use rustup for the pinned target:

    rustup toolchain install 1.88.0 --profile minimal
    rustup target add x86_64-unknown-linux-musl --toolchain 1.88.0
    sh tools/portable/build.sh ./nora
    ./nora selftest

An already prepared official sysroot may instead be passed as
`NORA_SYSROOT` to select the target libraries. The wrapper still needs the
installed Rust 1.88.0 compiler and host linker. Verify the distribution
with its official publisher.
The project build script performs no downloads. It projects the checked-in
Rattle source to Rust and builds a static Linux executable with optimization
and overflow checks. Different SDK or compiler metadata can alter the
executable's bytes, so verify the pinned source, toolchain and output checksum.

## Apple Silicon: build current source

Use an existing arm64 Rust compiler, Python 3 and the Apple command-line linker.
This local build does not install anything or require an account:

    sh tools/portable/build_macos.sh ./nora
    ./nora selftest

Select an installed compiler with `RUSTC` if needed. A locally built executable
is not an Apple-notarized download. FFmpeg is optional for reference codec tests,
not a runtime dependency.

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
before running it. Basic runtime use does not require Rust, Rattle or external
codecs. This version predates the current indexed archives and library API.

The binary archive alone does not include the examples. To run its old
technical demo, also download the **source code archive from the same tag**,
unpack it, change into that source directory, and point to the extracted binary:

    /absolute/path/to/nora selftest
    python3 examples/make_demo.py
    /absolute/path/to/nora eval examples/demo.nora --out demo-v1.wav --channels 1

The script generates original synthetic PCM with Python's standard library.
Use a fresh output filename: Nora does not overwrite an existing file.

The existing Bazel targets are a direct Rattle build experiment and require a
separate, compatible upstream checkout. They are not required for these builds.
Direct Rattle compilation and performance are not certified here.
