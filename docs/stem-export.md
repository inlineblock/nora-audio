# Export selected stems

Pass your original recipe to Stdio MCP's **nora_eval** and add
\`"stems":["Piano","Drums","Room","master"]\`. Render only the buses you
need to deliver. Omit \`output\` and \`reel\` when selecting stems.

- A named tap is after its own bus effects and child routes, and before
  the parent bus's effects or any later summing. No source is muted or
  removed. A kick can still drive the piano compressor without being
  printed in the piano WAV. An explicitly authored wet/return bus can
  be exported separately; the engine does not invent a send or separate
  a wet stage from the same track's configured dry/wet mix.
- \`master\` taps the usual final master. A stem is not a new final mix.
  Do not add a subgroup alongside its own children. Disjoint inputs at
  a linear sum can reconstruct that sum to normal export rounding if
  none clip. Do not expect separately quantized stems to reproduce
  nonlinear processing, limiting or other effects on their shared
  destination.
- Each WAV starts at frame zero and keeps all authored duration and
  tails, with the same rate, channels and format. Use \`"format":"pcm24"\`
  for integer production interchange or \`"format":"float32"\` for
  intermediate headroom. Nothing changes the project or its sources.
  Stems are returned in request order. Use the standard asset handle
  in inspect, preview, compare or analyze.
- Use **nora_preflight** with the same \`recipe\`, \`format\`, \`channels\`
  and \`stems\` for exact \`output_wav_bytes\` (all WAV headers and any
  padding included), an encoder block-buffer upper estimate, and
  normal graph/work estimates. Existing \`output_pcm_bytes\` remains the
  PCM size of one file. A request may select up to the project's
  admitted bus count (64 max) with a 2 GiB cap on combined WAV sizes.
- One graph pass shares source decoding, rendering and effects state.
  Only selected blocks are encoded and written. The engine stages all
  files privately, closes/syncs them and checks cancellation before
  publishing any final name. Final files never overwrite an existing
  file; a normal failure rolls back this request's published names.
  Directory visibility to another process during linking or sudden
  machine loss is not group-transactional. The MCP response never
  reports a partial set. A cancel after commit cannot undo success.

Reproduce using generated test samples, no licensed recordings:

\`\`\`sh
python3 tools/test_mcp_stems.py --nora /path/to/nora
\`\`\`
