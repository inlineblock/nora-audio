# Indexed Nora packs and projects

This is storage and delivery, not a new audio decoder. Indexed archives
use the same cooperative writer gate as single-resource library edits.
The Studio reader is validated separately before public publication.

- `.norp`: a reusable library pack, no required playback entry.
- `.norie`: an editable project with one scoped `.nora` entry. It may carry
  a native-rendered WAV or FLAC playback master. Use this embedded master for
  direct, seekable playback instead of trying to reconstruct native DSP on a
  Studio browser. Its sound is only as final as the author-supplied master.
- Both use one indexed v2 format, one common stream path and the same resource
  kind/extension, dependency and rights checks. Existing v1 pack operations
  are unchanged; use the indexed operations to make deliberately v2 files.

## Binary layout

All offsets are zero-based file offsets. Integers are unsigned 64-bit little
endian. Validate multiplication/addition before allocation or seeking, and
validate a member's range before exposing it to decoding or download.

1. Eight bytes ASCII `NORAIDX2`.
2. Resource bodies, without compression, packed contiguously in member order.
3. Canonical UTF-8 manifest including its last LF, one resource row per
   index record in the same order.
4. Sorted table of fixed 128-byte records:
   - Bytes 0–95: existing Nora portable ASCII basename, right-padded with
     zero bytes, or all 96 bytes occupied. Names must match exact case
     when resolving a reference; sort/duplicate detection uses ASCII
     lowercase to avoid case collisions. This inherits the existing
     96-byte Nora resource grammar across engine, packaging, and viewer.
   - Bytes 96–103: body offset.
   - Bytes 104–111: body size, positive.
   - Bytes 112–119: FNV-1a 64-bit body checksum (numerical value LE).
     This is a consistency check, not a signature or authority claim.
   - Bytes 120–127: all zero. Reject nonzero.
5. Final 48 bytes: `NORAEND2` then five unsigned 64-bit fields:
   `indexOffset, count, manifestOffset, manifestLength, entryIndex`.
   Index count is positive; the file ends immediately after this footer.
   `entryIndex` is `UINT64_MAX` for packs; otherwise it points to the
   exact project entry. The first body begins at offset 8. All bodies
   end at `manifestOffset`. The manifest ends at `indexOffset`, and the
   index ends at the start of the footer.

Manifest header is one of:
```text
pack 2 Kit 1.0.0
project 2 NightMix 1.0.0 Session.nora
project 2 NightMix 1.0.0 Session.nora master=Preview.wav
```
Either header may end with optional `notes=FILE.md` (after the master if
one is declared). Include exactly one sorted row `notes FILE.md`, using the
same exact-case scoped basename. The embed is nonempty UTF-8 Markdown up to 32 KiB
(the normal text resource limit), and can contain descriptions, liner
notes and credits. No required fields or theme; absence means no notes.
The original bytes survive export and install, including line breaks.
The notes row can declare its own LICENSE ORIGIN as for other text rows.
Text is untrusted and is never executed. A viewer must render a safe
Markdown subset, disable active HTML and remote images, and not fetch links
automatically. Do not distribute private text accidentally.
Existing no-notes files still open unchanged. Deploy a reader that understands
this optional member before publishing a new notes-bearing archive to it.

An archive basename is its manifest identity, optionally followed by
`-VERSION`, plus the correct extension. Versioned replacements always use
the latter, so different editions can live in one root.
The named entry and master must be in the index. Use one row with role
`master` for the exact master name, with explicit LICENSE ORIGIN.
An audio row requires `ROLE NAME LICENSE ORIGIN`. Text rows may also
declare rights, for example:

```text
pattern Cadence.norn
instrument Kit.nori
master Preview.wav CC-BY-SA-4.0 Exact credited source or author
song Session.nora CC-BY-SA-4.0 Exact credited source or author
sample kick.flac CC0-1.0 Original source recording
```

Manifest names are already sorted by ASCII-folded basename; the builder
rejects collisions or out-of-order membership instead of loading the
whole manifest to sort it. The builder normalizes whitespace and drops
source manifest comments. Body data is unchanged. Rights are preserved as
data, not treated as proof of ownership. The indexed format neither
encrypts media nor grants a new license. Imported `MANIFEST.txt` keeps the
ledger intact.

## MCP: use `nora_library`

