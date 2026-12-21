# Finding and auditioning Nora samples via MCP

## Find source recordings

Use `nora_assets({ "limit": 32 })`. The reply's `structuredContent.assets`
contains only sorted, flat basenames. Pass `next_after` as `after` for the
next page, until it is null. This is a live directory view, not a snapshot:
if a new name sorts behind the current cursor, start a fresh scan to see it.

Discovery reads directory metadata only, ignores symlinks, hidden entries,
directories, and files larger than the 512 MiB container cap, and doesn't read or
validate WAV contents. It scans at most 16,384 directory entries and returns
up to 64 names per page. Use `nora_inspect` or `nora_analyze` to validate and
measure a listed source.
Source renders still obey their separate encoded and decoded working-set budgets.

## Sweep from one recipe

`nora_sweep` takes one ordinary recipe plus zero-based layer fields and typed
integer rows. It never takes an interpolated path, string field, expression,
or command. For example:

```json
{
  "recipe": "mix 48000 24000\nlayer pads.wav 1000 1000 0 0 in=200 out=6200\n",
  "vary": [
    {"layer": 0, "field": "start_frame"},
    {"layer": 0, "field": "gain_milli"}
  ],
  "variants": [[2000, 750], [3500, 950], [5000, 1100]]
}
```

Allowed fields are `start_frame`, `gain_milli`, `pan_milli`,
`source_in_frame`, `source_out_frame`, `fade_in_frames`, and
`fade_out_frames`. Source frames use the input clock and the out frame is
exclusive; other times use the mix clock. Signed gain_milli ranges from -4000 to 4000, so a negative value inverts polarity. A linked crossfade's starts and
fades cannot be swept. Input recordings, mix rate, and mix length are fixed
for the entire sweep. A request may vary up to 12 fields over 32 rows, with
at most 2,880,000 total output frames and the same source/cache/work limits as
`nora_batch`.

Effects can be targeted alongside layer fields in the same row. Use the
case-sensitive bus name and the zero-based index among that bus's effects:

```json
{"bus":"Wide","effect":0,"field":"frequency_hz"}
{"bus":"Wide","effect":1,"field":"transition_start_frame"}
{"bus":"Near","effect":0,"field":"transition_start_frame"}
```

`frequency_hz` takes integer hertz and applies to lowpass, highpass and EQ
(10 Hz to below Nyquist). `transition_start_frame` and
`transition_end_frame` apply to a rising or falling
[reusable gain curve](bus-graph.md#reusable-gain-curves). Sweep both sides
with the same values if you want to preserve the complementary split.
Rows cannot target file paths, bus routing, a curve's name or knots, or
change an effect kind. A row that moves both frame endpoints is validated
after both values are applied.

Invalid parameter shapes, formats, or ranges fail before publishing output.
Source-dependent checks, such as a crop extending past a real recording, can
still fail on a particular take. The structured result has indexed receipts
and errors in row order, no audio bytes. Repeating a sweep over the same
recordings yields the same PCM but creates new immutable output handles.

## Compare and analyze

`nora_compare` normally uses the same `start_frame` for both handles.
Optionally specify `b_start_frame` to align takes at different positions on
the same sample rate. This changes the audition window, not the masters.
Peak/sample-rate and optional RMS matching are not a claim of LUFS matching.

Both `nora_preview` and `nora_compare` default to `delivery:"audio"`: a
standard MCP `audio` block whose `data` is base64 inside the JSON-RPC transport,
not in a text content block. Whether the model or UI receives audio natively
depends on the client. MCP binary resources also use base64 when read, so
switching to the resource protocol alone does not remove transfer overhead.

Choose `delivery:"artifact"` to stage a bounded audition without sending its
audio bytes in the reply. Preview returns one new WAV receipt; compare returns
two receipts in `structuredContent.auditions`, A then B. The new files are
bounds-checked, immutable and in the configured output directory like other
renders. They can contain up to four seconds per clip, and are byte-identical
to inline audio where the same window fits the tighter inline cap. A trusted
local host can play the files directly; an MCP client can
ask for an inline preview of a returned handle starting at frame 0. Artifact
mode is not an HTTP/download URL, a client player, or an audio streaming
transport. It still writes the new WAVs, so use inline mode when you want to
listen now and your client supports it.

`nora_analyze` accepts exactly one of `asset` (basename) or `artifact`
(handle). It reports the whole clip unless both `start_frame` and
`frame_count` are given. The response has no samples or audio blocks.

- `bins`: 0 to 64 per channel, default 32. A waveform row is
  `[channel, start_frame, end_frame, min_pcm, max_pcm]`.
- `rail_limit`: 0 to 32 positions, default 8. A position is
  `[channel, frame]`. Rail samples are possible clipping, not proof of it.
- `meters:true`: add true peak and integrated loudness where supported.
  The meter window is at most 480,000 frames. Unsupported rates return a
  reason instead of fabricating a value. Loudness is null if the selected
  window is too short or no blocks pass its gates.

Waveform and rail frame positions are absolute within the source or rendered
artifact. Channel energy is serialized as a decimal string to retain integer
precision. This is offline clip analysis, so a range starts with fresh
filter state, not with the rest of the material's preroll.
