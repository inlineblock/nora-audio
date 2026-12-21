# Place a marked hit from a recording

For a cropped WAV/FLAC layer, add `anchor=SOURCE_FRAME[:SOURCE_RATE]` to
place a marked source frame at the existing start operand, either an exact mix
frame or a defined cue. The engine moves the start of that **one** play early
enough to keep its pre-roll. The source rate defaults to the mix rate; when the
rates differ, specify the source file's actual rate and keep the ordinary
`resample` flag. A mismatch with the opened WAV/FLAC header is rejected.
No source is opened early to infer a rate.

`protect=PRE:POST` reserves the half-open range `[hit-PRE, hit+POST)` in **mix
frames**. Both values are nonnegative and POST is at least one. Omitting
`protect` protects the hit's own frame (`0:1`). Nora rejects the entire
layer if its crop, fades or either linked crossfade would intersect that
window; it never moves a declared hit or shortens an authored fade. This
protects the layer's un-faded signal, not its post-effect loudness or isolation
from other unrelated layers. The ordinary gain, pan, resampler and effects
still apply.

Example, two edited windows of the same recording, at 44.1 kHz:

```
mix 44100 47000
clock 480
tempo 0 535714us
cue FirstHit tick=480
cue SecondHit tick=720
bus Hits master
layer Recording.wav @FirstHit 1000 0 512:0 in=230116 out=241800 anchor=234212 protect=256:1408 bus=Hits
layer Recording.wav @SecondHit 1000 0 0:512 in=242804 out=253000 anchor=247412 protect=256:1408 xfade=384 bus=Hits
```

The cues are the marked source-hit arrivals (23,625 and 35,437), not the
physical crop starts (19,529 and 30,829). These rows remove two manually
derived start cues. The crossfade remains exactly 384 frames at the chosen
splice, not an automatic one. The numbers come from a previously verified
manually aligned geometry; the new syntax itself still needs native testing.

## When changing the crop or join

- Crop starts/ends and anchor markers are absolute **source** frames;
  `out` is excluded. Fade/xfade/protect widths are **mix** frames. Stay
  on the same bus and leave the paired outgoing/incoming fades at zero.
- Conversion matches recorded-transition placement: use the first mix sample
  not earlier than the source marker, i.e.
  `ceil((marker - in) * mix_rate / source_rate)` from the physical start.
  An extreme downsample that maps the marker outside the play is rejected.
- If you need to solve a previous crop for a fixed `xfade=N`, compute the
  wanted output length `L = next_start + N - previous_start` for a previous
  one-play layer. At matching rates that's L source frames. At different
  rates choose e.g. `n = floor(L * source_rate / mix_rate)`, verify
  `n > 0` and `ceil(n * mix_rate / source_rate) == L` before using
  `out = in + n`. Some output lengths cannot be expressed at a given
  source rate; choose a different safe authored overlap or cut rather than
  rounding away the guard. This does not choose a musically good splice.
- Start/crop rewrites must still place the same source hit at the same target.
  If `nora_sweep` would move the anchor or break a protected span, the
  corresponding take fails. Edit the deliberate cue or source marker in the
  recipe when you want a different hit target.

No tempo inference, automatic transient processing, or continuous stretch.
Between marks this is normal cropped playback and an explicitly chosen join:
you can cut, separate or repeat pieces, but an extended pitched tail is not
retimed. The existing preflight, eval and archive operations are unchanged.
