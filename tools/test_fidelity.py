#!/usr/bin/env python3
"""End-to-end fidelity regressions. Run with an actual Nora executable."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


def write_mono(path, rate, samples):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def render(binary, directory, name, frames, layers):
    recipe = directory / f"{name}.nora"
    output = directory / f"{name}.wav"
    recipe.write_text(f"mix 48000 {frames}\n" + "".join(f"layer {line}\n" for line in layers))
    result = subprocess.run(
        [binary, "eval", recipe.name, "--out", output.name],
        cwd=directory, check=True, capture_output=True, text=True,
    )
    stats = json.loads(result.stdout)
    with wave.open(str(output), "rb") as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getnframes()) == (48000, 2, frames)
        samples = struct.unpack(f"<{frames * 2}h", clip.readframes(frames))
    assert samples[::2] == samples[1::2]
    return samples[::2], stats


def check(binary, directory):
    write_mono(directory / "lsb.wav", 48000, [1, -1])
    half_layers = ["lsb.wav 0 500 0 0"] * 2
    summed, stats = render(binary, directory, "one-lsb", 2, half_layers)
    assert summed == (1, -1)
    assert (stats["peak_pcm"], stats["clipped_samples"], stats["sum_squares"]) == (1, 0, 4)

    # A high-resolution fade preserves half a PCM sample near either edge.
    write_mono(directory / "fade.wav", 48000, [2999] * 10)
    faded, _ = render(binary, directory, "fade-out", 10, ["fade.wav 0 1000 0 5"])
    assert faded == (0, 600, 1200, 1799, 2399, 2399, 1799, 1200, 600, 0)

    write_mono(directory / "plus.wav", 48000, [32767])
    write_mono(directory / "minus.wav", 48000, [-32767])
    positive = ["plus.wav 0 4000 0 0"] * 64
    negative = ["minus.wav 0 4000 0 0"] * 64
    for name, layers in (("cancel-pos-first", positive + negative), ("cancel-neg-first", negative + positive)):
        cancelled, stats = render(binary, directory, name, 1, layers)
        assert cancelled == (0,)
        assert (stats["peak_pcm"], stats["clipped_samples"]) == (0, 0)

    # A band-limited square step overshoots the PCM rails. Attenuation after
    # conversion must retain the overshoot, matching attenuation of an
    # even-valued input before conversion to within one PCM sample.
    step = [-32000] * 40 + [32000] * 40
    write_mono(directory / "step.wav", 24000, step)
    write_mono(directory / "halfstep.wav", 24000, [value // 2 for value in step])
    _, hot_stats = render(binary, directory, "hot-step", 160, ["step.wav 0 1000 0 0 resample"])
    after, after_stats = render(binary, directory, "atten-after", 160, ["step.wav 0 500 0 0 resample"])
    before, before_stats = render(binary, directory, "atten-before", 160, ["halfstep.wav 0 1000 0 0 resample"])
    assert hot_stats["peak_pcm"] > 36000 and hot_stats["clipped_samples"] > 0
    assert after_stats["peak_pcm"] > 18000
    assert after_stats["clipped_samples"] == before_stats["clipped_samples"] == 0
    assert max(abs(first - second) for first, second in zip(after, before)) <= 1
    return hot_stats["peak_pcm"], after_stats["peak_pcm"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nora", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        binary = str(args.nora.resolve())
        subprocess.run([binary, "selftest"], check=True)
        hot, quiet = check(binary, Path(temp))
    print(f"Fidelity passed: SRC step peak {hot}, attenuated peak {quiet}, no attenuated clipping")


if __name__ == "__main__":
    main()
