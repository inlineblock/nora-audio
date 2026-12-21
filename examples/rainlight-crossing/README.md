# Rainlight Crossing
A short original electronic cue in four gestures: crosswalk, answer, shelter, home. A dotted pulse in 6/8, a line that bends gently into its top notes, and a counterline that falls away before the last root. The dry low rail and footsteps stay distinct from a shared, moving distance return.

Rainlight-Crossing.nora is the entry. Render it at 48 kHz stereo PCM16 alongside the five .nori and five .norn source files, or open the self-contained project archive with a compatible Nora runtime. [Download portable edition 1.0.1](Rainlight-Crossing-1.0.1.norie). It contains the
original reference WAV, the complete score and its instruments, and
[embedded Notes and licenses](Notes.md). It does not use prerecorded loops
or network assets. The [original 1.0.0](Rainlight-Crossing.norie) download
is unchanged. See [RIGHTS.md](RIGHTS.md) for the music and source terms.

## Reproduce
Use a current [native Nora source build](../../docs/install.md), not the
historical v0.1.0 binary. Start Nora's [stdio MCP server](../../docs/agent-quickstart.md)
with this folder as its asset root and a separate existing output directory:

    /absolute/path/to/nora mcp --assets /absolute/path/to/examples/rainlight-crossing --outputs /absolute/path/to/renders

After initialization, call `nora_eval` with these arguments:

```json
{"recipe_file":"Rainlight-Crossing.nora","output":"Rainlight-local.wav","channels":2,"format":"pcm16"}
```

Or run the streaming CLI from this directory, with a fresh output name:

    /absolute/path/to/nora eval Rainlight-Crossing.nora --out Rainlight-local.wav --channels 2 --format pcm16

On current source, the CLI and single MCP render use the same streaming
path. Either reproduces the reference master.

Or import 1.0.1 with [`archive_import`](../../docs/indexed-archives.md), then
render the installed entry. The [canonical 1.0.1 manifest](MANIFEST-1.0.1.txt)
lists the eleven original source files, the same reference master, and
Notes.md. The standalone viewer plays the embedded master and shows its
notes; use native Nora to edit the score or regenerate its master.

- 1.0.1 archive SHA-256: `c669ec551cb2340ffa53074700acebe81abd91f4d3662f0f81ab12fb737faf34`.
- Original 1.0.0 archive SHA-256: `97b548731361d702d7b4d244eac35ee4a03d5e5203d820a9ba077c991eceea4f`.
The included master and independent cold native rerender have the same WAV
SHA-256, `6dd6de2a360d4767e7f2723fce781700d428e2a602436072f94f39aad82a4637`.
This is a short functional example. PCM equality is not a listening review.