| Action | Options (plus `name`) | Result |
| --- | --- | --- |
| `archive_create` | `manifest` (scoped UTF-8 .txt in assets) or inline `text` | New file in the asset root, never replace; use a higher version with a scoped manifest to save an edited install |
| `archive_inspect` | optional `member`, `members`, or `retired:true` | Local revision and indexed metadata, or a selected reuse plan. No audio is returned. |
| `archive_members` | `offset` default 0, `limit` default 32, max 64 | Data-free member page + `next_offset` |
| `archive_get_notes` | none | `{name,bytes,text}` from the declared and checksummed Markdown only; no files written |
| `archive_extract` | `member`, exact scoped name | Checksummed selected member written to outputs, no overwrite |
| `archive_export` | none | Checksummed whole archive written to outputs, no overwrite |
| `archive_import` | none for full import; `members` with `revision` for selected reuse | Reopen in a new directory, or attach selected dependencies to the current root |
| `archive_replace` | current `revision` and one of `manifest` or `text` | Validate and publish strictly newer `NAME-VERSION.norp/.norie`, no overwrite. Previous version stays. |
| `archive_retire` | current `revision` | Move one edition into this root's private retirement folder. |
| `archive_restore` | retired `revision` | Move that edition back, only if the active name is free. |

For a short manifest, an agent can pass its UTF-8 contents directly in
`text`. Send either `text` or the existing `manifest` basename, not both.
Inline text must fit within the same MCP request framing and host manifest
limits. For a larger manifest, use the scoped .txt file. Both inputs use the
same parser, order, dependency and rights checks; a matching manifest writes
the same archive bytes. Inline text is not saved as a separate resource.

## Save an edited portable copy as a newer edition

After `archive_import`, start the next tool session with its returned
directory as assets. Edit the resources there. Use `archive_create` with
`manifest:"MANIFEST.txt"` and a higher `version` to save a new archive
under the exact `NAME-VERSION.norp` or `NAME-VERSION.norie` filename.
For example, `{"action":"archive_create","name":"NightMix-1.0.1.norie","manifest":"MANIFEST.txt","version":"1.0.1"}`
promotes an installed NightMix 1.0.0 manifest. The new archive uses the
edited resources and preserved rights rows. This doesn't edit the old manifest,
original archive or previous install. It doesn't need a copy of the original
archive in the working root. If you edit music or processing, render the
edited recipe again. Inspect the declared master in the working root and use
`nora_library replace` with its current `revision` and the new render's
`artifact` handle before calling `archive_create`. Reuse the manifest's master
basename and check the rights and notes still describe the new edition.

The archive builder checks declared members and rights, not whether the playback
master matches the edited arrangement. For a master exported by Nora, verify
the saved archive before sharing. From the matching source checkout, run the
[native cold-master verifier](../tools/verify_generated_project_master.py):

    python3 -B tools/verify_generated_project_master.py --nora /absolute/path/to/nora --archive /path/to/NightMix-1.0.1.norie

The verifier imports into a fresh directory and rerenders the score using the
embedded WAV's format and channel count. It exits nonzero if they differ and
never alters the input archive. Use this byte-for-byte check for native WAV
masters, not externally mastered audio. Check distribution rights separately.

Use `archive_replace` when you instead have the current archive and matching
new manifest in the same root and need that archive's revision guard.

Use the revision from `inspect` or `archive_inspect` with the exact name.
It is a local stale-write guard built from opened-file metadata, not a
content digest, signature, or permission. Inspect again after a copy or
move. For a retired edition, use `archive_inspect` with `retired:true`.
A replacement keeps the selected archive's identity and advances its
version relative to that edition. A version's canonical and base names share
one reservation, even while that edition is retired. A retirement changes only the archive,
not its installed directories, dependent editable assets or exports.
No hard deletion is exposed here, and v1 mutation tools do not modify an
indexed archive.

To recover an edition without remembering its exact name, use library
list with retired:true and optional kind:pack or kind:project. The same
after, limit and q options give bounded pages of retired basenames.
Normal list still shows active resources only. Use archive_inspect with
the chosen name and retired:true to get its fresh revision, then
archive_restore. Listing reads only names and file metadata in the
retirement directory, not the active library, audio, rights or notes.
A missing directory is empty. A page check can be cancelled; it does not
hold a write reservation.

`archive_inspect` with a `member`, each `archive_members` item and the
`archive_extract` receipt include `role` and `rights`. Rights are either
`null` (undeclared), or declared license and origin. To credit a specific
creator, end the origin with ` | creator=Name`. For example,
`sample Snare.wav CC0-1.0 https://example.org/hit | creator=April Chen`
returns `"rights":{"license":"CC0-1.0","origin":"https://example.org/hit","creator":"April Chen"}`.
Existing origins remain free text; Nora does not guess a creator or verify
the claims. Common local paths, contact details and private links produce
`redacted:true` in place of sensitive fields. The stored manifest does not
change. Do not publish it without review. Treat credit strings as untrusted data.

Member pages can finish early to keep the item list within 16 KiB. Resume
at `next_offset` until it is null. These pages seek into the sorted manifest
and index without reading the audio or returning the whole ledger.

Use `inspect` to discover a `.norie` project or either version of `.norp`.
It probes the format on the same open file. Indexed archives return the
`archive_inspect` summary plus
`format:2` and `browse:"archive_members"`. `get` directs you to these
indexed actions instead of reading a large bundle into memory. Version 1
packs still use the original checked member list and manifest text.

