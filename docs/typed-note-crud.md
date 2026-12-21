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
