# Named take reels
Add `reel` to `nora_eval` when different takes live in one WAV. Use
`channels:1` for mono engines. The recipe is still the only instruction that
alters audio. Metadata never creates another render or copies audio data.

    {
      "recipe": "mix 48000 2000\ncue contact_a 20\ncue contact_b 1030\nlayer Foley.wav 0 1000 0 0 in=0 out=1000\nlayer Foley.wav 1000 1000 0 0 in=1000 out=2000\n",
      "channels": 1,
      "reel": {
        "takes": [{"name":"Near","end_frame":1000},{"name":"Far","end_frame":2000}],
        "sources": [{"asset":"Foley.wav","license":"CC0-1.0","reference":"https://example.com/catalog/foley"}]
      }
    }

The version-1 manifest is in `structuredContent.reel`, alongside the
normal WAV handle, channels and format. Each take starts at the previous
end (first at zero) and ends exclusively; takes must span the entire reel.
Markers are recipe cues in the take, with both absolute `frame` and relative
`take_frame`. A marker exactly on a boundary belongs to the following take.
Keep the receipt JSON beside the WAV for handoff; Nora does not embed duplicate
metadata in the WAV or write a second file.

Report actual recipe layers and half-open source crops, not a caller-supplied
list of offsets. Source declarations must map one-to-one to the basenames
actually used; license identifiers and HTTPS references are caller-supplied
attribution, not verified licenses or links. Nora does not fetch references.
To make the footprint unambiguous, reel mode requires explicit `out=`,
no resample or repeated plays, and each layer entirely within a take.
Every take needs at least one layer. There are at most 32 takes and 32 source
declarations; existing recipe limits apply. Invalid metadata fails before a
WAV is published. Ordinary eval remains unchanged.
