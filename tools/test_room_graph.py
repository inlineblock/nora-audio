#!/usr/bin/env python3
"""Room effects with real WAV decoding and graph execution (CLI and MCP)."""
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
RATE = 48000


def pcm16(path, frames, channels=1, rate=RATE):
    with wave.open(str(path), "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        out.writeframes(struct.pack(f"<{len(frames)}h", *frames))


def wide_wave(path, samples, fmt, channels=1):
    if fmt == "pcm24":
        width = 3
        tag = 1
        samples = b"".join(sample.to_bytes(3, "little", signed=True) for sample in samples)
    else:
        width = 4
        tag = 3
        samples = struct.pack(f"<{len(samples)}f", *samples)
    block = channels * width
    fmt_chunk = b"fmt " + struct.pack("<IHHIIHH", 16, tag, channels, RATE, RATE * block, block, width * 8)
    data_chunk = b"data" + struct.pack("<I", len(samples)) + samples + b"\0" * (len(samples) % 2)
    path.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(fmt_chunk) + len(data_chunk)) + b"WAVE" + fmt_chunk + data_chunk)


def read_wav(path, fmt="pcm16"):
    wav = path.read_bytes()
    assert wav[:4] == b"RIFF"
    offset = 12
    while offset + 8 <= len(wav):
        size = struct.unpack_from("<I", wav, offset + 4)[0]
        if wav[offset:offset + 4] == b"data":
            block = wav[offset + 8:offset + 8 + size]
            if fmt == "pcm16":
                return struct.unpack(f"<{len(block) // 2}h", block)
            if fmt == "float32":
                return struct.unpack(f"<{len(block) // 4}f", block)
            return tuple(int.from_bytes(block[i:i + 3], "little", signed=True) for i in range(0, len(block), 3))
        offset += 8 + size + size % 2
    raise AssertionError("missing WAV samples")


def samples(root, recipe, fmt="pcm16", error=None):
    score = root / "room.nora"
    score.write_text(recipe)
    output = root / "out.wav"
    run = subprocess.run([NORA, "eval", score.name, "--out", output.name, "--format", fmt],
                         cwd=root, capture_output=True, text=True, timeout=8)
    if error:
        assert run.returncode != 0 and error in run.stderr, (recipe, run.stderr)
        assert not output.exists() and "panic" not in run.stderr.lower()
        return
    assert run.returncode == 0, (recipe, run.stderr)
    rendered = read_wav(output, fmt)
    output.unlink()
    return rendered


def echo_test(root):
    impulse = [0] * 385
    impulse[0] = 16384
    impulse[65] = -4096
    impulse[384] = 8192
    pcm16(root / "ambience-ir.wav", impulse)
    pcm16(root / "snap.wav", [16384])
    source = "mix 48000 8500\nbus FIELD master\ncue SNAP 8110\nlayer snap.wav @SNAP 1000 0 0 bus=FIELD\n"
    dry = samples(root, source)
    assert dry[2 * 8110:2 * 8110 + 2] == (16384, 16384) and sum(dry) == 32768
    colored = source + "effect FIELD reverb ambience-ir.wav 0 1\n"
    effected = samples(root, colored)
    expected = [0] * 17000
    for frame, wanted in ((8110, 8192), (8175, -2048), (8494, 4096)):
        expected[2 * frame:2 * frame + 2] = [wanted, wanted]
    assert effected == tuple(expected), [(i, n) for i, n in enumerate(effected) if n]
    cropped = samples(root, source + "effect FIELD reverb ambience-ir.wav 0 1 out=100\n")
    assert cropped[2 * 8494:2 * 8494 + 2] == (0, 0)
    assert samples(root, source + "effect FIELD reverb ambience-ir.wav 1 0") == dry

    short = colored.replace("8500", "8200")
    assert samples(root, short) == effected[:16400]
    return colored, effected


def keyed_room_test(root):
    pcm16(root / "bed.wav", [8192] * 388)
    score = """mix 48000 388
bus Key Silent
bus Silent master
bus Bed master
effect Key reverb ambience-ir.wav 0 1
effect Silent gain 0:0
effect Bed compressor -24.082399653118496 4 0 0 0 key=Key
layer snap.wav 1 1000 0 0 bus=Key
layer bed.wav 0 1000 0 0 bus=Bed
"""
    actual = samples(root, score)
    expected = [8192] * 388
    expected[1] = round(8192 * (2048 / 8192) ** 0.75)
    expected[385] = round(8192 * (2048 / 4096) ** 0.75)
    assert actual == tuple(x for sample in expected for x in (sample, sample))


