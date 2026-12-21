# Rainlight Crossing
A short original electronic cue in four gestures: crosswalk, answer, shelter, home. A dotted pulse in 6/8, a line that bends gently into its top notes, and a counterline that falls away before the last root. The dry low rail and footsteps stay distinct from a shared, moving distance return.

Rainlight-Crossing.nora is the entry. Render it at 48 kHz stereo PCM16 alongside the five .nori and five .norn source files, or open the self-contained project archive with a compatible Nora runtime. The complete archive includes its reference WAV. See RIGHTS.md for licenses. This example does not use prerecorded loops or rely on network assets.

## Reproduce
Use a current [native Nora source build](../../docs/install.md), not the
historical v0.1.0 binary. Start Nora's [stdio MCP server](../../docs/agent-quickstart.md)
with this folder as its asset root and a separate existing output directory:

    /absolute/path/to/nora mcp --assets /absolute/path/to/examples/rainlight-crossing --outputs /absolute/path/to/renders

After initialization, call `nora_eval` with these arguments:

```json
{"recipe_file":"Rainlight-Crossing.nora","output":"Rainlight-local.wav","channels":2,"format":"pcm16"}
```

This score uses the bounded streaming renderer. The ordinary dense CLI
`eval` hits its whole-session voice-work limit on this example.

Or import the adjacent `Rainlight-Crossing.norie` with
[`archive_import`](../../docs/indexed-archives.md), then render the installed
entry. The archive carries the same eleven source files plus its embedded
master. The standalone viewer is read-only; use native Nora to regenerate
the master or edit the entry.

The archive SHA-256 is
`97b548731361d702d7b4d244eac35ee4a03d5e5203d820a9ba077c991eceea4f`.
The included master and independent cold native rerender have the same WAV
SHA-256, `6dd6de2a360d4767e7f2723fce781700d428e2a602436072f94f39aad82a4637`.
This is a short functional example. PCM equality is not a listening review.
