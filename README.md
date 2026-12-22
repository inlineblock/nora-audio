# Nora

An agent-first, headless audio studio for building, editing and rendering
repeatable sound and music projects. Nora’s native engine is written in Rust,
with builds for Linux x86-64 and Apple Silicon.

## Start here

- **Build current source:** [Linux x86-64 or Apple Silicon source build](docs/install.md).
  [Create and reopen Clock Study](docs/clock-study-quickstart.md), an original
  example with a playable master.
- **Open a complete musical example:** [Rainlight Crossing](examples/rainlight-crossing/README.md)
  is an original sample-free cue with an editable score and a portable project.
  Its documented native streaming render reproduces its embedded master.
- **Author with MCP:** [Start a session from scratch](docs/agent-quickstart.md).
  Preflight and render a saved recipe by name, materialize a rendered WAV by
  handle, and build a portable project. Use inline manifest text to avoid
  staging a new file; prefer the basename when the exact manifest is already
  saved, especially for a large archive.
- **Open a project:** [Self-host the MIT read-only viewer](studio/README.md), or
  [try the hosted demo](https://nora-studio.inlineblock.chatgpt.site/?demo=after-the-ferry).
  The standalone viewer opens local files without uploading them. It plays an
  embedded master when present, not a browser recreation of the native mix.
  The current Studio viewer does not parse typed rack bindings, the keyed gate
  or recorded-transition syntax; use the native CLI or MCP for those projects.
- **Security update:** Build the current source using the [install guide](docs/install.md).
  The [historical v0.1.0 Linux download](https://github.com/inlineblock/nora-audio/releases/tag/v0.1.0)
  predates file-access and MCP connection-lifecycle fixes and is not recommended.
  A checksum verifies the old download's integrity, not that it includes these fixes.

## What current source can do

- Compose with reusable note patterns, tempo maps, procedural voices and sample
  instruments with held sustains and pitch bends. [Build a held additive voice](docs/held-harmonic.md)
  or [shape a single note](docs/note-amplitude.md) without changing the other notes on its bus.
  [Build a two-operator FM patch](docs/held-fm.md) or
  [check the root of a recorded sample](docs/sample-root.md) before mapping its notes.
- [Place an already-recorded note transition](docs/recorded-transitions.md)
  by an explicit destination marker. This does not infer legato or join separate notes.
- Edit and reopen an indexed `.norie` project or share a `.norp` pack. Read notes
  and selected member credits without loading its audio. [Create and reopen an example project](docs/clock-study-quickstart.md) · [Format](docs/indexed-archives.md).
- [Morph a wavetable while a note holds](docs/wavetable.md). A shorter export keeps the same note clock.
- [Route post-rack sends](docs/sends.md) to a shared return without printing an intermediate file.
- [Edit selected notes without resending a whole pattern](docs/typed-note-crud.md) and
  [read a large instrument map by revision](docs/library.md#large-instruments).
- [Save a section's selected note take](docs/section-takes.md), while retaining
  its alternatives in the same editable project.
- [Carry exact retained credits](docs/indexed-archives.md#carry-source-credits-into-a-new-archive) into a new project.
- [Bring selected resources and their dependencies into an existing project](docs/indexed-archives.md#reuse-selected-resources-in-an-open-project).
- Render a full mix through bounded streamed MCP eval. Nora reads PCM16,
  PCM24 and float32 WAV plus native mono/stereo 16-/24-bit FLAC. Full renders,
  stems and audition outputs are WAV; Nora does not export FLAC, MP3 or AAC.
  [Input formats](docs/ingest.md) · [Run and cancel a render](docs/stream-eval.md).
- Measure [whole programmes or selected ranges](docs/mcp.md) without
  rendering them again. Integrated loudness is available at 44.1, 48 and
  96 kHz; true peak is available at 48 and 96 kHz. Long analyses are cancellable.
- Export [selected stem WAVs](docs/stem-export.md) from one unchanged song graph,
  including post-effect buses and live sidechains.
- Build guitar and room effects from the same rack used for render, audition and
  parameter sweeps. [Bind a different automation curve on each use](docs/rack-curve-bindings.md)
  or [key a gate from another bus](docs/noise-gate.md).
  [Drive](docs/drive.md) · [Chorus and flanger](docs/moddelay.md) · [Phaser](docs/phaser.md).

The source build scripts do not download or install toolchains. Apple Silicon
instructions produce a local executable, not a notarized Mac download.

## Performance and agent cost

[Compare Linux agent workflows](docs/linux-workflow-benchmark.md) for measured
JSONL traffic, latency and peak resident memory on pinned source cuts. Those
results are workload-specific; they do not imply every current operation is
faster than v0.1.0 or measure hosted service performance.

For one six-second, 580-note generated fixture on Linux source
[`5afe26a`](https://github.com/inlineblock/nora-audio/commit/5afe26ad4a7a2d940a2606a9522d3532674d54ea),
preflight plus render sent **245 request bytes by saved recipe name** versus
**54,915 bytes with the recipe inline**. Both returned 1,479 reply bytes and
the same WAV byte for byte. This compares an existing saved recipe to
resending its text; it excludes one-time discovery and is not a timing or
model-token measurement.

The historical v0.1.0 x86-64 Linux release rendered 128 distinct takes with the same PCM
per take across 1, 4, 16 and 64 parallel clients. With one client, typed sweeps
used **82% less MCP wire traffic** than separate calls (30,792 vs 174,904 UTF-8
bytes). At 16 clients, recipe batches finished in **69.45 ms median** with
**25.1 MiB peak aggregate RSS**; at 64, typed sweeps were 71.29 ms and 91.7 MiB.
This is local IPC on one machine, not model tokens or a service benchmark.
[Reproduce with generated audio and see the full table](bench/mcp-parallel.md).

![Measured Nora v0.1.0 time, MCP bytes, and peak aggregate resident memory at four concurrency levels](bench/results/linux/mcp-parallel-v0.1.0.svg)


The first matched Apple Silicon comparison passes the same audio fidelity gates.
Nora's compact CLI recipes use **70–78% fewer authored tokens** than equivalent
FFmpeg commands; one MCP batch uses **68% fewer request + response text tokens**
than 32 separate calls, with byte-identical PCM.

![Measured recipe tokens and batch MCP tokens](bench/results/figures/agent-token-cost.png)

![Matched portable elapsed-time comparison](bench/results/figures/matched-timing.png)

![Matched peak resident memory comparison](bench/results/figures/matched-memory.png)

The historical Rust projection also used **80–83% less peak process RAM** (2.84–3.22 MiB
versus 16.05–17.11 MiB); these are individual-process peaks, not total system or
parallel worker memory. On a separate 20-second, eight-bus portable render,
lazy allocation and last-use release reduced peak RSS from 139.73 to 66.41 MiB
(52.5%) with identical output and 8.2% lower median elapsed time. See the
[graph memory benchmark](docs/performance.md).

These timing and memory graphs describe the earlier Rust projection at the
measured source revision, not a fresh benchmark of this checkout. Token counts use `o200k_base` and exclude billing, full prompt
context and binary audio. See the [benchmark methods and raw results](bench/README.md).

On an independent **x86-64 Linux** cloud run, the exact source at `71745e7`
was built as a static portable projection and all 13 regression suites passed.
Across matched three-second workloads, median fresh-process time was 9.28–34.74 ms
versus FFmpeg's 155.05–190.31 ms, and repeated median peak process RAM
was 3.90–3.93 MiB versus 35.06–35.54 MiB. All audio quality gates passed.
The Linux RSS launcher isolates each child from the Python harness's inherited
memory high-water mark. [Raw Linux result](bench/results/linux/71745e7-x86_64.json).
This is a platform-specific historical measurement.

![Matched Linux elapsed-time and peak RAM comparison](bench/results/linux/71745e7-x86_64.svg)

An [independent Apple Metal experiment](bench/metal/README.md) compares CPU and GPU
with identical samples: short mixes stay on CPU, while long offline convolution
can benefit from Metal. These are separate Swift/Metal benchmarks, not measurements of the Nora runtime.

![M4 Max direct DSP CPU and Metal comparison](bench/metal/results/m4max-dsp.svg)

![M4 Max full-tail measured impulse response FFT comparison](bench/metal/results/m4max-york-tail.svg)

## Real production pilots

Two internal agent-assisted production trials used the Linux portable build on existing recorded ambience and impact audio. The trials drove true mono export, signed layer gain and typed effect/automation sweeps:

- Three 12-second crowd-cue variants: authoring requests fell from 16,011 to
  4,143 UTF-8 bytes (74% less), or 8,079 → 1,755 `o200k_base` request tokens (78% less);
  compact typed sweeps produced PCM identical to
  the equivalent expanded automation.
- A 59,520-frame mono impact reel at 48 kHz retained every source sample across
  PCM16, PCM24 and Float32, with stereo output unchanged relative to the prior
  build. A four-second mono PCM16 audition used half the audio payload of stereo.
- The same real two-take reel now renders in a single MCP call, including
  sample-exact take boundaries, cue positions and source attribution in a
  [compact manifest](docs/reels.md). The game-ready WAV is byte-identical.

These were offline production tasks using actual recordings, not final runtime playback, independent human review, or listening approval. The original production recordings are not included.

## Run a synthetic demo

Build current source or unpack the historical Linux x86-64 binary beside its matching v0.1.0 checkout. Then run this plain-recipe smoke test:

    ./nora selftest
    ./nora spec
    python3 examples/make_demo.py
    ./nora eval examples/demo.nora --out demo-v1.wav --channels 1

The executable needs no Python, FFmpeg, or Rust compiler at runtime. Python generates the demo input only. [Install, verify and build](docs/install.md).

The first slice reads real WAV recordings, arranges them on an exact sample clock,
balances stereo, applies gain and fades, sums into wide accumulators and emits a
deterministic stereo or mono PCM16 WAV plus machine-readable statistics. Inputs must match
the mix rate unless the layer ends in explicit `resample`, e.g.
`layer recordings/cleats-44100.wav 72000 950 -250 240 resample`. Start and fade
are in **mix-rate frames**. Native rate conversion uses a Blackman-windowed sinc
with integer sample/phase scheduling and Q20 weights. It keeps boundary samples
constant beyond each edge and preserves DC. Converted samples retain Q20
headroom through mixing; saturation occurs at final PCM16 export. Same-rate conversion is bit-exact and bypasses the
filter. The CLI and scoped MCP tools also read bounded mono/stereo 16/24-bit native FLAC directly into the same mixer. FLAC inspect and preflight read metadata without decoding, while rendering validates the full stream. [Input formats and limits](docs/ingest.md). No sample libraries are bundled. Run from the project directory with local recordings.
Outputs must be new files, so iteration cannot accidentally erase source recordings.
`clipped_samples` counts actual clipping for eval; `rail_hits` reports source PCM rail hits for inspect, not proof of clipping;
`peak_pcm` is pre-clipping for eval. `sum_squares` is post-clipping PCM energy.

## Direction

- Rust DSP, parsing, rendering, batch orchestration, analysis and MCP.
- Source-controlled, editable recipes and repeatable A/B runs.
- Recorded Foley, crowd, ambience and voices; procedural techniques augment reality,
  not replace it with synthetic noises.
- High-resolution mono and stereo mastering (PCM16/PCM24/Float32), signed layer
  gain, and measured reverb, delay and spatial processing through recipe buses.
- Benchmark same inputs, processing quality and exported format against a real
  audio pipeline, separately measuring cold start and steady-state work.

See [performance contract and first portable comparison](docs/performance.md),
[audio-team direction](docs/audio-direction.md), and [MCP contract](docs/mcp.md).


## Benchmarks and agent workflow

See [the reproducible comparison suite](bench/README.md),
[sample-clock editing](docs/timeline.md), and [render cache](docs/render-cache.md).
Nora's native Rust engine implements Q20 mixing, bandlimited source-rate
conversion, edits/loops/crossfades, reusable render sessions, immutable artifacts,
bounded sample-exact MCP audio previews and level-matched A/B plus batch
rendering. Scoped asset discovery, typed parameter sweeps, warm Q20 conversion
caching, and bounded waveform/LUFS/true-peak analysis are integrated. Stateful
EQ, automation, compression and sample-peak limiting are routed through named
tracks, buses and sidechains. Auditions can also produce exact standalone WAV
artifacts without including audio in the tool reply. CLI master export supports PCM24 and
Float32. MCP defaults to PCM16 and supports opt-in PCM24 and Float32 masters,
format-aware analysis, mono export, signed layer gain, compact typed bus-effect
sweeps and seekable four-second deferred WAV auditions. Inline preview
size remains capped. Measured convolution, fractional delay and spatial panning
are integrated into recipe buses with portable numerical tests.
Independent processes can render the same input recordings without
overwriting one another. The current build compiles the checked-in Rust source directly. Benchmark receipts identify the executables and source revisions actually measured.

See [MCP discovery and sweeps](docs/mcp-discovery-sweeps.md), [meters](docs/analysis.md),
[effect primitives](docs/effects.md), and [bus routing](docs/bus-graph.md).

See [WAV masters](docs/masters.md) and [acoustics](docs/acoustics.md).
