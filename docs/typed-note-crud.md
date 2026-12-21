# Add, change or remove exact notes

Use `nora_library` with `read_events` to get a small note page and its revision.
Use that revision in one `patch_events` call. For example:

```json
{"action":"patch_events","name":"Verse.norn","revision":"0123456789abcdef","edits":[{"index":7,"velocity":97}],"delete_indices":[20],"inserts":[{"tick":1008,"key":71,"velocity":101,"duration":93,"bend":"0:0,100:100","amp":"0:750,100:1000"}]}
```

The revision above is an example. Use the actual value from your page.
An update or deletion index always refers to the **original revision**, not
the note positions after other changes in the same call. We reject repeated
update indexes, repeated deletion indexes, and update-plus-delete of the same
index. Duplicate insertion rows are allowed as distinct voices. The set of
updates and deletes cannot address more notes than the original revision contains.
The result must fit the existing pattern event and text-byte limits. The MCP
request still has its ordinary byte and nesting limits. Leave out unused lists.

Existing notes keep their relative order and expressive fields. Updates to
their times must leave the remaining notes in time order. Inserts sort by
tick. At an equal tick, old notes come first and newly inserted notes are
played in request order. An inserted note can include bend and amplitude contours (use `bend` and
`amp` without their source prefixes). The surrounding comments, line endings,
and existing expressions stay intact. For dense edits, a whole-file replacement
can be smaller on the wire; use typed edits mainly for sparse changes or when
you need explicit per-note operations. The original maximum pattern size and at least one
note are still required.

If the revision is stale, re-read the relevant notes and reconsider the edit.
An error leaves the original file intact. The existing per-pattern writer
serializes same-file changes, while different pattern files remain independent.
You can preflight an actual recipe with the destination instrument afterward:
a pattern can contain valid MIDI notes that this particular instrument cannot
play.

## Reproduce a sparse edit

[Glass Ladder](../examples/glass_ladder_edit.py) generates an original eight-bar exercise and four synthetic WAV
tones locally. Its sampled instrument maps two touch layers and two alternating
takes per key range. The script uses a revision from a bounded instrument page,
then edits the same phrase in two ways. It verifies identical PCM for the two
edited masters and an unchanged backing stem.

```sh
python3 -B examples/glass_ladder_edit.py --nora /absolute/path/to/nora --output ./glass-ladder
```

Use an output directory that does not exist yet. The generated `assets` directory
contains the editable scores, patterns, instrument maps and source WAVs. The
`outputs` directory holds the renders. The numeric receipt reports this
generated example's request byte sizes, excluding handshake and render calls.

In a separate native production check, replacing a two-bar recorded-guitar phrase
with an atomic typed edit took **539 request bytes and 206 request tokens**, versus
**3,177 bytes and 1,649 tokens** for a revision-guarded full-text replacement with
the same PCM output. That is **87.5% fewer request tokens** for this sparse edit.
For this comparison only, successful request objects were serialized as compact
JSON plus a newline and counted independently with `tiktoken 0.12.0` /
`o200k_base`. Both lengths matched the observed request lengths. This measures
the edit calls, not discovery, replies, the whole workflow or billed tokens.
