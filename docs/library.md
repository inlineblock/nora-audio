# Share a beat, not a folder of missing files

**Click Study** is an eight-member Nora-native teaching pack: four synthetic FLAC
hits, one instrument, an effect rack, a reusable note pattern, and a short
session. Python generates the fixtures in a scratch directory; neither the
audio nor the score uses any third-party recording or composition. Generated
fixtures are dedicated to the public domain under CC0-1.0.

## Send and play the example

Use a fresh scratch directory. Set `NORA` to the absolute path of your compiled
binary. The following commands run from the repository root.

```sh
test -x "$NORA"
T=$(mktemp -d)
python3 tools/make_public_fixtures.py "$T/bank"
mkdir "$T/out" "$T/receiver"
request=$(python3 -c 'import json,sys; print(json.dumps(dict(action="create",name="Click-Study.norp",text=open(sys.argv[1]).read())))' "$T/bank/Pack.txt")
"$NORA" library --assets "$T/bank" --outputs "$T/out" --writable-assets "$request"
"$NORA" library --assets "$T/bank" --outputs "$T/out" --writable-assets '{"action":"export","name":"Click-Study.norp"}'
cp "$T/out/Click-Study.norp" "$T/receiver/"
"$NORA" library --assets "$T/receiver" --outputs "$T/out" --writable-assets '{"action":"import","name":"Click-Study.norp"}'
(cd "$T/receiver/Click-Study-1.0.0" && "$NORA" eval Demo.nora --out "$T/backbeat.wav")
```

For an agent, start `nora mcp --assets DIR --outputs OTHER_DIR` and call
`nora_library` with exactly the same JSON. The host, not the agent, enables
mutations with a trailing `--writable-assets`. Use an imported directory as
the asset root of the next MCP session. Use its existing `.nora` basename
as `recipe_file` in `nora_preflight` and `nora_eval`. Audition clips with
`nora_preview`. See the [agent quickstart](agent-quickstart.md).

## Resource operations

- `{"action":"list","kind":"pattern","q":"swing","limit":8}` finds names by
  case-insensitive substring. Use `next_after` as `after`. Pages of 1–64 names
  (32 by default), at most 16,384 entries scanned. Other kinds: instrument,
  effect, recipe, audio, pack, all.
- `{"action":"get","name":"Steps.norn"}` reads source and a 16-digit revision.
  For packs, get returns editable manifest text. Audio stays on disk.
  Replace `get` with `inspect` for direct dependencies or pack member receipts.
- `{"action":"create","name":"soft.nore","text":"effect 1\ngain 0:700\n"}`
  creates a resource. To copy audio, use `"from":"take.wav"` instead of text,
  with the same extension as the target. Stage new recordings inside the root.
  For a WAV Nora has rendered into the separate outputs directory, pass its
  returned handle using `"artifact":"nora-output:…"` instead of `from`.
  Do not send the rendered filename, a path, or both options. The published
  output and any named output alias stay unchanged; the new asset is an
  independent byte-for-byte file. Use the same flow with the current
  destination revision to replace an existing asset.
  Loose WAV transfers use the existing WAV container and codec bounds, not
  the older legacy pack's 16 MiB member limit. Native FLAC keeps its existing
  encoded size limit. These operations validate and hash the bytes in bounded
  blocks, return the same content revision, and don't return PCM over MCP.
- To update, use `replace` with the complete new text or audio source and the
  current `revision` from get. To delete use only action, name and revision.
  Stale edits fail. Deletes refuse current source references and never cascade.
  Replacements affect future renders: preflight dependent sessions after changing
  a sound. Existing packs are frozen snapshots; repack at a higher version.
- Export writes a new file under outputs, with no overwrite. Export a pack, not
  a single source, to include dependencies. Import reads one staged pack and
  publishes a fresh directory, never a merge or overwrite.
- IDs for a snapshot are its pack name and version plus exact member basename.
  Revisions are FNV-1a 64-bit checksums for change detection, **not** signatures,
  proof of origin, or a defense against intentional collisions. Verify provenance
  and rights separately before sharing.

## Large instruments

File-backed .nori maps scale with how many key/velocity intervals and
takes you add. Nora uses a bounded session planning budget and capped
declaration length rather than fixed counts of tracks, zones, or takes.

To browse a large map, use `nora_inspect` with the instrument asset name
and a limit (at most 64 zones). Continue with the returned `next_offset`
and `revision`; if the source changed, start again at offset 0.
The same revision works with guarded `nora_library replace` without
first exporting or returning an oversized map. Inspect reads the map,
not its recordings. If the edited map is too large for a whole-text MCP
request, put the scoped file in the asset root or import it from an
indexed archive.

