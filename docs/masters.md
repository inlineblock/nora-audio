# WAV masters

The CLI and MCP accept mono or stereo PCM16, packed PCM24 and IEEE Float32 RIFF WAV
at 8–96 kHz. This includes classic WAV tags and WAVE_FORMAT_EXTENSIBLE with
matching valid/container bit depths and mono/front stereo layout. It does not
accept 24-bit samples inside 32-bit integer containers, Float64, compressed
WAV, multichannel, or RF64.

```sh
nora inspect close-mic.wav
nora eval tackle.nora --out tackle-preview.wav
nora eval tackle.nora --out tackle-game.wav --channels 1
nora eval tackle.nora --out tackle-master.wav --format pcm24
nora eval tackle.nora --out tackle-headroom.wav --format float32 --channels 1
python3 tools/test_masters.py --nora bazel-bin/nora --ffmpeg /path/to/ffmpeg
```

- **PCM24** exports signed packed samples with one final round/clip. It
  preserves PCM24 through a unity mix and preserves its sub-PCM16 information
  through the timeline and band-limited conversion.
- **Float32** exports a WAV fact frame count and no clipping to
  ±1. Artistic/effect gain over full scale remains in that master. Non-finite
  input and individual Float32 inputs outside ±8 (18.06 dB of headroom) are
  rejected rather than silently altered. If a render exceeds that input
  limit, lower its level before reimporting it.
- **PCM16** remains the default. It is a final interchange encoding, not
  an intermediate storage or gain stage.

All formats share the signed Q20 mixer. The normalized internal step is
2⁻³⁵ (−210.7 dBFS), enough to represent every PCM24 code exactly. Float32 at
ordinary levels is represented exactly on import; low-amplitude inputs can
round to that grid, signed zero and subnormals become zero, and no codec can
restore that lost data. Resampling uses bounded Q20 coefficients, a signed
Q40 product sum for wide input, and returns Q20 before gain and effects. No
claim is made that filtered or effect-processed values are lossless.

For wide formats, the JSON peak `peak_q20_pcm` is an integer in the common
Q20 PCM16-unit scale (divide by 34,359,738,368 for normalized amplitude).
`over_full_scale_samples` counts magnitudes strictly greater than normalized
1.0. On a PCM24 render, `clipped_samples` counts actual saturations to the
output code rails. On a Float32 render it stays zero. PCM16 keeps its existing
interchange statistics.

Exports default to stereo. Choose `--channels 1` in CLI or `"channels":1`
in MCP to write a true one-channel WAV in any of the three formats. This
option does not change the authored graph, pan law, effects, sample clock,
or cue ranges. It averages left and right at the Q20 output boundary, before
final quantization. A centered mono source stays at unity, one-sided signals
lose 6 dB, and exact opposite phases cancel. There is no intermediate
PCM conversion, normalization, or automatic phase adjustment. Export peaks
and clipping counts describe the selected final channel layout.

**MCP** `nora_eval`, `nora_batch` and `nora_sweep` accept
`"format":"pcm24"` or `"format":"float32"`; omitting it exports PCM16.
They use the same encoder as CLI. The immutable output is directly readable
with its returned handle. Encoded and resident-memory preflight runs before
PCM24/Float32 expands to Q20. `decoded_bytes` reports actual cached payload:
two bytes per PCM16 sample, eight per wide sample.

Wide analysis uses the source before any listening conversion. Q20 peaks and
waveform pairs are decimal strings for exact handling, normalized RMS/DC and
true-peak/LUFS are numeric, and legal Float32 values beyond ±1 are counted
separately from PCM24 rail hits. Scoped analysis/preview can passively read
rendered Float32 levels above ±8, up to the graph's conservative accumulator
envelope. Rendering a Float32 source asset still enforces the ±8 input limit.

Audition responses use PCM16 derivatives, not alternate masters.
`audition_shift`, when present, is the number of bits of common headroom
attenuation (divide by 2^shift) before PCM16 quantization. Both sides of a
comparison use the same allowance to preserve their level difference; optional
RMS matching is applied separately on the audition. Neither step changes the
source/master or its measurements. File auditions contain up to four seconds
per clip; inline playback retains its smaller transport cap.
