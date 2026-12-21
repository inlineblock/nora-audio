# Stateful audio effects

An effect chain operates between the Q20 mixer and PCM16 export. It accepts
interleaved stereo frames as `(left_q20, right_q20)`. Start with
`effects::Chain::new(sample_rate)`, add up to 16 effects in signal order using
`push`, and call `process(&mut frames, key_frames)` on adjacent blocks of up
to 8,192 frames. `position` is measured from frame 0 of that chain. Hold the
same chain across blocks so filters, automation and dynamics keep their state.
No temporary PCM buffers are allocated while processing. Internal binary64
arithmetic avoids rounding between stages; the chain rounds back to Q20 once.

- **Filters:** low-pass, high-pass and peaking EQ (10 Hz to below Nyquist,
  Q 0.1–20, peaking gain ±24 dB) use the
  [W3C Audio EQ Cookbook](https://www.w3.org/TR/audio-eq-cookbook/). Custom
  normalized biquad coefficients must be finite and have stable poles with
  a minimum decay margin. The filter and chain rates must agree.
- **Automation:** 1–1,024 strictly increasing frame/gain points, with linear
  amplitude interpolation between points, constant endpoints, and gain in
  milli (0–4,000; 1,000 is unity). A frame index means the sample itself,
  not a time or frame rounded by the caller.
- **Compressor:** stereo-linked, hard-knee peak compressor, with threshold
  in dBFS, 1:1 to 32:1 ratio, independent attack/release time constants in frames,
  and ±24 dB makeup gain. A zero time constant is immediate. A keyed compressor
  reads an aligned sidechain block instead of its own signal; it never mixes
  the sidechain into the program. When no node requests a key, passing one is
  an error. One key may drive multiple compressor stages.
- **Sample-peak limiter:** instantaneous attack at a linked amplitude ceiling,
  with release toward unity and no lookahead. Put it last if its ceiling
  should apply to final samples. At and near 0 dBFS it stays inside the positive
  PCM16 rail on both channels. It is not a true-peak limiter. Use the
  separate oversampled meter if intersample peaks are relevant.

Out-of-range frames, missing keys, or invalid parameters are rejected before
their block begins. An output beyond Q20 headroom poisons the chain: discard
the partial block and restart from its original input rather than reusing the
partially advanced state. There is no effect-specific PCM16 saturation.

## Verification

The native source self-test checks half-power at a Butterworth corner, a
+6 dB peak against its analytic gain, inverse EQ cancellation, unstable poles,
sample-exact gain points, sub-Q20 signal preservation between stages, sidechain
isolation, attack/release, and both limiter rails. Independent portable tests
also compared two block partitions over 129,663 frames, with and without a
sidechain; each pair produced bit-identical Q20 output. A 60-second stereo
chain (high-pass, EQ, gain, compressor, limiter) took a 52.9 ms median across
seven Apple Silicon portable runs, excluding initial input generation, copy,
and file I/O. This is a portable timing, not a native Rattle or cross-tool
speed claim.
