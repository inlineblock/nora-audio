# Check a recorded sample before mapping its root

Use nora_analyze with a pitch object to estimate the dominant pitch of one
channel. It does not change the sample, its instrument or any other file.

    {"asset":"Clarinet.wav","pitch":{"declared_midi":60}}

If you provide a declared root, the tool compares it after measurement; it does
not use your declaration or the filename to choose the measured note. Read
nearest_midi, hz, evidence_windows, spread_cents and comparison. A mismatch
near an octave is reported as octave_mismatch rather than as a different key
choice. Confirm the sample zone's playback range before changing its root.

Analyze channel 0 (left) or 1 (right); do not fold a stereo take if its channels
have opposite phases. For percussion or a sound that shouldn't have a single
root, use pitch.kind = unpitched. This explicitly exempts it and emits no
guessed MIDI note.

    {"asset":"Clarinet.wav","start_frame":9600,"frame_count":48000,"pitch":{"channel":0}}

Set both window fields in source frames to select a known sustained section.
If the attack has competing periods, the tool returns ambiguous instead of
a plausible wrong octave. The default selects up to the first 1.4 seconds of
audio. The selected PCM window is bounded; FLAC still validates integrity
across the file and may take longer on a longer input. Pitch estimates are for
single notes roughly between the lowest standard piano A and high C7, not for
chords, percussion, or all samples. Ambiguous roots do not change an instrument.
The old waveform/meter analysis remains unchanged without pitch options.
