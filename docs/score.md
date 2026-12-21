# One tempo map for a song

Reusable note files can now follow one musical clock. Change a tempo point
once and every later note and cue moves with it. The engine still plays the
same instruments and effects.

```text
mix 48000 888000
clock 480
tempo 0 96
tempo 6500 521831us
tempo 10417 91.125
instrument drums Kit.nori
pattern drums Pocket.norn tick=0
pattern drums Pocket.norn tick=1920
cue Resolve tick=13440
```

- `clock` sets the song's ticks per quarter note (1–9600). Define it once after
  `mix`. A pattern file may use a different tick resolution.
- `tempo TICK BPM` accepts 20–400 BPM with up to three decimal places. A suffix
  of `us` accepts an exact period of 150,000–3,000,000 microseconds per quarter
  note, such as an original MIDI tempo. BPM rounds to the nearest microsecond.
- Start the tempo map at tick zero. Supply at most 128 increasing tempo points
  before the first tick placement, cue, or [beat-anchored effect curve](beat-curves.md).
  The first point need not be a bar boundary beyond
  being at zero, and later changes can occur anywhere.
- Clock placement sorts a track's notes by actual time before it picks
  alternate recordings or applies choke groups. Ties retain the order of
  placement lines and note rows. A note can start before a tempo change and
  end after it; the clock maps both endpoints separately.
- `cue NAME tick=N` resolves to a frame, so an existing `layer ... @NAME ...`
  can mark the same musical position. The frame-based cue and fixed-tempo
  `pattern INSTRUMENT FILE START BPM` work as before. Use one timing kind per
  instrument alias. Declare two aliases when you want frame-based and tick-based
  notes on copies of the same instrument.
- The clock uses integer tempo periods and rational tick positions. It rounds
  the computed start and end frames, not each beat or repeat. The same downbeat
  does not drift when different pattern resolutions or meters reach it.

A 7/8 pattern has three and a half quarter notes. A 4/4 pattern has four.
Place them at those intervals with the same clock and their joint downbeat
comes back after 28 quarter notes. The clock does not yet label bars, change
meter, or change the frame-linear interpolation of effect curves.
The 512-event and existing mixer budgets still apply.

## Hear a polymeter with two changes

The generated Clock Study combines two grids and changes tempo off the beat.
Three reusable patterns use different tick resolutions and land together at
one final frame. The example uses original synthetic hits and tone, not an
included recording or MIDI import.

```sh
T=$(mktemp -d)
python3 tools/make_public_fixtures.py --score "$T"
(cd "$T" && "$NORA" eval Clock-Study.nora --out Clock-Study.wav)
```

Run `NORA=/path/to/nora python3 -B tools/test_score.py` to verify that the
same 161 notes and shared final hit produce identical PCM when written out
in frames, played through MCP, and restored from an exported pack. An optional
`NORA_BASE` binary checks the original frame workflow too. Add `--bench 15` to
measure wall time and peak process resident memory. Add `--tokens` with
`tiktoken` and `o200k_base` already available to count the request and file
text without making any API calls.
