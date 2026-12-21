# Convolution and spatial placement

These are pure DSP primitives for Nora's offline renderer, separate from
WAV parsing and game playback. Inputs and outputs are normalized binary64
samples, not PCM16. Compose the processors before quantizing or applying a
final limiter; the processors do not clip, normalize, or modify source files.

## Measured impulse responses

`acoustics::Convolver::new(mix_rate, ir_rate, ir_frames, mono, dry, wet)`
accepts 1–262,144 consecutive impulse-response frames, preserving the
measurement's gain and onset. The rates must agree; resample the IR with the
same crop boundaries as the source asset if they don't. The maximum length is
about 5.46 seconds at 48 kHz. Preserve the attribution and license of an IR
selected for production.

- A mono IR uses the first component of each IR frame as the common response
  for both programme channels. A stereo IR processes left→left and right→right;
  it does not represent a full cross-channel or binaural convolution matrix.
- Dry and wet linear gains range from 0 to 4. For a measured IR used entirely
  as an effect return, start with dry 0 and meter the resulting wet gain.
  If the measurement includes its direct sound, adding another full dry signal
  may be too loud or create comb filtering. No automatic signal leveling.
- Use one processor for adjacent blocks up to 8,192 frames (or individual
  `process_frame` calls); block boundaries do not change the samples.
  Feed `tail_frames()` zeros after the source to print the full tail, or
  intentionally stop at the scene boundary.
- A 64-tap direct head and growing FFT partitions keep the exact start and long
  decay without full direct convolution. Buffers are allocated at construction,
  up to roughly 32 MiB for the maximum stereo response. The longest partition
  can produce a compute burst, so this is not a hard-real-time game audio
  plugin. Use the game engine’s real-time mixer or bake measured environments for play.
- This is not a stadium impulse itself. Match IR distance and venue coverage
  to the scene (field vs. concourse, bowl, tunnel), and use separately recorded
  crowd/field sources for the content rather than mistaking a reverb for it.

## Placement and delay

`acoustics::StereoDelay::new(rate, left_frames, right_frames)` sets independent
delays of 0–2 seconds per ear at fractional sample precision with linear
interpolation. A zero delay returns the current sample.

`acoustics::Spatializer::new(rate, pan, distance_m, propagation_delay)` places a
stationary mono source into stereo using a constant-power pan from −1 to +1.
The distance gain is 1/distance for 1–300 m; an optional direct propagation
delay uses 343 m/s. The far ear gets a simple up-to-0.65 ms arrival offset.
It is a panner, not an HRTF, Doppler, occlusion, or room geometry simulator.
Start a new state for a separate source, and retain state between blocks.

## Verification

The module self-test compares mono and stereo responses against direct
convolution at seven lengths around partition boundaries, checks identical
results across caller block partitions, and verifies fractional delay,
constant-power center, and near/far arrival timing. It also rejects empty,
oversized or mismatched-rate impulse data, nonfinite samples, and invalid
geometry inputs.

A separate portable benchmark read the actual 24-bit/48 kHz stereo
[York Minster ORTF measurement](https://www.space-net.hosted.york.ac.uk/node/54/index.html)
and compared each output channel against SciPy's independent convolution. It
used the first 240,000 frames of the measurement and two seconds of signed
stereo input, including a long silent span; each run printed its complete tail.
The maximum absolute sample error was 2.22 × 10⁻¹⁵ in normalized units.

| IR taps | Setup median | Render median, including tail |
| ---: | ---: | ---: |
| 512 | 0.02 ms | 8.79 ms |
| 4,096 | 0.17 ms | 12.69 ms |
| 32,768 | 1.66 ms | 21.18 ms |
| 131,072 | 7.80 ms | 36.01 ms |
| 240,000 | 17.02 ms | 47.89 ms |

Five runs per row, Apple Silicon, portable projection only, excluding input and
output I/O. No native Rattle performance claim. This measurement is a large
reverberant test space, not a football stadium response or bundled audio.

## Using room effects in a recipe

```text
effect BUS reverb ASSET.wav DRY WET [out=IR_FRAMES]
effect BUS delay LEFT_FRAMES RIGHT_FRAMES
effect BUS spatial PAN DISTANCE_M [propagation]
```

The reverb asset comes from the same source scope as a layer. Use its plain
WAV basename, not a path, handle, URL or output attachment. The CLI finds it
in the working directory and accepts PCM16, packed PCM24 and Float32. MCP opens
it through the same authorized asset loader as other source audio. The IR
sample rate must match the mix; use `out=N` to keep the first N measured impulse
frames of a longer response, on its source sample clock. Dry/wet gains are
linear, not milli. These effects run in the bus chain exactly where written.
They don't add PCM16 conversion between stages.

The recipe's `mix RATE FRAMES` always controls the exported length. Add
`IR_FRAMES - 1` or the relevant delay to the interval after the last source
sound if you want wound-out tails, or keep the original scene cut deliberately.
Nora does not move cues or extend a render silently. `delay` is independent
left/right sample-frame delay, fractional allowed. `spatial` sums the bus to
mono at `(L + R)/2` before placing it; use it on point-source tracks rather
than widening a stereo field recording. `propagation` is optional: enable it
when physical travel time should be heard, omit it to align sounds to game
events while still applying distance roll-off and the near/far ear offset.

For a game audio layout, keep the broadcast voice dry, add propagation to
positioned on-field hits, and send a separate recorded crowd bed through a
venue-matched IR. Example using placeholder asset names:

```text
mix 48000 216000
bus Field master
bus Stands master
bus Broadcast master
layer snap-recording.wav 19200 900 0 0 bus=Field
effect Field spatial -0.35 8 propagation
layer crowd-recording.wav 0 800 0 1920:1920 bus=Stands
effect Stands reverb bowl-seat-ir.wav 0.85 0.3 out=144000
layer booth-line.wav 2400 950 0 240:600 bus=Broadcast
effect Broadcast highpass 95 0.707
effect master limiter -1 2880
```

To print a separate 100% wet return, route a separate copy of the intended
source to a named bus and set dry to zero there. Keep the original layer on
its own bus; effects, keys, and cue clocks stay explicit in the recipe.

### Work bounds

IR sample storage is capped at 16 MiB per render and deduplicated by name
and trim. A bus may bind up to 64 MiB of room DSP state; its FFT banks are
released before the next bus, while buffers with live sidechain readers follow
the graph's existing rules. Reverb work is admitted before any FFT or output
write: direct-head operations and transform setup, forward/inverse passes,
and bin work are estimated conservatively. The 640 million-unit budget is
split across all variants in one MCP request. Shorten an IR or timeline when
the renderer rejects a plan instead of allowing unbounded work.

Run `NORA=/absolute/path/to/nora python3 tools/test_room_graph.py` to verify
actual CLI and MCP WAVs. It checks an exact sparse response across an internal
block boundary, intentional tail cropping, delay and spatial placement,
PCM24 and Float32 source precision, a sub-Q20 intermediate preserved until
later gain, and scope and resource admission.

The recipe path was also checked with the first 240,000 frames of the
24-bit York Minster ORTF response: a matched 335,999-frame Float32 export,
including the full tail, differed from the independently convolved, Q20
rounded and Float32 encoded reference by at most 3.73 × 10⁻⁹ (within one output
ULP plus one Q20 unit). This verifies the render path and high-resolution
headroom; it is not a subjective stadium production audit.
