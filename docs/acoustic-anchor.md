# Place a sampled attack at the intended note

Set `anchor=SOURCE_FRAME` on a selected recorded instrument take.
The position is a zero-based frame in that recording, not a song tick.
Use it for a breath, bow, or other lead-in that should play before a beat
but not be cut off. Choose the marker yourself.

```text
instrument 1 dynamics=recorded
zone 77 77 77 1 127 Lead.wav anchor=6174
zone 77 77 77 1 127 Lead-Alternate.wav anchor=5421
```

Each alternate keeps its own marker and the existing take order. Nora
starts the chosen recording early and places the marker at the first
mix sample at or after its source time at the note's initial pitch.
The note's gain and pitch keep their initial values before the authored
arrival. Its hold, release and choke still follow the authored note
time, not the physical start of the recording. The same rule applies
to direct notes and reusable patterns. It does not change the pitch
of an entire clip or create a recorded release or transition.

Leave enough time before the note: in a 48 kHz mix, this example's
6,174-frame marker in a 44.1 kHz recording needs 6,720 frames at its
recorded pitch. The render refuses a physical start before frame zero
or before the start of a selected section, or a marker outside the
playable source or at the first loop seam. It does not clamp, trim,
or move the note. Move the cue or section, or choose a valid source
marker. Omission and `anchor=0` preserve normal note playback.

Native instrument inspection shows nonzero markers as `anchors` pairs
of take index and source frame. Large zone summaries may mark the
list truncated. Studio authoring and preview support is not implied.
