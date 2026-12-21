#!/usr/bin/env python3
"""One stock-clock/generated-note session with a transport cancellation boundary."""

from fractions import Fraction
import json
import os
from pathlib import Path
import tempfile
import wave

from test_mcp_responsive import cancel, success, tool, transaction, verify_wavs

NORA = Path(os.environ["NORA"]).resolve()
TONE = """instrument 1
voice pluck low=36 high=84 attack_ms=3 decay_ms=3800 release_ms=61 brightness=810 variation=200 seed=73
"""
TEMPO = [(0, 625000), (480, 454545), (900, 700000)]
PATTERN = [(0, 45, 71, 180), (80, 52, 100, 141), (176, 57, 82, 110)]
TIMELINE = "mix 48000 130000\ninstrument a Tone.nori\n"
CLOCK = "clock 480\ntempo 0 96\ntempo 480 454545us\ntempo 900 700000us\n"


def frame(tick, rate):
    end = [t for t, _ in TEMPO[1:]] + [tick]
    us = sum(max(0, min(until, tick) - start) * dt for (start, dt), until in zip(TEMPO, end))
    return int(Fraction(us * rate, 480 * 1_000_000) + Fraction(1, 2))


def roundtrip(root):
    a = root / "assets"
    (a / "Tone.nori").write_text(TONE)
    (a / "Line.norn").write_text("pattern 1 160\n" + "".join("note %d %d %d %d\n" % note for note in PATTERN))
    compact = TIMELINE + CLOCK + "pattern a Line.norn tick=410\n"
    # Independent integer-rational time oracle. Gates cross both tempo changes.
    notes = [
        (frame(410 + 3 * t, 48000), k, v,
         frame(410 + 3 * (t + duration), 48000) - frame(410 + 3 * t, 48000))
        for t, k, v, duration in PATTERN
    ]
    expanded = TIMELINE + "".join("note a %d %d %d duration=%d\n" % note for note in notes)
    outs = [
        tool(11, "preflight", recipe=compact),
        tool(12, "eval", recipe=compact, output="compact.wav"),
        tool(13, "eval", recipe=expanded, output="expanded.wav"),
    ]
    out, files, _ = transaction(root, outs)
    assert set(out) == {0, 11, 12, 13}
    work = success(out, 11)
    assert work["assets"] == work["input_read_bytes_est"] == work["decoded_audio_bytes_est"] == 0
    assert work["voice_work_units"] > 0
    assert all(success(out, i)["statistics"]["clipped_samples"] == 0 for i in (12, 13))
    hashes = verify_wavs(files, {"compact.wav": 130000, "expanded.wav": 130000})
    assert hashes["compact.wav"] == hashes["expanded.wav"]
    with wave.open(str(root / "outputs" / "compact.wav"), "rb") as wav:
        start, *_ = notes[0]
        assert not any(wav.readframes(start))
        assert any(wav.readframes(240))
    return hashes["compact.wav"], notes


def canceled_sweep(root):
    a = root / "assets"
    (a / "Tone.nori").write_text(TONE)
    (a / "Long.norn").write_text("pattern 1 480\nnote 0 45 17 3000\nnote 6 52 20 3000\nnote 12 57 22 3000\n")
    song = "mix 96000 380000\ninstrument a Tone.nori\n" + CLOCK + "pattern a Long.norn tick=0\n"
    valid = TIMELINE + "note a 8000 51 75 duration=19600\n"
    replies, files, elapsed = transaction(
        root, [tool("voice-sweep", "sweep", recipe=song, format="pcm24",
                    vary=[dict(layer=0, field="gain_milli")], variants=[[155], [165], [175]])],
        [cancel("voice-sweep"), tool(52, "preflight", recipe=valid),
         tool(53, "eval", recipe=valid, output="survived.wav")],
        after_stage=True,
    )
    assert set(replies) - {"voice-sweep"} == {0, 52, 53}
    if "voice-sweep" in replies:
        canceled = replies["voice-sweep"]
        assert "cancel" in str(canceled).lower() and (
            canceled.get("error") or canceled.get("result", {}).get("isError")
        ), canceled
    assert success(replies, 52)["voice_work_units"] > 0
    assert success(replies, 53)["statistics"]["clipped_samples"] == 0
    hashes = verify_wavs(files, {"survived.wav": 130000})
    return hashes["survived.wav"], elapsed


def main():
    with tempfile.TemporaryDirectory(prefix="nora-clock-voice-") as d:
        root = Path(d)
        one = root / "parity"
        two = root / "cancel"
        for path in (one, two):
            (path / "assets").mkdir(parents=True)
        compact, notes = roundtrip(one)
        kept, elapsed = canceled_sweep(two)
        print(json.dumps(dict(
            exact_pcm_sha256=compact, notes_frames=notes, survivor_sha256=kept,
            canceled_after_actual_stage=True, canceled_publications=0, elapsed_ms=elapsed), indent=2))


if __name__ == "__main__":
    main()
