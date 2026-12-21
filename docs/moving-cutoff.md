# Move a low-pass cutoff over time

Use the familiar low-pass frequency and resonance setting (Q). Add an upper
frequency and a named curve. The curve's values run from 0 to 1000: 0 selects
the lower frequency and 1000 selects the upper one.

```text
mix 48000 96000
clock 480
tempo 0 120
tempo 480 96
bus Lead master
layer Lead.wav 0 1000 0 0 bus=Lead
curve Brightness unit=tick 0:0 96:0 480:1000 960:1000 1440:0
effect Lead lowpass 500 .707 4800 cutoff_curve=Brightness
```

The same curve can use ordinary frame positions. With `unit=tick`, Nora
first places anchors on the [score clock](beat-curves.md). The curve moves
linearly in frames between anchors. The cutoff frequency moves on a
logarithmic scale, so its midpoint is the geometric mean of the two
frequencies. Define the curve before using it, and keep all anchors inside
the mix.

For a reusable rack, store the effect without the bus prefix. The curve
name refers to the recipe that uses the rack. Keep any macro numeric:

```text
effect 1
macro Upper 4800 3500 5500
lowpass 500 .707 $Upper cutoff_curve=Brightness
```

An ordinary low-pass still uses its original fixed filter. A flat cutoff
curve also uses that fixed filter; zero means the lower cutoff, not bypass.
A moving filter keeps its history when it reaches a flat part of the curve.
The stage does not move source audio, add a recorded dependency, or extend
the mix. Previewing a rendered range does not restart the filter.

The generated test runs without music files or an older build:

```sh
NORA=/path/to/nora python3 tools/test_moving_cutoff.py
```
