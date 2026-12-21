#!/usr/bin/env python3
"""Independent resampling witness. Pass --nora /path/to/nora for native CLI parity."""
import argparse
import array
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

Q = 1 << 20

def around(v):
    return math.floor(v + 0.5) if v >= 0 else math.ceil(v - 0.5)

def reference(samples, src, dst):
    cutoff = 0.94 * min(1, dst / src)
    radius = math.ceil(16 / cutoff)
    steps = min(256, dst // math.gcd(src, dst))
    table = []
    for p in range(steps + 1):
        values = []
        for j in range(-radius, radius + 1):
            position = j - p / steps
            v = position / radius
            win = 0.42 + (0.5 * math.cos(math.pi * v) + 0.08 * math.cos(2 * math.pi * v))
            x = math.pi * (cutoff * position)
            values.append(cutoff * (win * (math.sin(x) / x if abs(x) >= 1e-12 else 1))
                          if abs(v) < 1 else 0)
        weights = [around(v / sum(values) * Q) for v in values]
        weights[radius + (2 * p >= steps)] += Q - sum(weights)
        table.append(weights)
    output = []
    for n in range((len(samples) * dst + src - 1) // src):
        base, rem = divmod(n * src, dst)
        w = table[(rem * steps + dst // 2) // dst]
        acc = sum(samples[max(0, min(len(samples)-1, base-radius+i))] * t for i, t in enumerate(w))
        output.append(max(-32768, min(32767, around(acc / Q))))
    return output

def tone(rate, hz, amp=12000):
    return [around(amp * math.sin(2 * math.pi * hz * i / rate)) for i in range(rate // 10)]

def level(samples):
    data = samples[400:-400]
    return math.sqrt(sum(x*x for x in data) / len(data))

def native(binary, directory, case, samples, src, dst, enabled=True):
    p = directory / (case + ".wav")
    with wave.open(str(p), "wb") as f:
        ints = array.array("h", samples)
        if sys.byteorder != "little":
            ints.byteswap()
        f.setparams((1, 2, src, 0, "NONE", "not compressed"))
        f.writeframes(ints.tobytes())
    recipe = directory / (case + ".nora")
    out = directory / ("out-" + case + ".wav")
    frames = (len(samples) * dst + src - 1) // src + 14
    recipe.write_text(f"mix {dst} {frames}\nlayer {p.name} 7 1000 0 0" + (" resample" if enabled else "") + "\n")
    cmd = [binary, "eval", recipe.name, "--out", out.name]
    result = subprocess.run(cmd, cwd=directory, capture_output=True, text=True)
    if not enabled:
        assert result.returncode and "sample-rate mismatch" in result.stderr
        return
    assert not result.returncode, result.stderr
    with wave.open(str(out), "rb") as f:
        assert (f.getframerate(), f.getnchannels(), f.getnframes()) == (dst, 2, frames)
        ints = array.array("h", f.readframes(frames))
        if sys.byteorder != "little":
            ints.byteswap()
    assert ints[::2] == ints[1::2]
    assert not any(ints[:14]) and not any(ints[-14:])
    return list(ints[14:-14:2])

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora", type=lambda v: str(Path(v).resolve()))
    args = p.parse_args()
    cases = [("up", tone(44100, 1000), 44100, 48000),
             ("down", tone(96000, 1000), 96000, 48000),
             ("alias", tone(96000, 33000), 96000, 48000),
             ("odd", tone(44099, 1000), 44099, 48000),
             ("dc", [-23123] * 147, 44100, 48000),
             ("wide-ratio", [3212] * 241, 96000, 8000)]
    measured = {}
    with tempfile.TemporaryDirectory() as tmp:
        if args.nora:
            subprocess.run([args.nora, "selftest"], check=True)
        for name, signal, src, dst in cases:
            result = reference(signal, src, dst)
            assert len(result) == (len(signal) * dst + src - 1) // src
            if args.nora:
                actual = native(args.nora, Path(tmp), name, signal, src, dst)
                assert len(actual) == len(result)
                assert max(abs(a-b) for a,b in zip(actual, result)) <= 1, name
            if name in ("dc", "wide-ratio"):
                assert all(x == signal[0] for x in result)
            else:
                measured[name] = 20 * math.log10(max(level(result), 0.000001) / (12000 / math.sqrt(2)))
        if args.nora:
            native(args.nora, Path(tmp), "opt-in-required", tone(44100, 1000), 44100, 48000, False)
    assert all(abs(measured[k]) < 0.1 for k in ("up", "down", "odd")), measured
    assert measured["alias"] < -60, measured
    print("Native parity + reference" if args.nora else "Reference only (native Nora not executed)")
    print({k: round(v, 2) for k, v in measured.items()}, "dB relative to input RMS")

if __name__ == "__main__":
    main()
