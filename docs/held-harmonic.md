# Held harmonic instrument

Save a small reusable additive patch as a `.nori` file:

```text
instrument 1
voice harmonic low=24 high=84 attack_ms=15 decay_ms=90 sustain_milli=720 release_ms=120 partials=1:1000,2:310,3:110,5:60,7:-25
```

```text
mix 48000 100800
instrument bass Held.nori
note bass 0 48 98 duration=60000 bend=0:0,62:0,85:300,100:300
```

- Each partial is a harmonic number and signed relative weight. List nonzero weights from –1000 to 1000 in increasing, unique harmonic order. A negative weight inverts that partial's phase. All partials share the same continuous note phase; optional `variation=0..1000` changes partial start phases repeatably using `seed` (default 1).
- A note sounds through its written duration, including during decay to the sustain level (`sustain_milli=0..1000`). Note-off begins the release from the level actually reached, even if it occurs during the attack. Release stops at the end of the mix if there is not room. Overlapping notes have separate envelopes. Bend uses the existing percentage/cents syntax and holds its value at note-off through the release.
- Harmonics above Nyquist anywhere in the note's bend are omitted for that entire note. If none remains you get an explicit preflight error instead of an inaudible note. Higher partial counts, longer holds and polyphony cost more render work. Short render blocks do not reset phase or envelopes.
- Existing `voice pluck` and `voice sub` remain finite. This is an additive synthesis patch, not FM, wavetable morphing, or granular synthesis.
