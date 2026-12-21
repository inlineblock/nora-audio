#!/usr/bin/env python3
"""Independent fixtures for Nora's packed PCM24 and IEEE Float32 WAV path."""
import argparse
import json
import math
import random
from pathlib import Path
import struct
import subprocess
import tempfile


def chunk(tag, body):
    return tag + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)


def fixture(path, tag, bits, channels, rate, values, extensible=False):
    width = bits // 8
    align = width * channels
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else tag,
                      channels, rate, rate * align, align, bits)
    if extensible:
        mask = 4 if channels == 1 else 3
        fmt += struct.pack("<HHII", 22, bits, mask, tag)
        fmt += bytes.fromhex("00001000800000aa00389b71")
    elif tag == 3:
        fmt += b"\0\0"
    if tag == 3:
        payload = b"".join(struct.pack("<f", sample) for sample in values)
    else:
        payload = b"".join(sample.to_bytes(width, "little", signed=True) for sample in values)
    fact = chunk(b"fact", struct.pack("<I", len(values) // channels)) if tag == 3 else b""
    riff = b"WAVE" + chunk(b"JUNK", b"x") + chunk(b"fmt ", fmt) + fact + chunk(b"data", payload)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(riff)) + riff)


def receipt(path):
    data = path.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    assert struct.unpack_from("<I", data, 4)[0] == len(data) - 8
    parts = {}
    i = 12
    while i < len(data):
        tag = data[i:i+4]
        size = struct.unpack_from("<I", data, i+4)[0]
        assert tag not in parts
        parts[tag] = data[i+8:i+8+size]
        i += 8 + size + size % 2
    fmt = parts[b"fmt "]
    tag, channels, rate, bytes_per_second, alignment, bits = struct.unpack("<HHIIHH", fmt[:16])
    assert bytes_per_second == rate * alignment
    assert alignment == channels * bits // 8
    pcm = parts[b"data"]
    if tag == 3:
        assert len(fmt) == 18 and fmt[16:] == b"\0\0"
        assert struct.unpack("<I", parts[b"fact"])[0] * alignment == len(pcm)
        values = list(struct.unpack(f"<{len(pcm)//4}f", pcm))
    else:
        width = bits // 8
        values = [int.from_bytes(pcm[i:i+width], "little", signed=True)
                  for i in range(0, len(pcm), width)]
    return tag, bits, channels, rate, values, pcm


def run(binary, root, name, frames, layers, format_name, rate=48000, fail=None, directives=""):
    recipe = root / f"{name}.nora"
    output = root / f"{name}.wav"
    recipe.write_text(f"mix {rate} {frames}\n" + directives + "".join(f"layer {x}\n" for x in layers))
    cmd = [binary, "eval", str(recipe), "--out", str(output)]
    if format_name:
        cmd += ["--format", format_name]
    process = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    if fail:
        assert process.returncode and fail in process.stderr and not output.exists(), process.stderr
        return None, {}
    assert not process.returncode, process.stderr
    return output, json.loads(process.stdout)


