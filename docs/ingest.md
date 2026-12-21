# Local lossless FLAC ingest

Nora accepts local native FLAC recordings starting with the fLaC signature.
Use the recording path directly in a recipe. Nora decodes to the same PCM mixer
without an intermediate WAV, external codec dependency, or other program.

    nora inspect Ambience.flac
    # demo.nora:
    mix 48000 96000
    layer Ambience.flac 0 1000 0 0 in=48000 out=144000
    # shell:
    nora eval demo.nora --out demo.wav --format pcm24 --channels 2

Input: mono or stereo, 16-bit or 24-bit integer PCM, 8–96 kHz, known sample
count, fixed or variable block numbering, and constant stream format. Native
FLAC framing and prediction follow [RFC 9639](https://www.rfc-editor.org/rfc/rfc9639.html).
Header and frame CRCs are checked; optional stream-wide MD5 is not.
Output remains WAV. This does not support Ogg (including Vorbis or Ogg FLAC),
other lossy codecs, live streams without a sample count, or remote sources.
MCP sources must be regular local files with a portable .wav or .flac basename
in the authorized assets directory. Discovery returns a sorted page of names
and skips symlinks, special files and oversize inputs; it is not validation.
Inspect reports FLAC rate, channels, sample count, storage and estimated PCM
bytes without reading audio frames. Preflight uses the same bounded metadata
reader, checks source ranges and normal recipe budgets, and charges the complete
stored FLAC size as a conservative estimate. These operations read STREAMINFO
and metadata block headers only; a corrupt audio frame can still fail rendering.

Use the basename directly with eval, batch, sweep, preview, analyze or as a
reverb impulse. Preview/analyze validate the complete compressed frame stream
but retain only the requested PCM range; unlike WAV reads they are not
constant-time seeks. Keep repeated hot long music and stems in WAV as needed.
Named reels retain the original .flac source basename and caller-supplied
license/reference. All outputs and audition artifacts are WAV, with the same
scope and alias rules as before.

The source is never rewritten. Keep the original recording and its separate
attribution. Nora does not treat artist/license tags as authority, copy metadata
to renders, or resolve external pictures or URLs. Limits: 16 MiB compressed input,
48 MiB decoded PCM per file, 1 MiB and 128 metadata blocks, 16,384 samples per
block, 262,144 coded frames, Rice partition order up to 8, and 64 million
sample/predictor work units per asset, and up to 128 million across an MCP
job. PCM and encoded-input budgets also apply across a job. The full compressed
audio frame stream is decoded per load; crop controls are not compressed seeks.

Verify with NORA=/path/to/nora python3 tools/test_flac.py and tools/test_mcp_flac.py. FFmpeg is used only
to encode independent reference fixtures and check manually authored frames.
No FFmpeg, libFLAC or decompression subprocess runs in production.
Portable projections are not compiled native Rattle.

Local inputs are opened nonblocking before inspecting the returned descriptor;
a named pipe cannot make the reader block awaiting a writer. The CLI accepts a
link to a regular file; scoped MCP paths continue to reject links during open.
The kernel flag values are selected using the standard library target
OS and architecture, including macOS projections without any flag rewrites.
Native Rattle itself still targets x86-64 Linux.
