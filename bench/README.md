# Nora benchmark

For the released v0.1.0 Linux executable, see [the MCP parallel run](mcp-parallel.md)
with 128 matched synthetic renders, 1/4/16/64 workers, exact JSON traffic, and
sampled aggregate RSS. The [Paper Steps generator](../examples/make_paper_steps.py)
creates a runnable example without downloading audio.

See [the Apple Metal architecture experiment](metal/README.md) for matched
CPU/GPU benchmarks, raw timing data, and full-tail convolution quality checks.

Run from a Nora checkout with Python 3.10+ on Linux or macOS. The benchmark
uses command-line programs installed on the current machine and does not
download tools, publish recordings, or use model APIs. On Linux, it compiles
a tiny C launch helper in the temporary benchmark directory; use an installed
`cc` or set `CC`. This is benchmark tooling, not part of Nora.

```sh
python3 bench/compare.py --portable ./nora --json nora-bench.json
python3 bench/compare.py --table-from nora-bench.json
# Optional: use the first 2 seconds of your private 48 kHz PCM16 stereo clip.
python3 bench/compare.py --portable ./nora --recording /path/to/recording.wav
```

The generated fixtures are deterministic, include no licensed content, and
are removed with all outputs. Reports contain sample hashes and parameters,
not waveform bytes or recording paths. Tune `--seconds`, `--variants`,
`--workers` and `--repeats` within the documented CLI caps.

| Workload | Same work on every engine | Correctness gate |
| --- | --- | --- |
| Mix | Two stereo sources at exact sample offsets and half gain | Same sample rate/length, ≤1 PCM LSB versus integer oracle |
| Trim + mix | Source-frame crop, sample-clock placement, gain, tail padding | Same sample rate/length, ≤1 PCM LSB versus integer oracle |
| Resample | 96→48 kHz, 1 kHz left and 33 kHz right | 1 kHz ±0.1 dB, alias below −60 dB, exact length |
| Variants | Independent shifts, trims and gains of the same sources | All variants pass; hashes stable when changing worker count |

Nora uses its own band-limited bank. FFmpeg probes single-threaded SoXR
(precision 28); when unavailable it probes high-quality SWR (96-tap filter,
phase shift 10, cutoff 0.94). The report records the actual backend and filter.
Set `--ffmpeg-resampler swr` to exercise this path yourself. If neither backend
works, only that FFmpeg workload is skipped. SoX uses single-threaded
`rate -v`. These kernels differ, so
resampling is gated by fidelity/timing, not equal PCM hashes. Report versions
and settings rather than claiming algorithm parity. SoX's trim/mix uses
32-bit intermediate files and multiple CLI calls; their cost is part of this
CLI workflow, not an assertion about libSoX performance.

**Component costs.** Startup is a separate trivial-version measurement;
first render and repeated CLI renders all start fresh processes, while
later invocations may benefit from the OS cache. These are not system-cold
I/O runs, and subtracting startup is not a pure DSP measurement. Nora's
persistent MCP session provides actual warm render round trips, including
reporting and file export. FFmpeg/SoX do not have a comparable persistent
MCP path in this harness. Nora also renders 32 identical one-second takes
with 32 individual calls and with one batch, in both orders in the same warm
session. The benchmark checks all PCM hashes and records the cache counters.
Variant throughput measures full serial and
parallel batch wall time. RSS is peak **individual** process or one MCP
session, not a fabricated aggregate concurrency peak. On Linux, a child
launched directly from Python can inherit Python's resident high-water mark
across exec. The helper forks from a fresh minimal image, takes the audio
process's own `wait4` high-water mark and writes this separately from its
stdout/stderr; the comparable wall time includes launching the helper, and
the report records the RSS method. Old Linux reports without the helper
must not be used for memory comparisons. On macOS the existing direct
`wait4` path converts its reported bytes to KiB. These are timings of the named optimized executable on one host, not general speedup claims or a direct Rattle compiler comparison. Never report a comparison that fails the quality gates.

**Agent cost.** Request size includes the actual recipe plus command text
for Nora CLI, the actual shell command text for FFmpeg/SoX, and wire JSON for
MCP. MCP initialization and discovery schema are recorded separately from
per-job messages. Machine outputs (audio) are counted separately. To express
a task through a shell tool, all subprocess steps shown must be performed;
one tool call may still wrap several commands. Only actual MCP call count
and shell subprocess count are observable here, not historical model calls,
billing, system prompts, or terminal-wrapper overhead. With `--count-tokens`, installed
`tiktoken` adds `o200k_base` counts (it may fetch its encoding table). The
default reports characters/UTF-8 bytes, not tokens. Authored comparisons
for uninstalled tools are clearly separate from measured requests. Render and batch calls return receipts, not inline audio. The benchmark
auditions one exact 200 ms window and records response text, base64 wire
bytes, and decoded WAV bytes separately. This makes the cost of auditioning
visible without counting WAV payload as text or inventing a model-token
cost for binary audio.

## Measured example (Apple Silicon, 2026-12-20)

[Machine-readable result](results/portable-macos-2026-12-20.json) from
1-second synthetic fixtures, 3 fresh-process repetitions, 8 variants/4 workers,
using FFmpeg SWR and an optimized, overflow-checked portable source projection
of Nora at `a0fdf2a`. The native Rattle executable and SoX were not available.
All reported PCM and resampling fidelity gates passed.

| Matched workload | FFmpeg authored tokens | Nora CLI authored tokens | Reduction | FFmpeg median | Portable median |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mix | 189 | 42 | 78% | 28.90 ms | 4.20 ms |
| Trim + mix | 190 | 57 | 70% | 28.39 ms | 4.12 ms |
| 96→48 kHz | 148 | 33 | 78% | 34.30 ms | 8.84 ms |

For 32 identical takes, one persistent MCP batch reduced request plus
response-text tokens from 11,214 to 3,602 (68%, first ordering), with identical
PCM outputs. The second ordering independently produced 11,242 versus 3,579
tokens. Audio itself is excluded from text counts. These counts use
`o200k_base`, not billing or complete agent context. Portable timings do
not establish native Rattle speed.

### Rebuild the charts

With Matplotlib and NumPy installed:

```sh
python3 bench/plot.py bench/results/portable-macos-2026-12-20.json --output bench/results/figures
```

![Agent token costs](results/figures/agent-token-cost.png)

![Matched portable timings](results/figures/matched-timing.png)

![Matched peak resident memory](results/figures/matched-memory.png)

Memory chart takes the maximum measured individual-process RSS across the first
and three repeat processes for each workload. It does not estimate sum of memory
across workers or GPU allocations.
