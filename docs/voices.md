# Invent a Nora instrument with no samples

A source file can turn note events into sound without WAV or FLAC assets:

```text
instrument 1
voice pluck low=40 high=88 attack_ms=3 decay_ms=1150 release_ms=60 brightness=720 variation=210 seed=88191
```

Save as `Amber.nori`. Play with the existing score, bus effects, pattern,
audio export, or read-only preview APIs:

```text
mix 48000 96000
instrument a Amber.nori
note a 0 64 55 duration=9600
note a 12000 64 112 duration=43200
note a 32000 71 91 gain=720 duration=28800
```

Two starting voices: **pluck**, an additive struck-string color with sharper
partials that decay first, and **sub**, a damped fundamental with its second
harmonic. These are synths with their own character, not claims of recorded
nylon strings or a specific bass guitar. Fundamental frequency follows the
note exactly; partials beyond Nyquist are omitted. Velocity changes output
gain and overtone strength. Seed controls the repeatable change between
successive strikes of one instrument alias; same score and seed make the
same samples even on clean import. Notes can overlap independently. An
explicit note duration shortens a voice and fades the end, not the attack.

Only one voice row is allowed in a generator instrument; do not mix a voice
with recorded zones. Existing recorded maps are unchanged. Use another
instrument alias to layer a synth and a sampled note. Direct native Rattle
compilation is not established; use the existing portable projection to
verify on a supported host.

| Setting | Range | Default |
|---|---|---|
| `low`, `high` | MIDI 12–96, ordered | 24, 84 |
| `attack_ms` | 1–160 | 3 |
| `decay_ms` | 20–3800 | 750 |
| `release_ms` | 2–240 | 20 |
| `brightness` | 0–1000 | 500 |
| `variation` | 0–1000 | 120 |
| `seed` | 0–4,294,967,295 | 1 |

An agent can publish a new `.nori` using `nora_library` with create; use
get / replace for editing, nora_inspect for the shape without rendering,
nora_preflight to verify range and resource admission, nora_eval to play it,
and nora_library export/import for the complete sound and song. As before,
the host must enable writes to a trusted assets folder. No program text,
external sample URI, process or script executes. The generator shares the
mixer and render path and holds only live note PCM, not a generated sample
library. Work is bounded by count of requested partial-frames plus existing
session caps. The note renderer processes at most one generated note buffer
at a time inside each job. Float DSP plugins are not involved in these voices.

Pitch bends by cents, modulation lanes, release tied to note-off rather than
a duration-gating fade, general oscillators or patch cables, and physically
modeled guitars are not in this first candidate.

Run `python3 tools/test_native_voices.py /absolute/path/to/nora --out proof`
after building the candidate. The fixture contains an original six-second
phrase; checks zero audio-file reads, two different timbres, note age and
velocity, pitch, seed variation, bounded work, rejected malformed voices,
and exact bytes through a three-text-file pack export/import.
