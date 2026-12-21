# Chorus and flanger

Both racks use `moddelay`, a short stereo delay with a moving read tap. Chorus blends a lightly detuned copy with the input. Flanger blends a shorter, more resonant delay so the peaks move through the sound. They use the same engine, not two render paths.

```text
effect Guitars preset Chorus.nore
effect Keys preset Flanger.nore
```

Put the preset beside the project and define the bus first. To use the chorus settings without a file:

```text
effect Guitars moddelay 18000 2200 430 0 360 90
```

| Inline field | Units and meaning |
|---|---|
| center_us | Integer center delay in microseconds |
| depth_us | Integer excursion above and below the center in microseconds |
| rate_mhz | 1–20,000 millihertz (multiply Hertz by 1,000); independent of session tempo |
| feedback_milli | −900 to 900; negative feedback flips polarity on each pass |
| wet_milli | 0–1,000; 0 is byte-exact dry, 1,000 is wet only |
| spread_deg | 0–359°; phase difference between the left and right LFO |

Center plus and minus depth must be 125–100,000 microseconds. Keep depth modest at fast rates: configurations that make the tap try to read backward are rejected. A zero-depth stage with no feedback is a fixed fractional delay. A stable stereo ring starts from silence and follows the mix sample clock through cuts and processing blocks. Feed a little silence at the end to preserve a feedback tail; the stage never extends the recipe. Channel phase does not mix left and right. If both channels carry the same signal, listen collapsed to mono before picking a wide setting.

Preset controls `center`, `depth`, `rate`, `regen`, `mix`, and `spread` map directly to the six fields above. Create/revise/delete these files through [nora_library](library.md#resource-operations). For example, a calmer Chorus.nore: `effect Guitars preset Chorus.nore depth=1500 rate=290 mix=240`.

`nora_sweep` accepts all six inline field names above as typed effect sweep targets (zero-based expanded index). Each variant is static—it is not an automation curve. Change related fields in the same row: the complete settings, not intermediate combinations, are validated before output.

Multiply the wet signal by (1 − absolute feedback) when mixing, to avoid boundless resonant gain. Feedback shapes resonance more than it changes peak level; use separate bus gain if needed. These are causal, one-tap stereo effects with linear interpolation, not a chorus hardware model, allpass phaser, anti-alias guarantee or tempo-sync feature.


## Automate the wet mix

Use a recipe curve in the same frame clock as other automation. Values
are 0–1000 thousandths of the static wet cap. The ordinary numeric wet
argument and preset 'mix' override stay available unchanged.

    curve guitar_focus 0:0 12000:0 26400:210 54000:650 84000:0
    effect Guitars moddelay 18000 2200 430 0 1000 90 wet_curve=guitar_focus

You can also append 'wet_curve=guitar_focus' to a reusable '.nore' stage,
then declare that named curve in each host recipe before applying the
preset. At 0 the output matches dry, while the internal tap, phase, and
feedback preserve their timing for a later swell. A curve that is zero
for its whole length allocates no delay state. The final point holds.