def precision_test(root):
    # Both source and measured taps have meaningful bits below PCM16.
    wide_wave(root / "wide.wav", [49153], "pcm24")
    wide_wave(root / "wide-ir.wav", [4194305, -1048579], "pcm24")
    graph = "mix 48000 4\nbus CLOSE master\nlayer wide.wav 0 1000 0 0 bus=CLOSE\n"
    raw = samples(root, graph, "pcm24")
    assert raw[0:2] == (49153, 49153)
    colored = graph + "effect CLOSE reverb wide-ir.wav 0 1"
    actual = samples(root, colored, "pcm24")
    assert actual == (24577, 24577, -6144, -6144, 0, 0, 0, 0)

    wide_wave(root / "float.wav", [0.001007080078125], "float32")
    wide_wave(root / "stereo-ir.wav", [0.5001220703125, -0.125244140625], "float32", 2)
    source = "mix 48000 6\nlayer float.wav 0 1000 0 0\n"
    echo = source + "effect master reverb stereo-ir.wav 0 1\neffect master delay 1.5 0"
    float_result = samples(root, echo, "float32")
    base = 0.001007080078125
    predicted = (0, base * -0.125244140625, base * 0.5001220703125 / 2, 0,
                 base * 0.5001220703125 / 2, 0) + (0,) * 6
    assert max(abs(got - want) for got, want in zip(float_result, predicted)) < 1e-10
    near = samples(root, source + "effect master spatial -1 2", "float32")
    assert near == (base / 2, 0) + (0,) * 10

    # No quantization between delay, convolution, and gain on one chain.
    wide_wave(root / "quantum.wav", [2 ** -35], "float32")
    wide_wave(root / "half-ir.wav", [0.5], "float32")
    tiny = ("mix 48000 3\nlayer quantum.wav 0 1000 0 0\n"
            "effect master reverb half-ir.wav 0 1\neffect master delay 0 0\neffect master gain 0:2000")
    assert samples(root, tiny, "float32") == (2 ** -35,) * 2 + (0,) * 4


def rejections(root):
    pcm16(root / "unmatched.wav", [16000], rate=44100)
    pcm16(root / "long-ir.wav", [1] * 240000)
    base = "mix 48000 8\n"
    cases = [
        ("effect master reverb ../ambience-ir.wav 0 1", "scoped WAV or FLAC asset basename"),
        ("effect master reverb missing.wav 0 1", "cannot read WAV"),
        ("effect master reverb unmatched.wav 0 1", "rate must match"),
        ("effect master reverb ambience-ir.wav 0 1 out=386", "impulse must contain"),
        ("effect master reverb ambience-ir.wav 0 1 out=0", "reverb out"),
        ("effect master reverb ambience-ir.wav 0 9", "dry and wet gains"),
        ("effect master delay -1 0", "delay must be"),
        ("effect master spatial 2 10", "spatial pan"),
        ("effect master spatial 0 0", "spatial distance"),
        ("effect master reverb long-ir.wav 0 1\n" * 3, "per-bus DSP memory budget"),
    ]
    for effect, error in cases:
        samples(root, base + effect, error=error)
    samples(root, "mix 48000 28800000\neffect master reverb long-ir.wav 0 1", error="convolution work budget")


def mcp_tests(root, recipe, expected):
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    for name in ("snap.wav", "ambience-ir.wav"):
        shutil.copyfile(root / name, assets / name)
    (assets / "linked.wav").symlink_to(root / "ambience-ir.wav")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "clientInfo": {"name": "room", "version": "1"}, "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    for index, score in enumerate((recipe, recipe.replace("ambience-ir.wav", "linked.wav"),
                                   recipe.replace("ambience-ir.wav", "../ambience-ir.wav")), 2):
        requests.append({"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {
            "name": "nora_eval", "arguments": {"recipe": score, "output": f"take-{index}.wav"}}})
    run = subprocess.run([NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                         input="".join(json.dumps(req) + "\n" for req in requests), capture_output=True,
                         text=True, timeout=8, check=True)
    reports = {row["id"]: row for row in map(json.loads, run.stdout.splitlines())}
    assert reports[2]["result"]["structuredContent"]["artifact"] == "take-2.wav"
    assert read_wav(outputs / "take-2.wav") == expected
    for index in (3, 4):
        assert reports[index]["result"]["isError"] and not (outputs / f"take-{index}.wav").exists()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nora-room-graph-") as directory:
        temp = Path(directory)
        graph, effected = echo_test(temp)
        keyed_room_test(temp)
        precision_test(temp)
        rejections(temp)
        mcp_tests(temp, graph, effected)
    print("Nora: room timeline/tails, wide taps/PCM, spatial/delay, work admission and scoped MCP WAVs passed")
