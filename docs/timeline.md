# Timeline recipes

Each integer counts **frames**, not individual stereo samples. The source
range is in the recording's own clock. Starts, cues, fades, crossfades and
loop overlaps are in the **mix** clock. Frame numbering starts at zero.

    mix RATE FRAMES
    cue NAME FRAME
    layer PATH START GAIN PAN FADE [in=N] [out=N] [plays=N] [seam=N] [xfade=N] [resample]

- Define a cue before using `@NAME` in place of START. Cue names are unique,
  case-sensitive and use up to 64 ASCII letters, digits, underscores or hyphens.
  A recipe supports 256 cues. Cues place clips; they do not add WAV metadata.
- `in` is inclusive and `out` exclusive. They default to zero and the end of
  the recording. Crop before filtering, so adjacent sounds cannot leak in.
  Different rates require `resample`. Each play occupies exactly
  `ceil((out - in) * mix_rate / source_rate)` mix frames.
- GAIN is -4000..4000 (1000 unity; negative gain inverts polarity), PAN is -1000..1000 (0 centered). For exact subtraction, use the same source, frame alignment, fade, pan and gain magnitude before nonlinear processing. Use
  `FADE_IN:FADE_OUT` for independent linear fades or a single length for both.
  Zero disables a fade; a length of N starts at zero on the outermost sample
  and reaches unity N frames inward unless the other fade has begun.
- `plays=N` plays the region N times in total (default 1, 128 total plays
  across all layers). Only the first and last outer fades are applied.
  Without `seam`, plays touch directly. `seam=N` overlaps successive plays
  by N mix frames, advancing exactly `play_frames - N` each time.
- `xfade=N` blends from the **preceding layer** into the current one.
  Place them with exactly N overlapping mix frames and set both fades at
  that join to zero. The first and last N-frame overlap samples belong to
  the old and new clip respectively, with linear complementary gains between.
  Loop seams use the same rule. An overlap needs at least two frames.
  Fades and joins cannot collide on a single play. Use a longer overlap or
  move the cut for noisy transients; two frames simply switch endpoints.

## Example: a 700 ms impact against a looping crowd

    mix 48000 192000
    cue CONTACT 48000
    layer crowd.wav 0 550 0 240:2400 in=0 out=66000 plays=3 seam=3000
    layer pads.wav @CONTACT 900 0 48:960 in=44100 out=74970 resample

The crowd (48 kHz) fills four seconds: `3 * 66000 - 2 * 3000` frames.
The 44.1 kHz pads recording contributes frames 44100..74969, or 33600
output frames starting one second into the mix.

## Example: two crowd beds, one crossfade

    mix 48000 93000
    layer far.wav 0 550 0 240:0 out=48000
    layer close.wav 45000 550 0 0:240 out=48000 xfade=3000

Both assets are 48 kHz. The transition occupies frames 45000..47999.
Check the CLI: `NORA=/path/to/nora python3 tools/test_timeline.py`.