def stereo(mono):
    return [value for sample in mono for value in (sample, sample)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora", required=True, type=Path)
    p.add_argument("--ffmpeg", type=Path)
    args = p.parse_args()
    binary = str(args.nora.resolve())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        levels = [-8388608, -257, -1, 1, 8388607]
        fixture(root/"pcm24.wav", 1, 24, 1, 48000, levels)
        fixture(root/"ext24.wav", 1, 24, 1, 48000, levels, extensible=True)
        for source in ("pcm24.wav", "ext24.wav"):
            path, stats = run(binary, root, "roundtrip-"+source, len(levels),
                              [f"{source} 0 1000 0 0"], "pcm24")
            tag, bits, channels, rate, samples, raw = receipt(path)
            assert (tag,bits,channels,rate) == (1,24,2,48000)
            assert samples == stereo(levels) and stats["clipped_samples"] == 0
            if args.ffmpeg:
                decoded = subprocess.run([str(args.ffmpeg.resolve()), "-v", "error", "-i", str(path),
                                          "-f", "s24le", "-acodec", "pcm_s24le", "-"],
                                         capture_output=True, check=True).stdout
                assert decoded == raw

        fixture(root/"one24.wav", 1, 24, 1, 48000, [-1,1])
        path, _ = run(binary, root, "sub16-sum", 2, ["one24.wav 0 500 0 0"]*2, "pcm24")
        assert receipt(path)[4] == stereo([-1,1])
        path, _ = run(binary, root, "legacy-export", 2, ["one24.wav 0 500 0 0"]*2, None)
        assert receipt(path)[1] == 16 and receipt(path)[4] == [0]*4
        fixture(root/"dc24.wav", 1, 24, 2, 24000, [-1,3]*17)
        path, _ = run(binary, root, "dc24-upsample", 34, ["dc24.wav 0 1000 0 0 resample"], "pcm24")
        assert receipt(path)[4] == [-1,3]*34

        floats = [1.25, -2.5, 2**-21, -2**-22, 2**-37, -2**-38, 8.0, -8.0]
        for ext in (False, True):
            fixture(root/"float.wav", 3, 32, 1, 48000, floats, extensible=ext)
            path, stats = run(binary, root, f"float-out-{ext}", len(floats),
                              ["float.wav 0 1000 0 0"], "float32")
            tag, bits, channels, rate, samples, raw = receipt(path)
            assert (tag,bits,channels,rate) == (3,32,2,48000)
            assert samples == stereo(floats[:4] + [0.0,0.0] + floats[6:])
            assert stats["over_full_scale_samples"] == 8 and stats["clipped_samples"] == 0
            if args.ffmpeg:
                decoded = subprocess.run([str(args.ffmpeg.resolve()), "-v", "error", "-i", str(path),
                                          "-f", "f32le", "-acodec", "pcm_f32le", "-"],
                                         capture_output=True, check=True).stdout
                assert decoded == raw

        path, stats = run(binary, root, "float-to-24-clips", len(floats),
                          ["float.wav 0 1000 0 0"], "pcm24")
        assert receipt(path)[4][:8] == stereo([8388607,-8388608,4,-2])
        assert stats["clipped_samples"] == 8

        fixture(root/"float-hd-src.wav", 3, 32, 1, 24000, [2**-21]*20)
        path, _ = run(binary, root, "float-dc-src", 40,
                      ["float-hd-src.wav 0 1000 0 0 resample"], "float32")
        assert receipt(path)[4] == [2**-21]*80
        fixture(root/"nan.wav", 3, 32, 1, 48000, [float("nan")])
        run(binary, root, "reject-nan", 1, ["nan.wav 0 1000 0 0"], "float32", fail="NaN")
        fixture(root/"too-hot.wav", 3, 32, 1, 48000, [9.0])
        run(binary, root, "reject-headroom", 1, ["too-hot.wav 0 1000 0 0"], "float32", fail="headroom")
        # Random f32 codewords span both signs, headroom, and exponents well
        # below the fixed-point quantum. Python supplies the independent
        # nearest-even Q20 and float packing oracle.
        rng = random.Random(711)
        bits = [(rng.getrandbits(1) << 31) | (rng.randrange(0,130) << 23) |
                rng.getrandbits(23) for _ in range(2048)]
        random_float = struct.unpack(f"<{len(bits)}f", struct.pack(f"<{len(bits)}I", *bits))
        fixture(root/"random-float.wav", 3, 32, 1, 48000, random_float)
        path, _ = run(binary, root, "random-roundtrip", len(bits),
                      ["random-float.wav 0 1000 0 0"], "float32")
        expected = [math.ldexp(round(math.ldexp(sample, 35)), -35) for sample in random_float]
        expected = struct.unpack(f"<{len(bits)}f", struct.pack(f"<{len(bits)}f", *expected))
        assert receipt(path)[4] == stereo(expected)

        spec = subprocess.run([binary, "spec"], check=True, capture_output=True, text=True).stdout
        if "bus NAME" in spec:
            fixture(root/"gain-hd.wav", 1, 24, 1, 48000, [3,-3])
            path, _ = run(binary, root, "graph-float", 2,
                ["gain-hd.wav 0 1000 0 0"], "float32", directives="effect master gain 0:500\n")
            assert receipt(path)[4] == stereo([1.5/(1<<23), -1.5/(1<<23)])
        report = subprocess.run([binary,"inspect",str(root/"ext24.wav")],
                                capture_output=True,check=True,text=True)
        assert json.loads(report.stdout)["sample_format"] == "pcm24"
    print("PCM24/Float32 master fidelity passed; FFmpeg output PCM parity"
          if args.ffmpeg else "PCM24/Float32 master fidelity passed")


if __name__ == "__main__":
    main()
