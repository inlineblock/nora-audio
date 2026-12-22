# Nora MCP

New to Nora? Start with the [agent quickstart](agent-quickstart.md).

Run nora mcp --assets /absolute/inputs --outputs /absolute/renders as a
stdio MCP server. Use separate, existing directories controlled by the host.
Do not give an untrusted local process write access to either directory or
their parents. MCP callers cannot choose a filesystem root. Paths in tools
and layer lines use scoped Nora-resource or audio basenames with ASCII letters, digits,
dots, underscores and hyphens. The first character must be alphanumeric.
Audio inputs must be private regular files, not symbolic or hard links.
Nora permits its own validated output aliases; output files are create-only.
Nora is not an OS sandbox. Use dedicated trusted roots and enforce storage,
process and access limits at the host.
Successful renders return measured metadata and scoped handles. Preview requests return bounded, sample-exact WAV audio content separately from text metadata.

- nora_spec(): running CLI recipe reference and MCP-specific limits.
- nora_assets(kind?, after?, limit?): page through audio (default), instrument or effect basenames.
  Use nora_library with list for patterns, recipes, notes and indexed archives.
- nora_inspect(asset | artifact): audio format, sample count and amplitude statistics,
  or the note and velocity ranges and take counts of an [instrument](instruments.md).
- nora_analyze(asset | artifact, start_frame?, frame_count?, meters?): waveform,
  rail locations and optional integrated loudness and true peak. Omit the range
  for the full programme; the analysis does not change or render the source.
- nora_preflight(recipe | recipe_file, format?, channels?, stems?): same source
  and graph checks as streaming eval without rendering or publishing.
- nora_eval(recipe | recipe_file, output?, format?, channels?): one or two output
  channels (stereo by default). Returns a job ID, reader handle and local filename.
  Optional [stems](stem-export.md) or [reel](reels.md) use the same source.
- nora_library(action, ...): scoped resources, revisioned pattern edits and
  [indexed projects](indexed-archives.md). The host must allow asset writes.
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

    {"recipe":"mix 48000 48000\nlayer take.wav 0 850 0 240\n","channels":1}

For a saved recipe, use `{"recipe_file":"Session.nora"}` in either
`nora_preflight` or `nora_eval`. Supply exactly one of `recipe` (inline
text) or `recipe_file` (a portable, existing .nora basename within the
asset root). The reader accepts a bounded regular file, not a link,
archive member, output file, remote URL or arbitrary path. It reads
again for each call; preflight does not pin the source or dependencies.
Use a stable read-only snapshot if other processes are editing a project.
Batch and sweep still take inline recipes.

Pass the returned `handle` (starts with `nora-output:`) as the `artifact`
argument to a reader such as `nora_preview`. The returned `artifact` **field**
is the WAV's local filename, not a reader handle. Omit `output` unless a
human or another program needs to open a specific filename. With no alias
there is one WAV file; a supplied alias is a second name for the same file
data, not another audio copy. Mono preview retains one channel and the same
frame range. A/B still requires matching channel layouts.

Each line is UTF-8 JSON-RPC 2.0. The server negotiates MCP 2025-11-25 or
2025-06-18 and advertises only implemented tools. A request line is
limited to 96 KiB, and recipe source (inline or local) to 64 KiB.
Ordinary streaming eval admits up to 28,800,000 output frames subject to
work, source, output and memory budgets. CLI, batch and sweep have separate
limits. MCP batch and sweep cap combined output at 2,880,000 frames.
Scoped WAV containers up to 512 MiB may be discovered and seek-previewed
where the declared sample layout fits the frame limit. Use `nora_analyze`
with `meters:true` to scan a supported mono or stereo WAV or FLAC in
bounded blocks, without loading the full decoded programme into memory.
Integrated loudness is available at 44.1, 48 and 96 kHz; true peak at
48 and 96 kHz. The source codec and input limits still apply. You can
supply both `start_frame` and `frame_count` to measure only that range.
Cancel a long running analysis using the MCP cancellation notification.
`nora_inspect` can still fall back to format and duration; use
`nora_analyze` for waveform or meter values. See [WAV masters](masters.md),
[streamed evaluation](stream-eval.md) and [source limits](ingest.md).

Processes can run concurrently in a trusted output directory. Each render
has a unique ID, stages privately in that directory, and publishes without
replacing a file. Optional aliases share the same complete render data.
A handle is valid only in its configured output root. The host chooses CPU,
memory and disk limits across processes.

Run the contract test with NORA=/path/to/compiled/nora python3
tools/test_mcp.py, and NORA=/path/to/compiled/nora python3
tools/test_mcp_preview.py. The preview contract checks 12 concurrent jobs,
including competing aliases, exact returned PCM, restart, scope, and limit
guards. The Python harness is test-only; the protocol and DSP are implemented
in the native Rust executable. The earlier test receipt also recorded blind
A/B onset detection (125 ms) and a 32-variant render sharing one 11.52 MB
recording. Client audio playback still depends on the MCP host. Binary audio belongs in MCP
audio content blocks, not text or a JSON metadata field.

## Check a recipe without rendering

`nora_preflight({"recipe":"...","channels":1,"format":"pcm24"})` uses the
normal parser and shared layer/routing admission checks, opening scoped
WAV/FLAC headers. It writes no output, reads no sample payload, and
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
a request that uses it. Independent renders and analysis share at most
two active slots per process. Asset inspection and recipe preflight have a
separate slot. Named WAV writes keep their relative order. Output
inventory, other artifact reads and library writes form a barrier. Bounded
library lists, pattern pages and text-only reads use the metadata lane, as
do indexed archive metadata reads. They can reply while a render is active
without overtaking earlier writes on the same connection. Adjacent disjoint
pattern edits can overlap without letting renders or metadata cross that block.
The host must separately limit concurrent Nora processes; the per-process
queue is not a machine-wide limit.

In eight paired local Linux trials with 16 pending metadata reads and two
six-second renders on one server, 95th-percentile read latency moved from
132 to 29 ms. The WAVs and reply bytes matched, but the complete median round
took 104 ms instead of 78 ms, and median server peak memory rose from about
3.0 to 3.4 MiB. This measures responsiveness for one generated workload, not
an overall throughput improvement or a hosted performance promise.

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
before publication. Active analysis checks cancellation between blocks
and returns no result if cancellation wins. A late cancel does not touch
published files. Other
exclusive operations can be canceled while queued; once active, they retain
their current write semantics. Unknown and repeated notifications do
nothing. Closing stdin drains accepted work, so send cancellations first.
