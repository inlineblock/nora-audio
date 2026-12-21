# Nora MCP

Run nora mcp --assets /absolute/inputs --outputs /absolute/renders as a
stdio MCP server. Use separate, existing directories controlled by the host.
Do not give an untrusted local process write access to either directory or
their parents. MCP callers cannot choose a filesystem root. Paths in tools
and layer lines are flat WAV, FLAC or .nori basenames, with ASCII letters, digits,
dots, underscores and hyphens. The first character must be alphanumeric.
Assets must be regular files, not symlinks; output files are create-only.
Successful renders return measured metadata and scoped handles. Preview requests return bounded, sample-exact WAV audio content separately from text metadata.

- nora_spec(): running CLI recipe reference and MCP-specific limits.
- nora_assets(kind?, after?, limit?): page through audio (default) or instrument basenames.
- nora_inspect(asset | artifact): audio format, sample count and amplitude statistics,
  or the note and velocity ranges and take counts of an [instrument](instruments.md).
- nora_eval(recipe, output?, format?, channels?): inline recipe with asset basenames;
  one or two output channels (stereo by default). Returns a job ID,
  reader handle and local filename.
- nora_preview(asset | artifact, start_frame, frame_count): sample-exact WAV
  content and range metadata; up to 192,000 PCM bytes per response. At 48 kHz
  stereo, this is one second. The audio block is separate from text.
- nora_compare(a, b, start_frame, frame_count, match_rms?): aligned A/B
  preview of two render handles, optional RMS attenuation of the louder take
  only. Masters stay unchanged; at most 384,000 total PCM bytes.
- nora_batch(recipes, format?, channels?): up to 32 deterministic recipes, one bounded decoded
  source session; per-take handles and statistics, no PCM in the receipt.
- nora_sweep(recipe, vary, variants, format?, channels?): typed parameter rows sharing one
  bounded decoded source session.

Example eval arguments:

    {"recipe":"mix 48000 48000\nlayer tackle.wav 0 850 0 240\n","channels":1}

Pass the returned `handle` (starts with `nora-output:`) as the `artifact`
argument to a reader such as `nora_preview`. The returned `artifact` **field**
is the WAV's local filename, not a reader handle. Omit `output` unless a
human or another program needs to open a specific filename. With no alias
there is one WAV file; a supplied alias is a second name for the same file
data, not another audio copy. Mono preview retains one channel and the same
frame range. A/B still requires matching channel layouts.

Each line is UTF-8 JSON-RPC 2.0. The server negotiates MCP 2025-11-25 or
2025-06-18 and advertises only implemented tools. It processes one request
at a time, does not spawn processes, and rejects oversized input. Per
request: 96 KiB protocol frame, 64 KiB recipe, 16 MiB of encoded reads per
input asset for a render, 48 MiB total unique asset reads and 48 MiB decoded
resident payload, and at most 2,880,000 output frames per recipe. Header
scans and window reads use the same validated RIFF layout as CLI. WAV
containers up to 512 MiB may be discovered and seek-previewed where their
declared sample layout fits the frame limit. A whole-file analysis may require
selecting a range; inspect falls back to format/duration metadata when an
asset exceeds the full-metering budget. Format support and file delivery limits
are described in [WAV masters](masters.md).
The batch also enforces cumulative source, DSP and output frame limits. MCP roots stay fixed
for the process lifetime. Processes can run concurrently in a trusted shared
output directory: each render has a unique ID, is staged in that directory,
and published without replacing an existing file. Optional aliases are hard
links to the same complete render. Handles are only valid in their configured
output scope. For heavier jobs use a trusted CLI invocation.

Run the contract test with NORA=/path/to/compiled/nora python3
tools/test_mcp.py, and NORA=/path/to/compiled/nora python3
tools/test_mcp_preview.py. The preview contract checks 12 concurrent jobs,
including competing aliases, exact returned PCM, restart, scope, and limit
guards. The Python harness is test-only; protocol and DSP production source
are Rattle. These checks passed in a portable Rust compatibility projection;
native Rattle compilation and real MCP client audio playback remain unverified.
The combined projection also passed blind A/B onset detection (125 ms) and a
32-variant render sharing one 11.52 MB recording. Binary audio belongs in MCP
audio content blocks, not text or a JSON metadata field.

