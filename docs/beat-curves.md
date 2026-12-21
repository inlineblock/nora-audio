# Anchor an effect curve to the score

Use a named curve with ticks when an effect should follow a musical cue
through a tempo edit.

~~~text
mix 48000 96000
clock 480
tempo 0 120
tempo 480 96
bus Lead master
bus Echo master
curve Space unit=tick 0:0 420:0 500:680 760:0
send Lead Echo 1000 curve=Space
effect Echo delay 960 960
~~~

Use the complete tempo map before the first tick-based curve, cue, or
pattern placement. Ticks are absolute project positions; each control point
uses the same conversion and final-frame rounding as score cues. The effect
interpolates between the resolved points in **output frames**. This is not a
tick-linear slope across a tempo change. To choose the value at a change,
place an explicit point there. Existing effect domains still apply (for
example 0–1000 on a send curve).

Frame-based curves keep their original behavior:
`curve Space 0:0 23600:680 44000:0`. Nora refuses a point outside the mix
or points that collapse to the same frame; move the point or make more
room in the mix rather than silently discarding a control.

A playback preview or WAV selection uses the rendered time range. It does
not restart the curve's clock. If you rewrite the mix with a shorter
duration, all authored points must still fit that duration.

Verify without audio downloads:
`NORA=/path/to/current/nora python3 -B tools/test_tick_curves.py`.
The test uses a generated signal and a pinned legacy WAV hash. For an
independent previous-binary check, also set `NORA_TICK_BASELINE` to the
actual earlier executable.