## Patterns and sessions

A `.norn` is independent of the destination instrument, song and tempo:

```text
pattern 1 480
note 0 36 115 240
note 224 42 75 160
note 480 38 110 240
```

The header sets ticks per quarter note (1–9,600). Each row contains tick,
MIDI key, velocity and length in ticks. Use chronological order; simultaneous
notes are fine. Place it in a `.nora` session with
`pattern drums Steps.norn 0 96 bus=drums`, after defining the instrument
and optional bus. Start is a frame or @cue; tempo is an integer 20–400 BPM.
Repeat by placing the same pattern again. Absolute tick rounding avoids drift.
Notes use the same velocity layers, alternating takes and choke groups as
handwritten notes. Placements count against the 512-event session budget. For shared musical
time across tempo changes, use the song clock exercised in [tools/test_score.py](../tools/test_score.py) and `tick=N` placements.

## Format, validation and recovery

The manifest begins `pack 1 NAME X.Y.Z`; the filename is `NAME.norp`.
Use ASCII letters, digits, hyphens or underscores, alphanumeric first, up to
48 characters. Include each resource once. Use `instrument` for .nori,
`effect` or `rack` for .nore (`preset` works with either), `pattern` or
`groove` for .norn, `song`, `clip` or `template` for .nora. For WAV and FLAC,
use `sample`, `oneshot`, `loop`, `ir`, `stem` or `vocal` followed by filename,
license ID and source. Roles describe the file, not new playback engines.
No includes, executable payload types, path separators or remote fetches.
License and source are required declarations; Nora cannot verify rights.

Binary layout: ASCII `NORA-PACK-1` followed by LF, a length-prefixed manifest
and one length-prefixed literal per row in order. Lengths are little-endian
u32. The final little-endian u64 checksums all preceding bytes. No compression
or unbounded expansion. Max 48 MiB total, 128 entries, 16 MiB per audio asset,
32 KiB per text file (64 KiB per session). Import validates each member and
all dependencies in isolation before committing. The directory includes
`PACK.txt` to preserve the manifest. No symlinks, hard links or special files.

Use two trusted, distinct, non-nested directories, not shared writable roots
for unrelated users. Editors serialize on `.nora-library-lock`; conflicts fail
instead of overwriting. If a process dies, inspect the lock directory and remove
it only after confirming nobody is editing. Writes publish by same-filesystem
link or rename; this is not a claim of crash-proof multi-file transactions.

## Reproduce the native check

```sh
NORA=/absolute/path/to/nora python3 tools/test_library.py
NORA=/absolute/path/to/nora python3 tools/test_archive_credits.py
NORA=/absolute/path/to/nora python3 tools/test_archive_notes.py
NORA=/absolute/path/to/nora python3 tools/test_score.py
```

The score test generates a new 161-event mixed-tempo fixture, verifies its
expanded frame-timed and reusable pattern forms render exactly, and cold-imports
the pack before comparing the complete rendered file. This is functional
coverage, not a music-quality or performance benchmark.

## Load a staged instrument without sending its text through MCP

The host or an agent with authorized filesystem access can stage a
portable `.nori` in the current working asset directory. Start Nora
with that directory as `--assets`; the tool expects an existing basename,
not a path, URL, render handle or upload. For example, put Staged-Band.nori
in the directory from which you launch the server, then start:

    /absolute/path/to/nora mcp --assets "$PWD" --outputs /absolute/separate/output-directory --writable-assets

The source file stays where it is. For a host-built map larger than a
normal MCP message:

    {"action":"create","name":"Band.nori","from":"Staged-Band.nori"}

To replace an existing target, read its current revision with
`nora_inspect { "asset": "Band.nori" }` and pass it unchanged:

    {"action":"replace","name":"Band.nori","from":"Staged-Band.nori","revision":"<target-revision>"}

If the agent previously inspected the staged source, it can also pass
`from_revision` with that source revision. Both names must be distinct
scoped `.nori` basenames, including folded aliases. Destination creation
cannot overwrite an existing file. Invalid syntax, an absent recording,
a changed source, stale destination, or cancellation before publication
leaves no partial instrument. The reply is a compact revision receipt,
not the original text. The file uses the same parser, dependency checks
and planning budgets as an instrument read from disk or an indexed
archive; no inline request budget changes and no extra render happen.

## Edit a few notes without replacing a whole pattern