## Reuse selected resources in an open project

Stage the immutable v2 pack or project in the current asset root. Use
`archive_inspect` with `members` (a list of exact instrument, effect,
pattern or audio basenames) to plan that selection and its recording
dependencies. The same `offset`/`limit` page controls apply. Planning
does not publish files; it reports revisions, scoped names and checksums, bytes
to copy, and whether exact existing files can be reused. Nora compares matching
payload bytes on disk before reporting reuse. A page can repeat that work. These
cancellable plans use the render workers, leaving the small metadata lane open
unless an ordered write is waiting. Inspect individual source records for redacted
rights details. Selected recordings use the same format and size checks as other
loose WAV/FLAC resources.

If a new recipe will play a standalone WAV or FLAC from this archive directly
with `layer`, include that exact audio basename in the selection. Merely keeping it in the
same archive does not make it an instrument or effect dependency. If creating
the recipe returns `missing library resource`, check the recipe's declared
files against the planned members, attach the missing authorized resource at
the current archive revision, then retry. Nora does not publish the incomplete
recipe.

Use `archive_import` with the same `members` and the plan's archive
`revision` to attach those resources to the current root. It rechecks
destination state rather than trusting the plan as permission. Matching existing
bytes are reused, not copied. A conflicting basename, different bytes, known
provenance disagreement, source change, or invalid dependency aborts before
publication. User-authored manifest files and unrelated recordings are never
overwritten. Exact claims from the source archive are retained in the root's
private source-rights records; provenance data isn't a grant of rights.

The importer stages privately, then publishes no-overwrite files one by one
with recordings before their referring instrument or effect. Each filename is
atomic, not the entire flat root. Cancellation before the commit leaves no
new files. A publication failure rolls back files created by that request,
not pre-existing resources. As for other Nora writers, use trusted roots and
restart/inspect an orphaned writer lock after an abrupt process exit. Import
without `members` still opens a full independent archive directory.

### Carry source credits into a new archive

A selected attachment keeps the original checked claim in the asset
root. To include that claim in a new pack or project, write a manifest
row such as sample Brushes.wav attached-rights. The member role and
exact file bytes must still match. Nora writes the original canonical
row into the new archive; it leaves the working manifest untouched.
This works after removing the earlier pack, and does not package
anything you did not explicitly declare. The usual full license and
origin row still works when you are declaring the rights yourself.

Use audio nora_library inspect to see whether a retained claim is
current for the on-disk bytes. `rights_preserved:true` means an attach
kept the supplied declarations; neither result verifies a license,
creator or permission to share. The typed preview still redacts some
private origin details. The new archive carries the original raw claim,
so review it before distributing the file.

Archive summaries include `notes` only when the archive declares notes.
This is the scoped Markdown basename, never the content. Call
`archive_get_notes` only when you want the whole Markdown text (no other
media is read). After import or extraction, use normal `get` on a scoped
`.md` in that asset root. Pre-existing archives need no notes, including
the original v1 pack format.

All metadata-only requests are read-only; writes require existing host
`--writable-assets`. Requests carry short filenames or cursors, no blobs.
Read-only opens use the stable file descriptor and bounded metadata. Full
validation checks that the canonical manifest and every indexed entry
agree, hashes every copied body, and verifies declared references.
An audio path is only signature-checked at this layer, not decoded.
Metadata preview isn't full validation.

Transport uses the existing MCP queue. Unrelated asset/output directory
pairs can build/install concurrently. On the same root, create/import
use the existing whole-library transaction; they fail closed rather than
race edits, pack install or delete. After a project is immutable, separate
processes can inspect, extract, or export it independently. Output files
publish via an atomic no-replace hard link from private staging.
Whole installs publish by rename behind cooperative library locking and
never overwrite an existing path under that policy. Keep host-selected
roots trusted and do not mix a writer that ignores the root lock. The
older v1 code is still available for its existing pack clients. Versioned
replacements, retirement and restoration use the same cooperative
writer gate, never remove installed directories and refuse collisions.

The archive has no v1 48 MiB/128-member/16 MiB audio cap. Host safety
defaults: `NORA_ARCHIVE_MAX_BYTES` 64 GiB,
`NORA_ARCHIVE_MAX_MEMBERS` 65,536,
`NORA_ARCHIVE_MAX_MANIFEST` 32 MiB. Operators can override any of these
with positive integer values. Metadata lines are bounded to 4 KiB.
Existing scoped naming and instrument/pattern/effect text parser validation
remain. A large .nora project file is retained and checked for references
and UTF-8 incrementally, even when it cannot yet render under the native
request-size limit. Recipe lines are bounded to 64 KiB. Published resource data can be much larger than
the current native renderer's per-job decode limit. Packaging does not
raise that renderer limit. Use a sensible per-root volume quota/free
reserve; on an I/O or ENOSPC error, private output is discarded.
