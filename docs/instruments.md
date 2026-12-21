# Instruments

An instrument is a small text file that maps the notes in a song to recordings.
The instrument, its WAV/FLAC files and their licenses belong together. A song
can change its sound by pointing at a different instrument file instead of
changing every hit.

To try the bundled technical fixture, run `python3 examples/make_demo.py` once,
then `cd examples` and run `../nora eval phrase.nora --out phrase.wav`.
The fixture tests note playback; it is not an example of acoustic realism.

## Record the touch, not just the pitch

Here is a kit that alternates two strong snare hits. The last two lines share
a choke group, so playing a closed hat stops an open hat.

```text
instrument 1 dynamics=recorded
zone 38 38 38 1 72 snare-soft.flac
zone 38 38 38 73 127 snare-a.flac
zone 38 38 38 73 127 snare-b.flac
zone 46 46 46 1 127 open.wav choke=1
zone 42 42 42 1 127 closed.wav choke=1
```

Save that text as `kit.nori` next to the five recordings. In a song:

```text
mix 48000 96000
instrument d kit.nori
bus hats master
cue beat 24000
note d 0 46 87 bus=hats
note d 12000 42 73 bus=hats
note d @beat 38 112
note d 36000 38 55
note d 48000 38 109 gain=850 pan=-50
```

No console commands or code execute inside an instrument. Use one directive
per line and put comments on separate lines starting with `#`.

## File format

```text
instrument 1 [dynamics=linear|recorded]
zone KEY_MIN KEY_MAX ROOT VELOCITY_MIN VELOCITY_MAX FILE [gain=N] [release=N] [choke=N]
```

- **Keys** use MIDI numbers 0–127 (60 is middle C). Both limits are inclusive.
  Root is the recorded pitch. A zone can reach one octave in either direction.
  Map adjacent samples to smaller ranges for a more natural sound. The player
  changes speed and pitch together, not duration independently. It uses equal
  temperament rounded to the nearest Hz of the playback clock (8–96 kHz).
  A 44.1 or 48 kHz sample can cover the full supported interval.
- **Velocity** is 1–127. By default, gain scales by velocity / 127.
  With `dynamics=recorded`, velocity selects a recording but does not scale it.
  Keep the natural difference between hard and soft takes when preparing files.
  Zone gain is 0–4000, with 1000 as unity. There is no normalization.
- **Alternate takes** repeat the same key range, root, velocity range and choke
  group. Playback cycles through the takes in file order, independently for
  each zone and alias. The first note starts with the first take on every
  render. Other overlapping zones fail, as does playing an unmapped note.
- **Release** is a fade in mix frames, used if duration or the end of the song
  cuts the sound short. The default is 5 ms. Natural endings are unmodified.
  For a choir, a wordless voice or a melodic sample, try a longer release.
- **Choke** groups are optional integers 1–127, local to an instrument alias.
  Write their notes in strictly increasing time order. A later hit starts a
  3 ms fade on the previous hit. At 48 kHz that is 144 intervals: the outgoing
  hit is still at full level on the next onset and silent 144 frames later.
- Use private regular files, not symbolic or hard links. Use flat basenames up to 96 bytes that
  begin with an ASCII letter or digit and contain only ASCII letters, digits,
  hyphens, underscores or dots. Use lowercase `.nori`, `.wav` or `.flac`.
  The root is the CLI working directory or the MCP server's assets directory.
  No paths, nested banks or remote downloads. File-backed maps use the 16 MiB
  source limit and the session's planning-memory budget. Declarations are
  bounded to 4 KiB each. There is no fixed count of tracks or zones.
  See [large maps and staged file edits](library.md#large-instruments).

## Play it

```text
instrument NAME FILE.nori
note NAME START|@CUE MIDI VELOCITY [gain=N] [pan=N] [duration=N] [bus=NAME]
```

Declare named instruments after the mix header. Use case-sensitive aliases
of 1–64 ASCII letters, digits, underscores or hyphens. Start and duration
count mix frames. An ordinary recorded note ends at the first of its natural
end, explicit duration or mix end. A [held sample zone](sample-sustain.md)
can loop through a sustain region and play its release. An explicit
[recorded transition](recorded-transitions.md) is a separately authored pair
with an arrival marker; it does not affect normal note selection or take order.
Pan is -1000 to 1000. Note gain and final combined gain are -4000 to 4000.
Gain defaults to 1000, pan to centered, bus to master. To layer two voices,
put two notes at the same start frame. Single streaming renders and
batch/sweep operations have different [planning budgets](stream-eval.md).

## For agents

- Discover banks with `nora_assets({"kind":"instrument"})`; the default still
  lists recordings. Use `nora_inspect({"asset":"kit.nori"})` for playable keys,
  velocity ranges, roots, choke groups and take counts. From the asset
  directory, use the same reader via:

      /absolute/path/to/nora inspect kit.nori --limit 16

  Continue with the returned page's actual offset and revision, for example
  `nora inspect kit.nori --offset 16 --limit 16 --revision ID`. If the map
  has changed, get a fresh first page. Both forms print the bounded map
  data and its source revision, never the recordings or raw text. Use the
  revision for a guarded staged `nora library replace`.
- Call `nora_preflight` to validate the song and the selected audio headers.
  Unplayed takes need not be opened. `nora_eval` and `nora_batch` use the same
  resolver. Normal decoded-audio, asset-count, frame and filter budgets apply.
- A note occupies one layer index in the recipe. In `nora_sweep`, vary its
  resolved gain or pan only; use a new recipe for pitch or velocity changes.
  Crossfades and explicit source-range reels are for audio layers, not notes.