`nora_library` (also `nora library ... JSON`) accepts a typed event page:

```json
{"action":"read_events","name":"Pocket.norn","limit":8,"start_tick":0,"end_tick":960}
```

The page contains `ppq`, `event_count`, `revision`, and
`events: [[index,tick,key,velocity,duration], ...]`. Tick bounds are half
open. Pages default to 16 events and contain at most 64; `next_offset` is
either the next note's absolute zero-based index or null. Pass the same
bounds, the returned `next_offset` as `offset`, and the exact page
`revision`. If another edit committed, the server rejects a stale page.

```json
{"action":"patch_events","name":"Pocket.norn","revision":"0123456789abcdef","edits":[{"index":0,"velocity":100},{"index":5,"duration":480}]}
```

A patch can update, insert or delete notes in a single guarded revision.
Existing notes can update tick, key, velocity and duration. Inserts can
carry bend and amplitude contours. [Use original indices and see the
ordering and bounds](typed-note-crud.md). Every field and final note
order is checked before publishing anything, so a bad edit changes nothing. Untouched tokens, comments, and
line endings stay byte-for-byte unchanged. Refresh the revision before
retrying a stale edit. A matching no-op keeps the same revision. Patch
requires the same host `--writable-assets` opt-in as replacement.

Different pattern files can be created, replaced or patched concurrently.
Writes to the same name serialize, including ASCII-case aliases.
Root-wide mutations reserve the library gate first, then check only the
private pattern writer directory. They do not scan unrelated asset names
to look for active writers. A busy transaction returns a retryable
message, not a partial edit. Listing and removing resources with potential
dependents still have their independent search budgets. In one MCP
connection, concurrent pattern edits form an ordered block of work; an
earlier parse/render finishes before them, and a later one waits until
the block finishes. Separate processes cannot promise a snapshot across
unrelated recipe reads while another process edits; use an immutable pack
for that requirement.

All cooperative writers of one asset directory must run the same
locking version. Stop all old writers before upgrading a shared writable
root. The reserved private directory `.nora-pattern-writers` is created on
the first pattern write and can remain empty. An abrupt exit may leave a
marker inside it or leave `.nora-library-lock`; inspect and remove an
abandoned marker only after every writer stops. For an upgraded workspace,
also check an abandoned old `.nora-pattern-lock-*` marker before resuming.
Use trusted host-selected roots and do not let unrelated programs or
untrusted users mutate assets or coordination directories.

## Transform a pattern in one revision

Read the current revision with 'read_events'. Pass the same '.norn' basename
and revision to 'transform_events'. Select original note onsets with optional
'start_tick' (inclusive), 'end_tick' (exclusive), and 'keys' (unique MIDI integers).
Selection stays with the note through the complete operation chain, even
if an onset moves outside the range. Omit a selector to cover the whole range.

    {"action":"transform_events","name":"Pocket.norn","revision":"0123456789abcdef","keys":[38],"ops":[{"op":"quantize","grid_ticks":480,"strength_milli":750,"groove_ticks":[0,12]},{"op":"shape","velocity_milli":950}]}

- 'quantize': positive 'grid_ticks', optional 'strength_milli' (1000 default)
  and repeated 'groove_ticks' offsets (starts at zero; magnitude under half a grid).
  Ties favor the earlier grid point; duration stays fixed.
- 'shape': optional 'semitones' (0), 'velocity_milli' (1000), 'velocity_add' (0).
  A pitch outside MIDI 0–127 rejects the whole edit; velocities clip to 1–127.
- 'humanize': required integer 'seed', optional 'timing_ticks' (maximum the
  pattern ticks per quarter), and optional 'velocity' (0–126). Chords share
  timing offsets. The same source and seed give exact repeatable results;
  read a fresh revision before applying again to a changed pattern.
- 'arp': positive 'step_ticks', optional 'gate_milli' (1000), 'direction'
  ('up', 'down', or 'up_down'), and 'chord_window_ticks' (less than step; default
  zero). Stop by earliest note-off or next selected group, whichever comes first.
  Isolated notes pass unchanged; a too-short chord does not silently lose notes.

Apply up to eight operations including at most one arp. Preserves note-local
bend contours; a retrigger copies the originating articulation to the new
note duration. Comments are preserved; sorted output consumes the original
note slots in order, with extra arp notes in the final slot. The output must
fit the existing pattern event and byte budgets. Invalid or stale actions
never write. The small receipt returns 'selected', 'event_count', 'changed'
and 'revision'; use 'read_events' for rows. A no-op keeps the old revision.
