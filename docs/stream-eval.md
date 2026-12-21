# Render a long editable arrangement

Use the ordinary MCP `nora_preflight` and `nora_eval` calls with the same
score text, output format and channel count. No flag selects the renderer.
The single-eval path writes WAV blocks continuously and publishes the
complete file only at the queue's commit boundary. Cancellation before
that boundary removes the private staged file, not another job's output.

Preflight estimates source input and resident decode bytes, voice work and
peak state, summed process work, and bus slab bytes. These are admission
estimates, not evidence of decoded PCM or loudness. FLAC preflight reads
headers only and adds the upper bounds on index memory and first-pass work.

Single eval uses a bounded audio stream for both large WAV and supported
native FLAC (mono/stereo PCM16 or PCM24, 8–96 kHz). Nora checks all FLAC frame
CRCs once on the opened descriptor to build its frame index, then reads only
the frame ranges that the mix needs, including resampling support and room
inputs. A shared eight-frame cache helps repeated and overlapping ranges.
PCM24 stays exact through decoding. The decoder rejects invalid samples,
trailing bytes and a changed source before publication, and accounts for
index memory, compressed read bytes and predictor work. Existing encoded
asset/container and timeline admission bounds still apply. Use
`nora_analyze` with an explicit frame range for long results; FLAC audition and
analysis keep only the selected PCM while checking the complete stream.

Single CLI `eval` also uses this renderer. Run from the directory containing
the assets, using a fresh output filename:

    /absolute/path/to/nora eval Score.nora --out Fresh.wav --format pcm24 --channels 2

Both entry points use the same single-render resource planning. The CLI
keeps its explicit local input/output paths; the MCP server still uses
its configured asset root and opaque output handles. Neither overwrites
an existing output. No flag enables streaming. The batch and sweep work
limits and behavior are unchanged. MCP requests remain individually
cancellable. A forced process termination may leave a private CLI staging file.

To preserve the master and edit inputs together, create an indexed v2
`.norie` project (see [Indexed Nora packs and projects](indexed-archives.md)).
Archive member pages and selected extraction do not decode the audio.
A reused `.norp` indexed pack shares the same wire format. Pattern page edits
carry the read revision; archive snapshots and imports share the resource
library's exclusive-writer handshake with active pattern edits.

The portable builds compile a Rust projection of the checked-in Rattle source. They do not validate direct Rattle compilation.
