# Install or build the Nora preview

## Use the tested Linux x86-64 standalone executable

Verify the binary checksum against the release manifest, then unpack the executable as `nora`. It is an optimized Rust projection of the checked-in Rattle source, compiled to a static x86-64 Linux ELF using rustc 1.88.0 and the musl target. It needs neither Rust nor Rattle nor external codecs on the runtime machine. Get the Linux archive and its checksum from the GitHub release. The extracted binary archive includes the Nora license and third-party notices.

    ./nora selftest
    python3 examples/make_demo.py
    ./nora eval examples/demo.nora --out demo-v1.wav --channels 1

The demo generates original synthetic PCM with Python’s standard library only. Use fresh filenames: Nora does not overwrite an existing output. For real work, supply your own cleared WAV or compatible native FLAC; Ogg Vorbis isn't supported. See [formats](ingest.md).

Start the standard-input/output MCP server with two explicit existing directories:

    ./nora mcp --assets /absolute/path/to/your/assets --outputs /absolute/path/to/your/outputs

No private recordings, hosted endpoints or account tokens are required. See the [MCP tool guide](mcp.md).

## Build the supported executable from source

On a trusted build host, obtain Rust 1.88.0 and its official `x86_64-unknown-linux-musl` standard library, plus Python 3.10+. A Linux x86-64 host can install the pinned Rust target using rustup; an already prepared official sysroot may instead be passed as `NORA_SYSROOT`. Verify the Rust distribution with its official publisher before use. The project build script performs no downloads.

    rustup toolchain install 1.88.0 --profile minimal
    rustup target add x86_64-unknown-linux-musl --toolchain 1.88.0
    sh tools/portable/build.sh ./nora
    ./nora selftest

The wrapper generates Rust from the `.rt` files using the checked-in projection rules, then builds with optimization and overflow checks. It produces a Linux executable regardless of build host. Different SDK or compiler metadata can alter executable bytes; check the published source identity, pinned toolchain and output checksum rather than assuming an unrelated local SHA will match.

### Apple Silicon source build

Use an existing arm64 Rust compiler, Python 3 and the Apple command-line linker.
The local build does not download a toolchain, install files or require an account:

    sh tools/portable/build_macos.sh ./nora
    ./nora selftest

You may select an existing executable through `RUSTC`. A local build is
different from an Apple-notarized downloadable release. FFmpeg is an optional
external verification tool for reference codec tests, not a runtime dependency.

The existing Bazel targets represent a direct Rattle build experiment and require a separate, compatible upstream checkout. They are not required for the supported release, and this preview does not certify direct Rattle compilation or performance.
