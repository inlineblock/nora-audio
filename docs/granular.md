# Pitched grains from a recorded note

Use a mono recording of a steady, pitched note as an instrument. Nora
reads only the selected source region. Each note keeps its own pitch;
scan changes which part of the recording feeds it. It is not a
time-stretch tool for drums, dialogue or complete tracks.

```text
instrument 1
voice granular source=Bass-DSharp2.wav root=39 in=2048 out=28000 grain_ms=80 hop_ms=20 scan_milli=-430 scatter_ms=7 seed=9001 attack_ms=4 decay_ms=40 sustain_milli=800 release_ms=100
```

- `source` is a WAV file in the instrument's asset folder, not a path.
  Use `root` for the recorded note's MIDI key. `in` and `out` are
  source frames; `out` is exclusive and can be omitted.
- `grain_ms` is the window length; `hop_ms` is its interval. Use a
  shorter hop so those windows overlap. `scan_milli` is signed: 0
  stays near the beginning of the chosen region, 1000 scans forward
  at about the recording rate and a negative value scans backward.
  The scan wraps in the selected region, with optional seeded
  `scatter_ms`. Neither knob transposes notes.
- Use the ordinary note bend, amplitude and release controls. Choose
  played keys no more than one octave from the recorded root. The shared
  playback clock (including bends) must remain between 8 and 96 kHz,
  with the grain fundamental below half the mix sample rate. These
  checks are separate from the required source extent;
  long or high-pitched grains need more source samples.
- Preflight checks the header, time, resource use and file scope. It
  reports `pcm_checked: false`. Render also checks whether the chosen
  recording repeats near the declared pitch and refuses silence,
  clearly wrong roots and weak selected support. It does not tune the
  recording for you.
- Put the source WAV and its credit in the project archive with the
  instrument. On reopen they feed the same note and seed clocks; a
  printed master is not needed to reproduce the instrument.

For generated, rights-free verification:

```sh
NORA=/path/to/nora python3 tools/test_granular_generated.py
NORA=/path/to/nora python3 tools/test_granular_admission.py
```
