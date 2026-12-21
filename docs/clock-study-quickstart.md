# Make and reopen a self-contained Nora project

Use a Nora build that supports indexed `.norie` projects and embedded Markdown.
The older **v0.1.0** binary predates these tools; follow [its quickstart](install.md)
for a plain recipe and WAV. You need Python 3.10+ and a tested Nora executable.
The project generator uses the standard library only by default.

## Create Clock Study

From the Nora source checkout:

```sh
NORA=/absolute/path/to/nora
WORK=$(mktemp -d)
python3 examples/make_clock_study_project.py --nora "$NORA" "$WORK/share"
```

The script uses the existing original, generated Clock Study source to create
a 48 kHz stereo master and package its score, instruments, patterns, recordings,
and liner notes into **Clock-Study.norie**. The generated assets are CC0. No
external samples, model, credentials or recordings are needed.

Open **Clock-Study.norie** in [Nora Studio](https://nora-studio.inlineblock.chatgpt.site/).
Play the embedded 18.5-second mix and open **Notes & credits** in the Master
inspector or More menu. Studio is read-only and keeps the local file in the
browser. It does not rerender the engine's effects.

**Share the one `.norie` file**, not the separate working assets. The generated
`verification.json` is optional evidence: the script independently reopens the
archive from a fresh library, verifies the manifest and every member, re-renders
the score, and confirms the resulting WAV and PCM are identical on that build.
It also exercises read-only MCP inspection, source-credit listing and notes, so
there are no WAV blobs in the small JSON replies. Outputs are never overwritten.

## Reopen, inspect and render

The recipient needs only that one project file and a compatible Nora binary.
Use fresh, distinct, non-nested asset and output directories:

```sh
RECEIVER=$(mktemp -d)
mkdir "$RECEIVER/assets" "$RECEIVER/outputs"
cp "$WORK/share/Clock-Study.norie" "$RECEIVER/assets/"
"$NORA" library --assets "$RECEIVER/assets" --outputs "$RECEIVER/outputs" \
  '{"action":"archive_inspect","name":"Clock-Study.norie"}'
"$NORA" library --assets "$RECEIVER/assets" --outputs "$RECEIVER/outputs" \
  '{"action":"archive_get_notes","name":"Clock-Study.norie"}'
"$NORA" library --assets "$RECEIVER/assets" --outputs "$RECEIVER/outputs" --writable-assets \
  '{"action":"archive_import","name":"Clock-Study.norie"}'
(cd "$RECEIVER/assets/Clock-Study-1.0.0" &&
  "$NORA" eval Clock-Study.nora --out Reopened.wav --format pcm16 --channels 2 &&
  cmp Playback.wav Reopened.wav)
```

`Playback.wav` is the embedded reference; `Reopened.wav` is the new render.
Edit the installed score or patterns, then write future renders under new names.
The package itself stays read-only. Use the [indexed archive format and MCP
reference](indexed-archives.md) for reusable packs, selectively fetching files, or
publishing editions.

The receipt differentiates MCP request and response bytes and excludes
initialization and audio payloads. For actual `o200k_base` counts, add
`--count-tokens` with `tiktoken` installed; this optional step may fetch the
encoding table if it is not already cached. It counts exact request and reply
messages, not billable tokens, system prompts, or audio.
