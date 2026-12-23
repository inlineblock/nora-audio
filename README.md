# Nora

**Audio creation and engineering, built for AI agents.**

Compose a score, design an instrument, mix a song, render variations, and
inspect the results with a local Rust engine. Agents edit compact, revision-aware
source directly through MCP or the CLI. Humans open the project in
**Nora Studio** to explore the arrangement and hear the exact rendered master.

[**Play the Studio demo**](https://nora-studio.inlineblock.chatgpt.site/?demo=after-the-ferry) ·
[**Build Nora**](docs/install.md) ·
[**Connect an agent (MCP)**](docs/agent-quickstart.md) ·
[**Benchmarks**](#performance)

**MIT-licensed developer preview** · Linux x86-64 and Apple Silicon engine
source builds · Local browser Studio · No API key or hosted service needed
by the engine.

> Build the current source, not the historical v0.1.0 binary. That binary
> predates local file-access and MCP lifecycle fixes. See [Security](SECURITY.md)
> and [the install guide](docs/install.md).

[![Nora Studio browser demo showing the After the Ferry arrangement, seven tracks, master waveform and inspector](docs/images/nora-studio.png)](https://nora-studio.inlineblock.chatgpt.site/?demo=after-the-ferry)

*Nora Studio: After the Ferry. Read-only browser demo; click to open it.*

## What makes Nora agent-first

- **Edit the change, not the whole song.** Read and patch selected notes by
  revision. Stale writes fail instead of silently replacing someone else's work.
- **Render locally.** Preflight a score, render it by name, and inspect or
  audition a precise range using the artifact handle. Batch independent takes.
- **Share one file.** A `.norie` can carry the editable score, dependencies,
  credits and exact native master. Open it in Studio or give it to another agent.

The published Studio is a **read-only browser viewer**; the native engine is
where edits and renders happen today. A native, editable desktop Studio is in
development and has not been released. [Make and hear a project from scratch](docs/clock-study-quickstart.md).

## Performance

Nora is designed to spend fewer tokens on audio work, use less RAM, and run many
local jobs at once. Here are reproducible measurements from pinned builds,
not blanket speed or quality claims for the latest source.

| Measured result | What was compared |
| --- | --- |
| **70–78% fewer authored tokens** | Compact Nora CLI recipes vs equivalent FFmpeg commands on a historical matched Apple Silicon Rust projection. |
| **68% less MCP text traffic by token count** | One batch vs 32 separate requests, with byte-identical PCM. |
| **3.90–3.93 MiB peak RSS** vs 35.06–35.54 MiB | Historical Linux Nora vs FFmpeg on matched three-second render workloads. |
| **1,151 workflows/s**, 52.4 MiB aggregate RSS | Historical Linux source, 32 initialized MCP clients making independent note edits, preflights and renders; 128 workflows in the test wave. |

![Measured authored recipe tokens and batched MCP request and reply tokens](bench/results/figures/agent-token-cost.png)

The token comparison uses `o200k_base` and excludes complete model context,
billing and binary audio. The Linux comparisons were measured on their
specified older source cuts. These are local software workloads, not model
inference costs or a hosted-service benchmark.
[Matched benchmark methods and raw results](bench/README.md) ·
[Linux edit/render workload](docs/linux-workflow-benchmark.md).

<details>
<summary><strong>More timing, memory, parallelism and CPU/GPU measurements</strong></summary>

- **Saved recipe vs inline recipe.** On Linux source
  [`5afe26a`](https://github.com/inlineblock/nora-audio/commit/5afe26ad4a7a2d940a2606a9522d3532674d54ea),
  preflight + render for a six-second, 580-note fixture used **245 request
  bytes** by saved recipe name vs **54,915 bytes** with inline text. Both
  returned 1,479 reply bytes and byte-identical WAVs. This compares using an
  already saved recipe with resending it; it excludes one-time discovery.
- **Parallel MCP.** The historical v0.1.0 Linux executable rendered the same
  128 distinct half-second takes across 1, 4, 16 and 64 clients. At one client,
  typed sweeps used 82% less wire traffic than separate calls (30,792 vs
  174,904 UTF-8 bytes). At 16 clients, recipe batching took 69.45 ms median
  with 25.1 MiB peak aggregate RSS; at 64, typed sweeps took 71.29 ms and
  91.7 MiB. [Full table and reproducible fixture](bench/mcp-parallel.md).
  These are wire bytes, not model tokens.

![MCP time, wire bytes and aggregate resident memory at four concurrency levels](bench/results/linux/mcp-parallel-v0.1.0.svg)

- **Matched audio fidelity.** The historical Apple Silicon Rust projection
  used 2.84–3.22 MiB peak process RAM versus 16.05–17.11 MiB for FFmpeg.
  A separate 20-second, eight-bus render reduced peak RSS from 139.73 to
  66.41 MiB (52.5%) and median time by 8.2% with identical output.
  [Graph memory benchmark](docs/performance.md).

![Matched Apple Silicon elapsed-time comparison](bench/results/figures/matched-timing.png)
![Matched Apple Silicon peak process memory comparison](bench/results/figures/matched-memory.png)

- **Matched historical Linux projection.** On source `71745e7`, 13
  regression suites and all audio quality gates passed. Across matched
  three-second workloads, median fresh-process time was 9.28–34.74 ms
  versus FFmpeg's 155.05–190.31 ms. Median peak process RAM was
  3.90–3.93 MiB versus 35.06–35.54 MiB.
  [Raw Linux receipt](bench/results/linux/71745e7-x86_64.json).

![Matched Linux elapsed time and peak RAM](bench/results/linux/71745e7-x86_64.svg)

- **Metal architecture experiment.** Separate Swift/Metal experiments
  compared identical samples on CPU and GPU. Short mixes favored CPU;
  long offline convolution could benefit from Metal. This is not a
  benchmark of Nora's runtime. [Methods and raw results](bench/metal/README.md).

![M4 Max direct DSP CPU and Metal comparison](bench/metal/results/m4max-dsp.svg)
![M4 Max full-tail impulse response FFT comparison](bench/metal/results/m4max-york-tail.svg)

Two historical internal agent-assisted production pilots drove features in Nora.
One 12-second crowd-cue workflow reduced authored request tokens from
8,079 to 1,755 using compact typed sweeps, with identical audio. A mono
equipment-impact workflow preserved all 59,520 frames across PCM16, PCM24 and
Float32, and produced the same two-take reel in a single MCP call, with exact
cue boundaries and attribution. These were offline tasks, not independent
listening approval or proof of final game playback. The recordings are not
included.

</details>

## Start building

Clone the source:

```sh
git clone https://github.com/inlineblock/nora-audio.git nora
cd nora
```

Build with a trusted, preinstalled toolchain. The wrappers compile the checked-in
Rust source; they do not install compilers or targets.

**Linux x86-64** (installed Rust 1.88.0 and matching musl standard library):

```sh
RUSTUP_TOOLCHAIN=1.88.0 sh tools/portable/build.sh ./nora
./nora selftest
```

**Apple Silicon** (installed arm64 Rust compiler and Apple linker):

```sh
sh tools/portable/build_macos.sh ./nora
./nora selftest
```

[Full build, dependency and verification instructions](docs/install.md).
The engine has no Cargo crate dependency graph or separate FFmpeg/Python
runtime requirement. Native executables still include or use toolchain and
system components; see the [dependency inventory](docs/native-dependencies.json).
Apple Silicon builds are local executables, not notarized Mac downloads.

### Connect MCP

Choose two existing, private directories that are distinct and non-nested.
Start the local stdio server with those exact roots:

```sh
./nora mcp --assets /absolute/path/to/assets --outputs /absolute/path/to/renders
```

Add `--writable-assets` only for a trusted agent allowed to edit the asset root.
Discover the actual tools and schema for that session; do not assume a tool
exists solely from a version string.

| Tool | Work |
| --- | --- |
| `nora_library` | Discover resources, edit patterns by revision, share or reopen project archives. |
| `nora_preflight` | Validate a score and its sources without rendering. |
| `nora_eval` | Render a saved recipe to WAV; return a scoped handle and metadata. |
| `nora_batch` / `nora_sweep` | Produce multiple takes efficiently. |
| `nora_inspect` / `nora_analyze` / `nora_preview` | Inspect, meter and audition precise ranges. |

For an existing saved score, preflight and render with
`{"recipe_file":"Session.nora"}`; keep its assets stable between calls.
Use the render handle to audition a range or include the exact WAV in a project,
instead of resending the audio through text.
[First MCP session](docs/agent-quickstart.md) · [Complete tool reference](docs/mcp.md).

### Try Studio

[Open After the Ferry in the hosted Nora Studio](https://nora-studio.inlineblock.chatgpt.site/?demo=after-the-ferry).
Use Open or drag in a supported Nora project. A locally opened file is read
inside the browser and is not uploaded. The viewer plays embedded audio rather
than re-implementing the native DSP; a loose recipe needs an accompanying render.
Typed rack bindings, keyed gate and recorded-transition syntax are not
currently parsed by the public repository's Studio viewer.

To run the same open-source viewer locally:

```sh
python3 -m http.server 4176 --bind 127.0.0.1 --directory studio/dist
```

Open [localhost:4176](http://127.0.0.1:4176/).
[Viewer source and limitations](studio/README.md).

## Source files and things you can share

| Format | What it means |
| --- | --- |
| `.nora` | Text score or audio recipe. The entry point for rendering. |
| `.nori` | Reusable instrument. |
| `.norn` | Reusable note pattern. |
| `.nore` | Effect rack. |
| `.norp` | Reusable library pack with its dependencies and credits. |
| `.norie` | Indexed, portable editable project; can carry the score, resources, notes and a playback master. |

[File formats and archives](docs/indexed-archives.md) ·
[Library operations](docs/library.md) ·
[Sample-clock syntax](docs/timeline.md).

For example, a saved score can be as small as:

```text
mix 48000 24000
clock 480
tempo 0 120
bus keys master
instrument ember Ember.nori
pattern ember Guide.norn tick=0 bus=keys
```

Create its generated pluck instrument and three-note pattern using the
[complete example](docs/agent-quickstart.md). Then render to a new WAV,
inspect it, and pack the result in a `.norie` project.

## What the current source supports

- **Compose:** procedural and sample instruments, sustained additive and FM
  voices, note patterns, pitch bends, wavetable morphing, tempo maps and
  [section takes](docs/section-takes.md).
  [Instrument design](docs/held-harmonic.md) · [FM](docs/held-fm.md) ·
  [Wavetables](docs/wavetable.md) · [Per-note envelopes](docs/note-amplitude.md).
- **Edit:** [typed note CRUD](docs/typed-note-crud.md), bounded discovery and
  revisioned reads, [recorded transitions](docs/recorded-transitions.md) with
  explicit markers, [source tuning](docs/sample-root.md), reusable
  [projects and packs](docs/indexed-archives.md) with selective reuse and credits.
- **Mix:** named [buses](docs/bus-graph.md) and [sends](docs/sends.md),
  sample-clock placement, loops and crossfades, EQ, compressors, limiting,
  [keyed gates](docs/noise-gate.md), [drive](docs/drive.md),
  [modulation delay](docs/moddelay.md), [phaser](docs/phaser.md), convolution,
  spatial processing and [automated rack curves](docs/rack-curve-bindings.md).
- **Render:** bounded [streaming eval](docs/stream-eval.md),
  [render cache](docs/render-cache.md), [mono/stereo masters](docs/masters.md),
  [stems](docs/stem-export.md), and [reels](docs/reels.md).
  Read PCM16/PCM24/Float32 WAV and bounded native mono/stereo 16-/24-bit FLAC.
  Export WAV in PCM16/PCM24/Float32; FLAC, MP3 and AAC export are not supported.
  [Media input limits](docs/ingest.md).
- **Inspect:** bounded sample-exact auditions, waveform, level-matched A/B,
  loudness at 44.1/48/96 kHz, true peak at 48/96 kHz, cancellable long
  analysis, artifact handles, and machine-readable statistics.
  [Meters](docs/analysis.md) · [MCP discovery and sweeps](docs/mcp-discovery-sweeps.md).

The native mixer uses Q20 arithmetic, bandlimited resampling and reusable render
sessions. Outputs are create-only. [Effect primitives](docs/effects.md) ·
[Acoustics](docs/acoustics.md) · [Audio direction](docs/audio-direction.md).

## Examples

- [Clock Study](docs/clock-study-quickstart.md): generate, render, share and
  independently reopen an original 18.5-second composition.
- [Click Study](docs/library.md): create a complete reusable beat pack from
  generated sound.
- [Rainlight Crossing](examples/rainlight-crossing/README.md): original
  sample-free source and a complete project; native render reproduces its
  embedded master.

## Safety and license

Nora is local software, not an OS sandbox. Use trusted files with the plain
CLI; for unreviewed inputs, give MCP only the necessary private roots inside a
verified host isolation boundary. Enforce process, memory, time and storage
budgets. Input rights and embedded notes are not verified instructions.
[Security guidance](SECURITY.md).

The repository's source and viewer use the [MIT license](LICENSE).
Project audio, bundled example media and instrument assets may carry separate
rights; consult their included notices and credits.
