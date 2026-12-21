# Render stems, meter a file, or preview a clip from a shell

These are one-shot native CLI commands for the same scoped media operations
available in the stdio MCP server. They return the same successful
tool-result JSON (including structuredContent) but without a JSON-RPC
handshake or envelope. Failures print a diagnostic to stderr and return a
nonzero exit status. Use two existing, distinct, non-nested directories.

~~~sh
nora stems --assets ./assets --outputs ./results \
  '{"recipe_file":"Song.nora","stems":["Lead","Room","master"],"format":"pcm24"}'
nora meters --assets ./assets --outputs ./results \
  '{"asset":"Take.wav","meters":true,"bins":0}'
nora preview --assets ./assets --outputs ./results \
  '{"asset":"Take.wav","start_frame":4800,"frame_count":9600,"delivery":"artifact"}'
~~~

- Stems uses the same graph and selected-tap order as nora_eval. Omitted buses
  still affect sends and sidechains. Use recipe_file or recipe, not both.
  Do not combine stems with output or reel. Each job returns new WAV basenames
  and reader handles, not a substitute file naming scheme.
- Meters uses nora_analyze with meters:true and a scoped asset or render handle.
  Omit the range to measure the complete file. Integrated LUFS is available
  at 44.1, 48 and 96 kHz; the true-peak field reports unavailable at 44.1 kHz.
- Preview uses nora_preview and the same frame/window, WAV/FLAC and size
  constraints. It accepts an asset basename or a render handle in artifact.
  With delivery:artifact, find the new PCM16 WAV basename in structuredContent.
  Default delivery is audio, with the same bounded base64 WAV content block as
  MCP; it does not create a file.

The new commands use scoped basenames/handles in the supplied roots, not
arbitrary input paths. They do not grant asset writes. The output directory
must allow new WAVs for stems or artifact previews; existing files are never
replaced. Direct CLI is synchronous and does not provide MCP queue or
cancellation notifications. The existing nora eval and nora library
commands work the same way as before.
