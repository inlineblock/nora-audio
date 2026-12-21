# Tracks, buses, and sidechains

All timing is on the recipe's mix clock unless a layer selects source frames.
The built-in `master` is the rendered stereo output. Use a named bus as a
track (clips and effects) or a group (child buses and effects).

```text
mix 48000 240000
bus Commentary master
bus Stadium master
bus Crowd Stadium
cue KICKOFF 48000
layer play-call.wav @KICKOFF 1000 0 480:1200 bus=Commentary
layer recorded-stands.wav 0 850 0 800:800 bus=Crowd
effect Commentary highpass 85 0.7071
effect Commentary eq 2400 1.1 2
effect Stadium compressor -19 4 480 5760 0 key=Commentary
effect Stadium gain 0:1000 239999:700
effect master limiter -1 2400
```

- Declare a bus before assigning clips or effects to it. Its output route and
  an effect's key can refer to a bus declared later. Names are case-sensitive
  and contain 1–32 ASCII letters, digits, underscores or hyphens.
- `layer ... [bus=NAME]` defaults to `master`. A crossfade must join two layers
  on the same bus so they share one effect chain.
- Each bus sums its clips and child buses and processes the effects in recipe
  order. A compressor key reads another bus's completed, post-effect signal.
  A key is a separate control input; it is not summed into the compressor's
  destination a second time. Several compressors on one bus may share one key.
- Routes and sidechain dependencies are checked before loading source audio.
  Unknown buses, self-dependencies, and combined routing/key cycles fail with
  an error. Ties run in stable declaration order. For a key that should not
  be heard, route its audio into a separate bus with `effect Silent gain 0:0`;
  target the original key bus, not the muted bus.
- Accumulation and routing preserve Q20 headroom. Only final export clips to
  PCM16; a hot track can cancel another one without being clipped in advance.

## Effect commands

```text
effect BUS lowpass HZ Q
effect BUS highpass HZ Q
effect BUS eq HZ Q DB
effect BUS gain FRAME:MILLI [FRAME:MILLI ...]
effect BUS compressor THRESHOLD_DBFS RATIO ATTACK_FRAMES RELEASE_FRAMES MAKEUP_DB [key=BUS]
effect BUS limiter CEILING_DBFS RELEASE_FRAMES
effect BUS reverb ASSET.wav DRY WET [out=IR_FRAMES]
effect BUS delay LEFT_FRAMES RIGHT_FRAMES
effect BUS spatial PAN DISTANCE_M [propagation]
```

See [acoustics](acoustics.md) for measured IR assets, delay units, spatial placement and tail control.

The [FX implementation notes](effects.md) define parameter ranges and units.
`limiter` is a sample-peak ceiling, not a true-peak limiter. Use
[the analysis meter](analysis.md) to check intersample peaks after export.

There are at most 16 buses including master, and 16 effects on each bus.
The conservative allocation cap remains 8,388,608 total bus frames
(~128 MiB worst case), plus decoded source audio. MCP allocates one
full-length accumulator per live bus rather than per declared bus, and frees
it after routing and its last sidechain reader. The first route can also
transfer its accumulator directly to an empty destination if it has no
pending key readers. Trusted CLI reads still follow layer order. A busy
graph may still need many full-length buffers; this is not out-of-core mixing.
Each render may use at most 64 million frame operations across route/effect
and key reads; an MCP batch shares that budget. Single-bus recipes without
effects keep the original duration bound and audio behavior.

Run `NORA=/absolute/path/to/nora python3 tools/test_bus_graph.py` to test actual
CLI and MCP WAVs against exact and spectral expectations. The suite checks
forward routes, high-pass isolation, graph headroom, sidechain across a block
boundary, post-effect key tap, gain envelopes, and bad or cyclic recipes.

## Reusable gain curves

A recipe can define up to 16 named gain curves before use. A curve uses
the same frame:milli knots as a gain effect. Apply it verbatim with
`effect BUS gain_curve NAME`, or partition it into complementary
perspectives with `rise` and `fall`:

```text
mix 48000 48000
curve crowd 0:400 12000:450 18000:500 24000:620 30000:720 36000:750 47999:750
bus Wide master
bus Near master
layer crowd.wav 0 1000 0 0 bus=Wide
layer crowd.wav 0 1000 0 0 bus=Near
effect Wide lowpass 1100 0.707
effect Wide gain_curve crowd fall 12000 36000
effect Near gain_curve crowd rise 12000 36000
```

The rise uses an eased fraction at each authored knot; fall uses its
complement, so gains sum to the original curve. Nora linearly interpolates
the resulting knots as usual, without cloning or altering the recordings.
Use knots at the transition endpoints and enough inside it to describe
the desired shape. START and END are mix frames; START < END must hold
and END must lie inside the mix. A split controls linear gain, not
equal-power loudness when the two paths carry different signals.
