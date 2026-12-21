# Wavetable instruments

A wavetable is a set of single-cycle wave shapes. Choose a starting and
ending shape for one held note. Nora plays the note at its written pitch
while the wave shape changes its color.

```text
instrument 1
voice wavetable table=Color.wav cycle=128 morph=0:1000 attack_ms=9 decay_ms=100 sustain_milli=720 release_ms=120
```

Put `Color.wav` beside the instrument and recipe, or add it to the same
editable `.norie` project as a sample. The file is mono PCM16, PCM24 or
float WAV. Each row has exactly `cycle` sample frames; use a power of two
(at least four). The WAV's sample-rate field is storage metadata. The
note's written pitch sets playback speed. Use periodic, phase-aligned
rows. Nora does not find cycles automatically or import formats from
other wavetable synths. It removes row DC and excludes upper harmonics
that would fold back at the highest pitch of the note.

Positions from 0 to 1000 span all rows. `morph=1000:0` plays the rows in
reverse order; `morph=500:500` holds a single position. You can also
leave out `morph` to hold the first row. Note duration sets the travel
time. Pitch bend and note amplitude still use the note's own clock.
A short export does not squeeze that travel into less time. The last
position reached at note-off holds through release.

Preflight checks file layout, resource limits and the recipe. Rendering
also verifies the actual samples and their source revision. Reusing one
file and cycle size shares a prepared table across notes in that render.
