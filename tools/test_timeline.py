#!/usr/bin/env python3
"""Black-box timeline and sample-clock tests. NORA=/path/to/nora python3 tools/test_timeline.py"""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


BINARY = Path(os.environ["NORA"]).resolve()


def write_wav(path, samples, channels=1, rate=48000):
    with wave.open(str(path), "wb") as output:
        output.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(struct.pack("<%dh" % len(samples), *samples))


def evaluate(root, frames, lines, error=None):
    recipe = "mix 48000 %d\n%s\n" % (frames, lines)
    (root / "test.nora").write_text(recipe)
    output = root / "test.wav"
    result = subprocess.run([str(BINARY), "eval", "test.nora", "--out", output.name],
                            cwd=root, capture_output=True, text=True, timeout=5)
    if error:
        assert result.returncode and error in result.stderr, (recipe, result)
        assert "panic" not in result.stderr.lower() and not output.exists(), result
        return
    assert not result.returncode, (recipe, result.stderr)
    assert json.loads(result.stdout)["frames"] == frames
    with wave.open(str(output), "rb") as rendered:
        assert (rendered.getframerate(), rendered.getnframes(), rendered.getnchannels()) == (48000, frames, 2)
        samples = struct.unpack("<%dh" % (2 * frames), rendered.readframes(frames))
    output.unlink()
    return list(zip(samples[::2], samples[1::2]))


def mono(samples):
    return [(value, value) for value in samples]


def check_edits(root):
    write_wav(root / "stereo.wav", [1, -1, 2, -2, 3, -3, 4, -4], 2)
    write_wav(root / "a.wav", [6000] * 8)
    write_wav(root / "b.wav", [-3000] * 8)
    write_wav(root / "ramp.wav", [300 * frame for frame in range(10)])
    cropped = evaluate(root, 5, "cue HIT 2\nlayer stereo.wav @HIT 1000 0 0 out=3 in=1")
    assert cropped == [(0, 0), (0, 0), (2, -2), (3, -3), (0, 0)]
    assert evaluate(root, 1, "layer stereo.wav 0 1000 0 0 in=3") == [(4, -4)]
    assert evaluate(root, 2, "layer stereo.wav 0 1000 0 0 out=2") == [(1, -1), (2, -2)]
    assert evaluate(root, 8, "layer a.wav 0 1000 0 2:3") == mono([0, 3000, 6000, 6000, 6000, 4000, 2000, 0])
    assert evaluate(root, 8, "layer a.wav 0 1000 0 2") == evaluate(root, 8, "layer a.wav 0 1000 0 2:2")

    pair = "layer a.wav 0 1000 0 0\nlayer b.wav 4 1000 0 0 xfade=4"
    assert evaluate(root, 12, pair) == mono([6000] * 5 + [3000, 0] + [-3000] * 5)
    chain = pair + "\nlayer a.wav 8 1000 0 0 xfade=4"
    assert evaluate(root, 16, chain) == mono([6000] * 5 + [3000, 0, -3000, -3000, 0, 3000] + [6000] * 5)
    assert evaluate(root, 128, "layer a.wav 0 1000 0 0 plays=128 out=1") == mono([6000] * 128)
    # The stream schedules real intervals. A total of 129 plays has no
    # reason to fail the old 128-layer accumulator admission.
    path = "layer a.wav 0 1000 0 0"
    assert evaluate(root, 1024, path+" plays=128\n"+path) == mono([12000]*8+[6000]*1016)
    assert evaluate(root, 1032, path+" plays=129")==mono([6000]*1032)
    # Exercise the actual metadata budget rather than the obsolete
    # dense accumulator count. Nonoverlapping one-frame play intervals
    # keep voice overlap and PCM tiny on both sides of the guard.
    assert evaluate(root, 16384, path+" plays=16384 out=1")==mono([6000]*16384)
    evaluate(root, 16385, path+" plays=16384 out=1\n"+path+" out=1","schedule memory budget")
    loop = "layer ramp.wav 0 1000 0 1:2 plays=3 seam=4"
    assert evaluate(root, 22, loop) == mono([
        0, 300, 600, 900, 1200, 1500, 1800, 1500, 1200, 900, 1200, 1500,
        1800, 1500, 1200, 900, 1200, 1500, 1800, 2100, 1200, 0,
    ])
    for seam in (2, 3, 4):
        length = 8 * 5 - 4 * seam
        assert evaluate(root, length, f"layer a.wav 0 1000 0 0 plays=5 seam={seam}") == mono([6000] * length)

    # Filter taps must never borrow the loud frames outside the selected interval.
    write_wav(root / "room.wav", [32000, -32000] * 16 + [11000, -8000] * 148
              + [-32000, 32000] * 16, channels=2, rate=44100)
    # 148 @ 44100 -> ceil(148 * 48000 / 44100) = 162 output frames per play.
    resampled = "cue room 2\nlayer room.wav @room 1000 0 0 in=16 out=164 resample plays=3 seam=4"
    result = evaluate(root, 482, resampled)
    assert result == [(0, 0)] * 2 + [(11000, -8000)] * 478 + [(0, 0)] * 2
    evaluate(root, 479, resampled, "fit mix")
    evaluate(root, 482, resampled.replace(" resample", ""), "sample-rate mismatch")


def check_rejections(root):
    layer = "layer a.wav 0 1000 0 0"
    for options, error in [
        ("in=9", "source range"), ("out=9", "source range"), ("in=2 out=2", "greater than in"),
        ("in=3 out=2", "greater than in"), ("in=-1", "option value"), ("out=", "option value"),
        ("out=1=2", "option=N"), ("in=1 in=1", "duplicate"), ("unknown", "expected in="),
        ("resample resample", "duplicate"), ("plays=0", "plays"), ("plays=129", "fit mix"),
        ("plays=2 seam=1", "seam"), ("seam=3", "seam"),
        ("plays=3 seam=5", "overlap"), ("plays=2 seam=8", "seam"), ("xfade=4", "preceding"),
        ("plays=18446744073709551615", "plays"), ("seam=18446744073709551615 plays=2", "seam"),
    ]:
        evaluate(root, 1024, f"{layer} {options}", error)
    for script, error in [
        ("cue one 0\ncue one 2", "duplicate cue"), ("cue end 16", "outside mix"),
        ("cue bad@name 0", "cue names"), ("layer a.wav @later 1000 0 0\ncue later 0", "unknown cue"),
        ("\n".join(f"cue c{i} 0" for i in range(257)), "too many cues"),
        ("layer a.wav 0 1000 0 0::2", "fade-out"), ("layer a.wav 0 1000 0 3:6", "fades"),
        ("layer a.wav 0 1000 0 18446744073709551615", "fade"),
        (layer + "\nlayer b.wav 5 1000 0 0 xfade=4", "exact overlap"),
        (layer + "\nlayer b.wav 4 1000 0 1 xfade=4", "zero outgoing"),
        (layer + "\nlayer b.wav 7 1000 0 0 xfade=1", "at least two"),
        (layer + "\nlayer b.wav 4 1000 0 0 xfade=4 out=3", "fades"),
        ("layer a.wav 0 1000 0 5:0 plays=2 seam=4", "overlap"),
    ]:
        evaluate(root, 16, script, error)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nora-timeline-") as temp:
        check_edits(Path(temp))
        check_rejections(Path(temp))
    print("Nora: crop, cues, asymmetric fades, crossfades, loops, rate clocks and rejections passed")
