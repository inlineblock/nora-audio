# Drive and the Breaker rack

Use `drive` on a guitar bus to add soft distortion. Raise the input boost to increase it, then lower the wet output trim to compare at similar loudness. This is a pedal effect, not an amplifier or speaker cabinet model.

```text
effect master drive 18 -14 1000
```

- `BOOST_DB`: 0 to 48 dB applied before the soft clipper. Zero means unity input gain, not bypass.
- `TRIM_DB`: −48 to 0 dB applied only to the processed sound. Both dB fields accept decimals.
- `WET_MILLI`: integer 0 to 1000. Zero passes the input unchanged, 500 is an equal mix, and 1000 is processed only.

## A reusable guitar sound

Put [Breaker.nore](../examples/Breaker.nore) and a 48 kHz recording called `dry.wav` of at least four seconds in the asset directory. Use this recipe to try it:

```text
mix 48000 192000
layer dry.wav 0 450 0 0 in=0 out=192000
effect master preset Breaker.nore push=18 trim=-14 blend=1000
```

Breaker rolls off bass before drive (`tight`, Hz), boosts or cuts the 1,450 Hz band after drive (`edge`, dB) and rolls off highs (`tone`, Hz). Keep cutoffs below half the mix rate. **Remove the preset line for a dry comparison.** Setting `blend=0` bypasses drive only, not the three filters. Check the final mix for clipping.

Create, read, replace and delete the preset with [nora_library](library.md#resource-operations). Preset edits use a revision; changing a control in a recipe does not edit the file.

## Compare multiple settings

Pass the recipe string and the following fields to `nora_sweep`. Indices start at zero after presets expand. In this recipe the high-pass is stage 0 and drive is stage 1. If the drive line is the only effect, target stage 0 instead.

```json
{
  "vary": [
    {"bus":"master","effect":1,"field":"drive_db"},
    {"bus":"master","effect":1,"field":"trim_db"},
    {"bus":"master","effect":1,"field":"wet_milli"}
  ],
  "variants": [[6,-6,1000],[12,-9,800],[18,-14,1000]]
}
```

Each integer row describes a separate static render, not live automation. Audition short sections and render the chosen settings over the full take with `nora_eval`.

Drive averages the soft-clipping curve over the interval between successive samples on each channel. This reduces, but does not eliminate, foldback. The wet path has about half a sample of delay for small signals and one sample of history after the input stops. The processor starts with silence, keeps history across blocks and does not extend the recipe.
