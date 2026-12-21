# PCM analysis and calibrated meters

`analysis::summarize(&audio, bins, rail_limit)` inspects an existing PCM16
recording. It can run by itself; the loudness and true-peak scans are opt-in.

- Waveform bins are consecutive half-open source-frame intervals, shared by both
  channels. Stereo records are bin-major, then left/right. Each carries exact
  PCM16 min/max and squared-sample sum. Zero bins disables waveform output;
  bins requested beyond file length are capped to its sample-frame count.
- Channel RMS and DC are normalized to PCM full scale. Crest is peak divided by
  RMS in dB, not programme loudness. A silent signal has no crest value.
- Signed sums and squared-sample sums are exact integers. If sending exact values
  to a JavaScript caller, serialize squared-sample sums as decimal strings;
  a long high-level clip can exceed the JavaScript safe integer range.
- Rail locations are sorted by source frame and channel. A stored sample of
  -32768 or +32767 is a rail hit, not proof that its source actually clipped.
  Look at the render's pre-export `clipped_samples` for that distinction.
- Maximum 2,048 bins per channel and 1,024 returned rail locations; no PCM copies.

## Programme loudness

`analysis::integrated_loudness(&audio)` supports mono or stereo at 44.1, 48,
and 96 kHz. The two-stage K weighting and integrated gate implement
[ITU-R BS.1770-5 Annex 1](https://www.itu.int/rec/R-REC-BS.1770-5-202311-I):
complete 400 ms windows at a 100 ms hop, a -70 LUFS absolute gate, and a -10 LU
relative gate. Mono is measured once, not duplicated. Other-rate coefficient
design uses the published implementation in
[libebur128](https://github.com/jiixyj/libebur128/blob/master/ebur128/ebur128.c).
Silent, too short, or fully gated content returns no integrated value. Window and
gate counts explain why. Clips need no normalization before measuring.

## True peak

`analysis::true_peak(&audio)` uses the BS.1770-5 Annex 2 exact Q13 4-phase FIR
on 48 or 96 kHz PCM. It checks reconstructed peaks and original sample peaks,
pads with zero outside the segment, and flushes the filter at the end. It reports
separate channel and maximum estimates in dBTP, or no value for silence.
It does not relabel ordinary sample peak as true peak or publish a 44.1 kHz
number using an oversampled rate below 192 kHz. The finite FIR is still an
estimate, not an exact continuous-waveform maximum.

## Verification and limits

The module self-test verifies channel/frame geometry and normalization, rail
caps, input validation, calibration at all three loudness rates, both loudness
gates, and a true-peak example with an intersample peak. The portable evaluation
also synthesized the published [EBU Tech 3341](https://tech.ebu.ch/docs/tech/tech3341.pdf)
signals: integrated cases 1–5 at 48 kHz were within 0.021 LU of target and 0.1 LU
of FFmpeg; true-peak cases 15–19 at 48/96 kHz were within their published
+0.2/-0.4 dB tolerances. These are scoped mono/stereo file meters, not a claim
of complete EBU Mode or broadcast certification. No loudness-range, momentary
or short-term readout, surround measurement, or true-peak limiting is implied.
