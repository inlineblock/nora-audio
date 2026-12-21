# Bend the pitch of a recorded note

A bend is a list of hold percentages and cents. Start at zero percent and
put each next point later than the last. `100` cents is one semitone.
Positive values raise the pitch; negative values lower it.

```text
mix 48000 105600
instrument Bass Held.nori
note Bass 0 39 101 duration=72000 bend=0:0,20:0,42:325,58:325,75:-175,86:-175,100:200
```

Nora changes the playback speed smoothly between the target pitches.
Each percentage applies to the authored held duration, not the extra
release. Shortening the mix does not stretch the bend into less time.
When the note ends or another note chokes it, the release holds the
pitch reached at that moment. A sustained loop stays on the same source
phase through the bend and release.

For a reusable pattern, put the same `bend=` option at the end of the
`.norn` note. It follows that note's tick duration and the song's tempo map:

```text
pattern 1 480
note 0 39 101 1440 bend=0:0,20:0,42:325,58:325,75:-175,86:-175,100:200
```

Use normal `nora_preflight` and `nora_eval`. A pattern read returns a
`bends` list only when its page contains bends; each pair is the event index
and its contour. Index-based timing, key, velocity, and duration edits leave
the bend attached to that note. To change the contour, replace the
pattern text with its current revision. Project archives carry the original
pattern source.

These are recorded-note bends, not channel-wide MIDI controllers, synth
glides or time stretching. Use an explicit duration on a direct bent note.
Supported targets are −1200 to +1200 cents; Nora rejects source playback
rates beyond 8 to 96 kHz. Omit the bend for the original playback path.
All-zero contours also keep the same audio. Nora uses bounded source
windows and its band-limited conversion, not per-sample tool calls.
