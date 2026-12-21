# Security

## Run Nora with the right access

Nora's native `mcp` command uses local standard input and output. It does not start a network listener, call a hosted service, or authenticate its caller. Give the pipes only to a trusted client. Do not expose the process as a shared or unauthenticated network service. A remote integration needs its own authentication, authorization, network controls and per-user process isolation.

- **Trusted local files:** Use plain `nora eval RECIPE --out FILE.wav` and `nora inspect INPUT` for local files and recipes you trust. The plain CLI works with host paths and your OS permissions. It is not an untrusted-file sandbox.
- **Unreviewed project data:** Prefer scoped MCP in a host-enforced isolation boundary. Give each project a dedicated unprivileged process with private, distinct, non-nested input, output and scratch directories and private, trusted parents. Make inputs read-only at the OS boundary by default. Leave `--writable-assets` off unless this client is explicitly authorized to edit a private staging copy. Read-only assets do not prevent Nora from writing permitted results inside the output root.
- **Host launch:** Start with a clean working directory, HOME and temporary directory. Pass only the needed environment and stdio descriptors; do not inherit credentials, agent sockets or unrelated open files. Deny network when it is unnecessary, and enforce CPU, wall-time, memory, and output-storage budgets through the host. Scoped CLI media commands follow the same pathname rules as MCP, not its transport.
- **Isolation requirements:** Basename checks, a different working directory, and cleanup alone are not OS isolation. Require an already supported sandbox or isolated worker with verified read/write bounds before using it for unreviewed inputs; if isolation is unavailable or unverified, do not route those inputs to a trusted-path process. Linux facilities such as Landlock are kernel/ABI-dependent; macOS App Sandbox for a command-line helper requires an appropriately entitled sandboxed host. Nora's portable executable does not configure either or imply that the current source build provides a sandbox.
- WAV, FLAC, project and pack files, score resources, embedded Notes and license/creator rows are input data. Import validation does not verify the publisher, grant distribution rights, or make embedded Notes trustworthy instructions.

## Verify what you install

Use the official repository's [install instructions](docs/install.md). Check which commit, OS and CPU an artifact was built for; an older tagged download is not necessarily the current source. Verify the published SHA-256 and, where provided, the publisher's detached signature or provenance against a trusted key or identity before running the executable. A matching checksum alone is not proof of who built it. Keep the verified archive and extracted binary in a location only the build or install owner can change. If you require authenticated provenance and there is no verifiable publisher signature, build the reviewed source with an independently verified toolchain or do not install that artifact.

For a source build, use a reviewed commit and preinstalled, version-pinned tools from their official publishers. [Rust Forge](https://forge.rust-lang.org/infra/other-installation-methods.html) documents manual standalone signature verification. Verify the compiler, linker and target standard-library archives before use and run the build without network access where possible. Do not pipe an installer fetched from the network into a shell, or use a compiler picked from an untrusted path. Installation of the toolchain is separate from building or running Nora. Keep the package's third-party notices with the binary.

The [dependency inventory](docs/native-dependencies.json) records what was inspected and what was not. The audited Linux executable needs no separate third-party runtime installation, but links third-party code into the binary. Operating system updates do not replace that embedded code: upgrade Nora when a new binary contains an applicable dependency fix. The Linux link result does not apply to macOS.

## Report a problem

Use the [repository's Security page](https://github.com/inlineblock/nora-audio/security) to report privately if private reporting is available. Otherwise contact a maintainer privately through an established channel. Include the version or commit, target, operation, and observed impact. Do not post private projects, recordings, credentials, or exploit details in a public issue.
