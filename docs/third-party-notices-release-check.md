# Third-party notices

The Linux x86-64 binary package includes `THIRD-PARTY-NOTICES.md`, the matching upstream notice texts, and a source-checksum ledger in `third-party/`. This source package does not contain third-party runtime binaries. Its optional direct Rattle/Bazel route needs a separate upstream Rattle checkout.

FFmpeg and SoX are external benchmark/test tools, not runtime dependencies. Python is optional for examples, tests, and the build adapter; none of these tools are bundled in the Linux binary distribution.

Nora itself has no project license in this private candidate. Before publication, the owner must choose a license and approve release. Add the approved text as `LICENSE` at the project root and alongside the Linux executable; third-party notices remain separate.
