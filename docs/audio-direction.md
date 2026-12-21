# Audio direction and MCP priorities

Nora is a headless audio authoring language and engine for agents, not a GUI
DAW, a TTS service, or a WAV-only toy. Real source recordings are the foundation
for credible Foley, crowds, and ambience. Keep source recordings unmodified,
with provenance, licensing, source hash and channel layout.

## Formats

- Author/render: sample-clock graph with wide internal headroom; PCM24 and
  float32 WAV masters after the initial PCM16 path.
- Lossless transfer: FLAC. PCM WAV is still valuable for exact interchange
  and export to a game engine.
- Compressed preview/delivery: MP3, AAC and Opus as supported by the recipient.
  Provide compact playable previews instead of embedding PCM bytes in JSON.
- Implement codecs in the Rust engine or explicitly separate an optional
  interchange boundary. No pretending an unimplemented codec is supported.
  Never silently replace the original with a lossy transcode.

## Small tool surface

The initial implementation is spec, inspect and eval. The target is five core
operations, with concise structured results and scoped assets:

1. **spec**: version and capabilities, reproducible recipe schema and examples.
2. **inspect**: metadata, source hash, channels, silence, rail hits, transients,
   peaks, RMS/crest factor; later true peak and gated loudness. Distinguish
   source rail hits from actual output clipping.
3. **render/eval**: deterministic recipe and seed, named marker or frame range,
   preview or full quality, new artifact ID and measurements. Return a
   playable clip or scoped artifact handle, not huge base64 audio.
4. **batch**: share source decoding and graph compilation across parameters,
   seeds, and output variants, return a stable manifest; render selected
   audition ranges instead of generating every full-length combination.
5. **compare**: sample-aligned A/B windows around the same marker, optional
   preview-only loudness matching, original production levels and differences.
   Metrics do not replace actual listening.

## Highest-leverage engine work

- Trim/source-in/out, event duration, exact timing, smooth loop crossfades.
- Resampling and pitch/time variation, deterministic shuffle/seeds.
- EQ and filtering, dynamics/limiter, named buses, ducking, transient shaping.
- Stereo balance distinct from equal-power mono panning; later distance,
  occlusion, impulse responses/reverb, spatial audio.
- Audio graph parsing/compilation once, bounded-block rendering, reuse decoded
  clips and filter coefficients, deterministic cache keys, measured opportunities for SIMD, and no
  per-sample allocation or JSON.
- Marker-aligned auditions must match slices of full renders: filter state,
  reverb tails and preroll are real requirements, not approximations.

## Game-engine integration

Bake locked score, voice and pregame timeline stems with sample-indexed cue
manifests; engine-owned crowd position, game-event contacts, cleats, whistles,
and skip-safe cue dispatch remain driven by actual gameplay. A recorded event
timeline can drive an offline review without launching the game. The game engine imports the selected assets and remains responsible for live playback.