## Check a recipe without rendering

`nora_preflight({"recipe":"...","channels":1,"format":"pcm24"})` uses the
normal parser and shared layer/routing admission checks, opening scoped
WAV headers only. It writes no output, reads no sample payload, and
binds no room processors. Use it after composing a nontrivial recipe
or before making several renders that share a timeline.

A failed check returns the first problem as structured `line` (one-based,
including blank lines/comments), `field`, and `error`. A header-independent
problem, such as a bus graph cycle or a cumulative limit, may have a null
line rather than a guessed source location. For example,
`{"ok":false,"line":8,"field":"in/out","error":"source range outside recording or empty"}`.

On success the estimate includes the output PCM byte count, unique source
count, source bytes expected to read (headers plus payload), decoded audio
bytes, per-play frame visits, conservative resampler and bus work units,
and an upper bound for the Q20 bus buffers. The same receipt always includes
\`voice_work_units\` (partial-frame work) and \`voice_bytes_peak_est\` (headroom for
one live synthesized note). Both are zero when the recipe only uses recordings. The buffer estimate excludes
source audio, output buffers, conversion caches and room state, and is
not a machine RSS or wall-time prediction. Wide PCM sample values,
payload changes, headroom and the room DSP work/memory budgets still have
to pass render-time checks. `pcm_checked` is always false; when
`room_budget_checked` is false, the room processor budget was deferred.
The `nora_eval` contract and existing admission rules are unchanged.

## Check output storage without deleting anything

`nora_output_status({})` reports `logical_bytes`, `distinct_files`, and
`regular_entries` for the configured output root. A render and its hard-linked
alias consume one file's logical bytes. It includes other regular files and any
staged render seen at the time; it skips symlinks, directories and special files.
It returns no paths or handles, reads no PCM, and fails rather than returning a
partial total above 16,384 directory entries.

This is an informational scan, not an atomic snapshot, free-space meter, or
quota. When someone publishes during a scan, check again for a settled total.
For hard enforcement, put the dedicated output directory on storage with a
host-enforced quota. Nora does not reclaim previous outputs: another client
using the same output root or a later stdio session may still need the handle.
Use smaller takes or inline previews when you do not need another render file.

## Scoped FLAC sources
Use portable .flac basenames from the same assets directory as WAV files.
Assets lists names without PCM reads; inspect and recipe preflight are
metadata-only for FLAC. Existing eval, batch, sweep, preview and analyze
use the same bounded in-process decoder; publish and compare still use WAV
artifacts. Read [encoding limits and byte/work accounting](ingest.md).

## Many clients on one local host

MCP replies use the original request ID, not the order of input lines.
Send initialization before tools. Wait for a render handle before sending
a request that uses it. Independent renders run in at most two slots per
process. Asset inspection and recipe preflight have a separate slot.
Named WAV writes keep their relative order. Output inventory, artifact
reads and library operations wait for prior requests and form a barrier
to later requests. The host must separately limit concurrent Nora processes;
the per-process queue is not a machine-wide limit.

The server queues at most 32 render or exclusive requests and 16 metadata
requests. When a lane is full, a new call receives a retryable queue-full
error with its request ID. Stop submitting until earlier requests finish;
do not retry in a loop. A client should read replies while submitting work.
For variants with one owner, score and source set, prefer `nora_sweep` to
resending the same full recipe and decoding its sources for every take.

Send `notifications/cancelled` with `params.requestId` equal to the original
call ID, including its numeric or string type. Cancellation has no reply.
Queued calls are removed. Active eval, batch and sweep check cancellation
between blocks and discard their private staged output if cancellation wins
before publication. A late cancel does not touch published files. Other
exclusive operations can be canceled while queued; once active, they retain
their current write semantics. Unknown and repeated notifications do
nothing. Closing stdin drains accepted work, so send cancellations first.
