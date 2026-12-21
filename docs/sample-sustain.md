# Hold and release a sampled note

A recorded take without a loop plays once, as before. For a pitched note
that needs to ring until note-off, set a sustain loop on the take:

```text
instrument 1 dynamics=recorded
zone 35 46 39 1 127 Bass.wav loop=9808:13281:384 release=9600
```

The three loop numbers are start, exclusive end, and crossfade length,
all in **source frames**. Choose a stable part after the original attack.
If you omit the crossfade, Nora chooses up to 64 source frames; write
`:0` for an exact hard wrap. The crossfade must fit within half the loop.
Loop lengths and crossfades can differ between alternate recordings.

At 48 kHz, this example holds for 1.5 seconds and releases for 200 ms:

```text
mix 48000 96000
instrument Bass Bass.nori
note Bass 0 39 96 duration=72000
```

`duration` and `release` count **mix frames**. Nora keeps playing the same
phase through note-off and fades it to silence, without jumping to a new
recording or restarting the attack. Short notes can release before the
first wrap. The same clock controls resampling and semitone pitch.
A choke can still damp a note early. The song boundary caps the fade
so the note cannot extend the song. One-shot durations and fades do not
change. This is a looped sustain and release envelope, not a separately
recorded key-release sound.

Inspect the instrument with `nora_inspect` to see its looped takes, or
run the ordinary recipe through metadata-only `nora_preflight` before
`nora_eval`. There is no renderer flag. Nora reads only the source
ranges needed for each 4,096-frame sustain chunk and its resampling
filter, not a whole copy of the longer note. The timed note gate stays
deterministic across single MCP eval, dense batch, and CLI render.
