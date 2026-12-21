# Performance contract

Measure work per second and response latency, not only process startup. Compare
equivalent processing, durations, channel counts, sample rates, output formats
and quality. Keep cold start, warm process, actual render, export and audition
transfer separately. No performance claim based on a different-quality output.

## First optimization, 2026-12-20

The mixer stores two signed 32-bit accumulators per frame rather than two signed
64-bit accumulators (128 permitted layers at up to 4x gain cannot overflow).
This halves accumulator memory and bandwidth. The usual unfaded interior path
precomputes channel gain and avoids the per-sample fade arithmetic.
Same-rate PCM mixes remained bit-identical in this historical optimization.
The subsequent fidelity pass replaces this accumulator with Q20 i64 to
retain fractional precision and resampler headroom; rebenchmark it separately.

Portable compatibility experiment only: compiled identical Rattle source with
Rattle-only annotations stripped in a temporary Rust 1.80 harness, -O and
overflow checks enabled. Local laptop, 48 kHz, 30 seconds, 12 layers (six mono,
six stereo; deterministic synthetic test data), 6 interleaved runs per build,
warm OS file cache; external process invocation, decoding, mix and WAV export
all included. Median before 56.0 ms, after 49.5 ms (1.13x). All 12 emitted WAVs
and measurements were byte-identical, SHA-256
d6778f574c1a703d33480495d1694390d71a1903509e8c51ea49d1f36ef989a7.
This is not a native Rattle benchmark or a comparison against FFmpeg/SoX.

## Next benchmark matrix

- 10-second audition, 60-second 8-layer mix, and 100 deterministic variants.
- 48 kHz mono/stereo PCM, matched output PCM and no clipping.
- Compare native Nora with a matched FFmpeg/SoX baseline using real recorded
  material when available; measure cold, warm and p95 end-to-end response.
- Target at least 100x real time on basic mixing, not an unsupported claim of
  100x acceleration over an already optimized native mixer.
- Reuse decoded assets and compiled graphs across batch variants, process bounded
  blocks, avoid per-sample JSON and allocations, cache by content+recipe+seed.
- Require actual matched-level rendered audio for quality judgments.

## Integrated portable contract check

After merging the independent resampler and native MCP source, the temporary
Rust compatibility harness was rebuilt with optimization and overflow checks.
For this check only, Rattle annotations were stripped, finite arithmetic and
casts were mapped to Rust f64 operations, RefPath mapped to &Path, and the
Linux no-follow/nonblocking flags mapped to their macOS equivalents. The
repository at that historical checkpoint still kept its production source in Rattle.

All PCM/selftest assertions, MCP initialization/discovery/inspect/eval,
exact WAV readback, overwrite protection, symlink and traversal rejection,
framing limits, and six independent resampler parity cases passed. Tone
gain was within 0.01 dB of the input RMS and the specified 33kHz alias test
was below the measurement floor at 96→48kHz. This is a portable logical
verification, not a supported native Rattle compile, Linux security audit,
or native-speed certificate.


## Foundation integration, 2026-12-20

Portable projection: an overflow-checked optimized Rust compatibility build
of the combined Rattle source passed selftest, SRC, exact crop/loop/crossfade,
fractional-mix and SRC-headroom witnesses, scoped MCP audio, 12 concurrent
publishes, 32-variant batch and cache/IO guard tests. The step response reached
40,437 PCM units internally and half gain yielded 20,218 without clipping.
Direct Rattle compilation was not tested for that historical receipt.

Matched warm MCP benchmark (seven alternating pairs, Mac, 32 × 1.5 s
48 kHz stereo previews trimmed from one 60 s recording):
- Batched: 32.37 ms median, 5,730 stdout bytes including initialization.
- Serial eval: 154.57 ms median, 24,585 stdout bytes including initialization.
- 4.78x lower median wall time and 77% fewer response bytes, with all 32 WAV
  hashes identical in every pair.

Per-request repeated-input cache benchmark (20 alternating trials, 16 × 10 s
48 kHz stereo layers, same input inode and content): 14.58 ms median vs 22.85 ms
when separately addressed, 36% lower; p95 15.92 vs 23.97 ms. Paths in different
authorized sessions do not share cache entries.

These measurements are not native Rattle speed comparisons or model-token
billing. [Reproducible comparison harness](../bench/README.md) defines
quality-equivalent FFmpeg and SoX workflows, cold/warm, RSS, parallel scaling,
tool/command counts, authored UTF-8 sizes, and optional tokenizer counts.


## Graph accumulator lifetime

In MCP, decoded sources and cue/loop bounds are still checked before DSP.
An authored layer is mixed only when its bus is processed. Q20 routes remain
exact, and effect order and sidechain taps are unchanged. A bus releases its
buffer after its last destination or key use. When there are no sidechain
readers, the first child can transfer its buffer to an empty destination
without allocating another full-width accumulator or summing against zeros.

```sh
python3 tools/bench_render_rss.py /path/to/baseline/nora /path/to/candidate/nora --pairs 13
```

Apple Silicon macOS, optimized Rust projections of Rattle source with overflow
checks, against `0f66a5e`. Thirteen alternating fresh-child timing pairs per
workload with a warmed disk cache. Timings include process startup, stdio MCP,
render, WAV export and process exit; artifact verification is outside the
timed interval. Peak RSS is the maximum kernel-reported child high-water
mark across those runs, not a sample of the parent service's memory.

| 48 kHz stereo workload | Median before → after | Peak RSS before → after |
| --- | ---: | ---: |
| One 60s layer, no buses | 33.57 → 33.23 ms | 69.91 → 69.97 MiB |
| 20s, eight populated buses, filters and one shared sidechain key | 89.44 → 82.13 ms | 139.73 → 66.41 MiB |
| 32 takes, 60s aggregate, reused converted window | 48.63 → 49.53 ms | 27.62 → 27.69 MiB |
| 32 short edits, three buses and fresh trims | 21.21 → 20.90 ms | 27.03 → 26.84 MiB |

All WAV hashes, peak measurements and clip counts matched. On this graph,
peak RSS fell 52.5% and median latency fell 8.2%. Small shifts in the controls
are not claimed as improvements. Native Rattle performance remains unmeasured.
