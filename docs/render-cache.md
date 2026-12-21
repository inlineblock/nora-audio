# Bounded source reuse

One `cli::RenderSession` binds one authorized loader to one MCP request.
The first successful read of an exact asset basename becomes its immutable PCM
snapshot. Layers and variations borrow it; trims, fades, gain and timing are
still applied separately. The loader itself remains responsible for basename,
symlink, regular-file and cumulative input checks. Different names, even hard
links to identical bytes, are checked and charged separately.

Create the session **once per request**, never once per server. Call
`session.render(&recipe)` for each take and export/drop its output before
starting the next. Counters `decoded_count()`, `decoded_bytes()` and
`cache_hits()` describe source decoding only. A failed take consumes its
attempted work; subsequent takes may still use successful loads. Discard
the session at request end. A new request reopens each asset, so edits
and removal take effect immediately.
There is no shared writable cache, disk copy or filename-based trust between
requests, workspaces or processes.

## Sample-rate conversion

An MCP session reuses two kinds of work without changing the tool response:

- Up to two filter banks keyed by input and output rates, evicting the oldest
  first. Each has at most 257 × 411 signed 64-bit coefficients.
- Up to 32 windows sharing 524,288 stereo frames (8 MiB of Q20 payload).
  Each key is a stable source slot, exact source start and length, and output
  rate. The first play captures unclipped samples directly from the FIR.
  Gain, pan, placement, fades and loop seams are applied on every play.

Long or excess windows stream through the filter instead. Equal rates bypass
conversion. Single-play, single-layer `nora_eval` renders don't retain frames.
The trusted file CLI stays streaming: its decoded-source slots can move.
Preflight charges full work even for cache hits.

## Bounds

- At most 32 takes, 128 distinct source names and 48 MiB of decoded PCM16 per
  session, independently of MCP's 16 MiB/file and 48 MiB cumulative read caps.
- At most 64 million frame visits: each output frame plus every layer frame,
  counting every loop play and both sides of overlaps.
- At most two billion conservative FIR work units. Each converted play charges
  its output samples plus a 257-phase setup allowance, multiplied by an upper
  bound on filter length. No charge for equal rates. These are work units,
  not elapsed-time guarantees.
- Preflight before allocating each mix or running convolution. Retained PCM is
  only one part of peak memory: allow separately for decode buffers, the
  Q20 accumulator, exported PCM, server overhead and concurrent processes.
- Trusted CLI renders do not inherit MCP job limits. They retain up to 48 MiB
  of reusable sources between layers and evict at last use. Inputs larger
  than the remaining cache space are streamed through one layer at a time
  and may be reopened, so keep CLI inputs immutable during a render.

## Reproduction

    NORA=/path/to/nora python3 tools/test_cache.py --bench

This runs the ordinary stdio MCP server. After one warm-up per case it alternates
20 trials each, comparing one repeated name with 16 distinct hard links to the
same 48 kHz, 10-second stereo PCM16 fixture. It checks identical WAV hash and
statistics, then reports request-to-response latency including JSON, streaming
input, decode, DSP, WAV export and publication. It excludes process initialization,
playback and client-side file inspection. This isolates repeated-source reuse;
it is not a claim about distinct-source mixes or other engines.

    NORA=/path/to/nora python3 tools/test_conversion_cache.py --baseline /path/to/previous/nora

Without `--baseline`, this compares a batch against independent streaming CLI
renders. The optional benchmark alternates 12 warm pairs of stdio requests for
32 takes, first with the same 700 ms stereo window and varying gain, timing,
pan and fades, then with 32 distinct 10 ms trims. Both convert 44.1 to 48 kHz.
It checks all output bytes and peak/clip receipts outside the timed interval.
