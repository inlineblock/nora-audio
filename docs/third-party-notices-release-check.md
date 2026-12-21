# Third-party notices

The Linux x86-64 binary package includes `THIRD-PARTY-NOTICES.md`, the matching upstream notice texts, and a source-checksum ledger in `third-party/`. This source package does not contain third-party runtime binaries. Its optional direct Rattle/Bazel route needs a separate upstream Rattle checkout.

FFmpeg and SoX are external benchmark/test tools, not runtime dependencies. Python is optional for examples, tests, and the build adapter; none of these tools are bundled in the Linux binary distribution.

Nora is distributed under the [MIT License](../LICENSE). Ship that license alongside the executable and keep the matching third-party notices separate. The synthetic teaching fixtures are generated locally and dedicated to the public domain under CC0-1.0.
