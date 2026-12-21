# Two-operator FM

An FM patch is a small reusable Nora instrument. The modulator changes the carrier's phase at audio rate, not its note timing.

```text
instrument 1
voice fm low=36 high=84 ratio_milli=1500 index_milli=1200 attack_ms=9 decay_ms=125 sustain_milli=640 release_ms=145
```

`ratio_milli=1500` sets the modulator to 1.5 times the played frequency. `index_milli=1200` sets the maximum phase change to 1.2 radians. More index creates more sidebands and a brighter or rougher sound. Index zero is a plain sine. Like held harmonic instruments, a voice holds through the note's written duration, then releases from the level it reached. A pitch bend moves both oscillators together. Existing note amplitude and bus effects apply after synthesis.

The engine checks sidebands against the mix sample rate and the highest pitch in the bend. If the chosen note exceeds the check, lower the note, ratio or index, or increase the sample rate. The bound describes steady theoretical sidebands, not the total measured spectral performance of the lookup table or a fast amplitude envelope. This version does not provide multiple operators, an index envelope, wavetable morphing, or granular synthesis.
