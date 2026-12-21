# Bend the pitch of a note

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

These are recorded-note bends, not channel-wide MIDI controllers
or time stretching. Use an explicit duration on a direct bent note.
Supported targets are −1200 to +1200 cents; Nora rejects source playback
rates beyond 8 to 96 kHz. Omit the bend for the original playback path.
All-zero contours also keep the same audio. Nora uses bounded source
windows and its band-limited conversion, not per-sample tool calls.

## Procedural pluck and sub voices

The same contour can bend generated `voice pluck` and `voice sub`
notes. The oscillator keeps its phase as the pitch moves. A flat zero
contour leaves legacy output byte-identical. The voice's own envelope
still determines how long its sound lasts: a short pluck may decay
before a late bend point. Choose note and envelope lengths accordingly,
and preflight the actual session. A bend that would push the voice above
Nyquist at the mix sample rate is rejected.

```text
mix 48000 72000
instrument Lead BassVoice.nori
note Lead 0 48 103 duration=67200 bend=0:0,35:0,55:400,100:400
```

```text
instrument 1
voice sub low=24 high=96 attack_ms=15 decay_ms=1550 release_ms=100 brightness=350 variation=220 seed=89
```

Save the second block as `BassVoice.nori`. Run the generated-only check
with `python3 tools/test_synth_bend.py ./nora`.
