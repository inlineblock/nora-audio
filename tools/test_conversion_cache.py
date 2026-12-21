#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_conversion_cache.py [--baseline OLD_NORA]"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import struct
import subprocess
import tempfile
import time
import wave

from test_cache import Server


def write(path, rate, channels, data):
    with wave.open(str(path), "wb") as file:
        file.setparams((channels, 2, rate, 0, "NONE", "uncompressed"))
        file.writeframes(data)


def batch(server, recipes):
    start = time.perf_counter_ns()
    response = server.send("tools/call", {"name": "nora_batch", "arguments": {"recipes": recipes}})
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert not response["isError"], response
    takes = response["structuredContent"]["takes"]
    assert len(takes) == len(recipes)
    results = []
    for index, take in enumerate(takes):
        assert take["index"] == index and "error" not in take, take
        output = server.outputs / take["artifact"]
        results.append((output.read_bytes(), take["peak_pcm"], take["clipped_samples"]))
        output.unlink()
    return results, elapsed


def check_streaming(server, assets, recipes):
    # Trusted CLI never retains conversions. Compare each PCM byte, including
    # the tail, as well as both pre-clamp statistics after reusing the source.
    results, _ = batch(server, recipes)
    for index, recipe in enumerate(recipes):
        spec = assets / "test.nora"
        spec.write_text(recipe)
        output = server.outputs / "reference.wav"
        cmd = [str(Path(os.environ["NORA"]).resolve()), "eval", spec.name, "--out", str(output)]
        stats = json.loads(subprocess.check_output(cmd, cwd=assets))
        assert results[index] == (output.read_bytes(), stats["peak_pcm"], stats["clipped_samples"]), recipe
        output.unlink()
    return results


def verify(server, assets):
    pcm = struct.pack("<80h", *([-32767] * 40 + [32767] * 40))
    write(assets / "step.wav", 24000, 1, pcm)
    write(assets / "inverse.wav", 24000, 1, pcm[80:] + pcm[:80])
    recipes = [
        "mix 48000 160\nlayer step.wav 0 1000 0 0 resample",
        "mix 48000 160\nlayer step.wav 0 500 0 0 resample",
        "mix 48000 160\nlayer step.wav 0 4000 0 0 resample\nlayer inverse.wav 0 4000 0 0 resample",
        "mix 48000 80\nlayer step.wav 0 1000 0 0 in=40 resample",
        "mix 48000 80\nlayer step.wav 0 1000 0 0 out=40 resample",
        "mix 48000 78\nlayer step.wav 0 1000 0 0 out=39 resample",
        "mix 32000 107\nlayer step.wav 0 1000 0 0 resample",
        "mix 44100 147\nlayer step.wav 0 1000 0 0 resample",
        "mix 48000 470\ncue go 3\nlayer step.wav @go 603 -61 7:8 plays=3 seam=12 resample",
        "mix 48000 310\nlayer step.wav 0 750 -800 4:0 resample\nlayer step.wav 150 358 231 0:6 xfade=10 resample",
    ]
    results = check_streaming(server, assets, recipes)
    assert results[0][1] > 36000 and results[1][1] > 18000
    assert results[2][1:] == (0, 0)
    assert results[3][0][44:] == struct.pack("<h", 32767) * 160
    assert results[4][0][44:] == struct.pack("<h", -32767) * 160

    # Replace input at the same path in this server before a different request.
    write(assets / "step.wav", 24000, 1, struct.pack("<h", -3) * 80)
    assert batch(server, [recipes[0]] * 2)[0][1][1] == 3

    # Full-window budget and one frame over. Both still render correctly.
    write(assets / "source.wav", 24000, 1, pcm * 3277)
    for count in (262144, 262145):
        recipe = f"mix 48000 {2*count}\nlayer source.wav 0 273 -13 0 out={count} resample"
        check_streaming(server, assets, [recipe, recipe])
    layers = "".join(f"layer source.wav 0 11 0 0 in={i} out={i+30} resample\n" for i in range(33))
    check_streaming(server, assets, ["mix 48000 60\n" + layers] * 2)
    print("Nora: cached Q20, cancellation, trims, rates, placement, invalidation and bounded streaming passed")


def benchmark(current, baseline, assets):
    # Observe the same authorized requests and serialized receipts before/after.
    # Varying the input window forces fresh convolution but can reuse the bank.
    pattern = b"".join(struct.pack("<2h", (i*1711 % 65535)-32767, 314-i) for i in range(4096))
    write(assets / "bed.wav", 44100, 2, pattern * 8)
    for label, length, shift in (("same window", 30870, 0), ("different windows", 441, 1)):
        frames = length * 160 // 147 + 32
        recipes = [
            f"mix 48000 {frames}\nlayer bed.wav {i} {333+17*i} {11*i} 9:{i} "
            f"in={i*shift} out={length+i*shift} resample" for i in range(32)
        ]
        latencies = {"before": [], "after": []}
        servers = {"before": baseline, "after": current}
        reference = None
        for trial in range(13):
            for key in (servers if trial % 2 == 0 else reversed(servers)):
                results, elapsed = batch(servers[key], recipes)
                digest = [(hashlib.sha256(wav).digest(), peak, clips) for wav, peak, clips in results]
                if reference is None:
                    reference = digest
                assert digest == reference, (label, trial, key)
                if trial:
                    latencies[key].append(elapsed)
        before, after = (statistics.median(times) for times in latencies.values())
        print(f"{label}: 32 takes, 12 paired trials, median {before:.2f} -> {after:.2f} ms "
              f"({before/after:.2f}x), all WAVs and reported peaks/clips identical")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-conversions-") as temp:
        root = Path(temp)
        assets, outputs = root / "assets", root / "outputs"
        assets.mkdir()
        outputs.mkdir()
        server = Server(assets, outputs)
        try:
            verify(server, assets)
            if args.baseline:
                old_outputs = root / "before"
                old_outputs.mkdir()
                current = os.environ["NORA"]
                os.environ["NORA"] = str(args.baseline.resolve())
                try:
                    baseline = Server(assets, old_outputs)
                finally:
                    os.environ["NORA"] = current
                try:
                    benchmark(server, baseline, assets)
                finally:
                    baseline.close()
        finally:
            server.close()


if __name__ == "__main__":
    main()
