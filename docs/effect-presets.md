# Reusable effects

An instrument produces audio. An **effect preset** changes that audio. A single
`.nore` file holds one effect or an ordered rack. Copy the file beside your
assets and use the same name on different tracks. Change a control on a track
without changing the shared file.

```text
mix 48000 48000
bus Horns master
layer trumpet.wav 0 800 0 60 bus=Horns
effect Horns preset Brass.nore edge=-1 trim=850
effect master preset Dockside.nore
```

[Brass.nore](../examples/Brass.nore) links two EQ bands to one control:

```text
effect 1
macro edge 1.5 -4 4
macro trim 950 500 1100
highpass 60 .707
eq 1700 0.92 $edge
eq 4200 1.5 $edge
gain 0:$trim
```

[Dockside.nore](../examples/Dockside.nore) uses a high-pass filter, a compressor
and a limiter. It matches these inline settings at its defaults:

```text
effect master highpass 22 .707
effect master compressor -9 1.7 400 2600 .35
effect master limiter -1.6 2304
```

Change the compressor threshold without touching the rest by writing
`effect master preset Dockside.nore threshold=-15` instead.

## Format and behavior

- Start with `effect 1`. Use one statement per line. A line starting with
  `#` is a comment. Declare up to 16 controls before the first stage.
- Write `macro NAME DEFAULT MIN MAX`. The bounds are inclusive. Names use
  1–32 ASCII letters, digits, underscores or hyphens. Use each control at
  least once. Values must be finite numbers with at most 32 characters.
- A stage is a [bus effect](bus-graph.md) without the `effect BUS` prefix.
  Use `$NAME` in a numeric slot, including `gain 0:$trim` and `out=$frames`.
  Frame counts and gain milli still need integers. A macro sets values at
  recipe load, not per sample. Numeric timing fields still use frames.
  Recipe curves can use [beat-anchored points](beat-curves.md).
- Each use accepts optional `NAME=VALUE` numeric overrides. A
  [typed curve input](rack-curve-bindings.md) instead requires a named recipe
  curve on every use. Unknown, repeated or out-of-range controls fail.
  Ordinary effect limits still apply. For example, no EQ frequency may reach
  half the sample rate.
- Sidechain keys and named gain curves come from the recipe. Impulse
  recordings use literal WAV or FLAC basenames. No nested preset, script,
  absolute or parent path is allowed. A preset cannot change routing.
- Store at most 32,768 UTF-8 bytes per preset. Use up to 16 distinct
  presets per recipe. The 16-stage limit per bus includes all expanded
  stages. Stage order and sweep indices match the inline form.
- The CLI looks in its working directory. MCP uses the asset root.
  Discovery: `nora_assets({"kind":"effect"})`. Inspection:
  `nora_inspect({"asset":"Brass.nore"})` or `nora inspect Brass.nore`.
  Inspection checks defaults against the broadest supported rate and
  duration. Preflight the actual recipe to check its rate, curves,
  sidechains and impulse headers. Each recipe reopens its own presets.

## Verification

```sh
NORA=/absolute/path/to/nora python3 tools/test_presets.py
```

The test compares inline and preset forms, including typed sweep controls,
invalid overrides and runs reopened from disk. A shorter recipe does not
imply faster DSP. See [the public concurrency benchmark](../bench/mcp-parallel.md)
for a separately measured runtime and protocol workflow.
