#!/usr/bin/env python3
"""Exact mono export, true one-channel WAV headers and bounded MCP delivery."""
import io
import json
import os
from pathlib import Path
from shutil import copyfile
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import perf_counter
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
BASELINE = os.environ.get("NORA_STEREO_BASELINE")
REAL_PCM = os.environ.get("NORA_MONO_FIXTURE")
FORMATS = {"pcm16": (1, 2), "pcm24": (1, 3), "float32": (3, 4)}
RATE = 48000
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "mono-test", "version": "1"},
}}


def pack_values(values, fmt):
    if fmt == "pcm24":
        return b"".join(n.to_bytes(3, "little", signed=True) for n in values)
    code = "h" if fmt == "pcm16" else "f"
    return struct.pack(f"<{len(values)}{code}", *values)


def write_wav(path, values, fmt, channels=1):
    tag, width = FORMATS[fmt]
    block_align = width * channels
    data = pack_values(values, fmt)
    payload = b"WAVEfmt " + struct.pack("<IHHIIHH", 16, tag, channels, RATE, RATE * block_align, block_align, width * 8)
    payload += b"data" + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(payload)) + payload)


def waveform(path, fmt, channels, frames):
    raw = path.read_bytes()
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    assert struct.unpack_from("<I", raw, 4)[0] == len(raw) - 8
    offset = 12
    fmt_payload = fact = samples = None
    while offset < len(raw):
        tag, length = struct.unpack_from("<4sI", raw, offset)
        start = offset + 8
        end = start + length
        assert end <= len(raw)
        block = raw[start:end]
        if tag == b"fmt ":
            fmt_payload = struct.unpack_from("<HHIIHH", block, 0)
        if tag == b"fact":
            fact = struct.unpack_from("<I", block, 0)[0]
        if tag == b"data":
            samples = block
        if length % 2:
            assert raw[end] == 0
        offset = end + length % 2
    assert offset == len(raw)
    tag, width = FORMATS[fmt]
    assert fmt_payload == (tag, channels, RATE, RATE * channels * width, channels * width, width * 8)
    assert len(samples) == frames * channels * width
    if tag == 3:
        assert fact == frames
    if fmt == "pcm24":
        return tuple(int.from_bytes(samples[i:i + 3], "little", signed=True) for i in range(0, len(samples), 3))
    code = "h" if fmt == "pcm16" else "f"
    return tuple(sample[0] for sample in struct.iter_unpack("<" + code, samples))


def request(tool, arguments, i=1):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}


def run_requests(assets, outputs, calls):
    data = "\n".join(map(json.dumps, (INIT, *calls))) + "\n"
    argv = [NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)]
    raw = subprocess.run(argv, input=data, capture_output=True, text=True, check=True, timeout=10).stdout
    boot, *replies = map(json.loads, raw.splitlines())
    indexed = {reply["id"]: reply for reply in replies}
    assert boot["id"] == 0 and len(replies) == len(indexed) == len(calls)
    assert set(indexed) == {call["id"] for call in calls}
    return [indexed[call["id"]]["result"] for call in calls]


def call(assets, outputs, tool, arguments):
    return run_requests(assets, outputs, [request(tool, arguments)])[0]


def result(assets, outputs, tool, arguments):
    response = call(assets, outputs, tool, arguments)
    assert not response["isError"], (tool, arguments, response)
    return response["structuredContent"]


def cli(assets, outputs, recipe, fmt, flags, binary=NORA):
    score = assets / "mono-test.nora"
    score.write_text(recipe)
    output = outputs / "cli-probe.wav"
    process = subprocess.run([binary, "eval", score.name, "--out", str(output), "--format", fmt, *flags],
                             cwd=assets, text=True, capture_output=True, timeout=10)
    return process, output


with tempfile.TemporaryDirectory(prefix="nora-true-mono-") as directory:
    root = Path(directory)
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    impulse = (32767, -32768, 3, -3, 1, -1, 0)
    wide = (8388607, -8388608, 1, -1, 0)
    tiny_float = (2 ** -35, 0, -(2 ** -35), 0, 2.5, -1.0)
    write_wav(assets / "mono.wav", impulse, "pcm16")
    write_wav(assets / "low-level.wav", wide, "pcm24")
    write_wav(assets / "split-image.wav", tiny_float, "float32", 2)
    write_wav(assets / "rounding.wav", (255, 0, 256, 0, -255, 0, -256, 0), "pcm24", 2)
    write_wav(assets / "cancel.wav", (30000, -30000, -30000, 30000), "pcm16", 2)
    write_wav(assets / "wide-rounding.wav",
              tuple(n / 2 ** 35 for n in (4095, 0, 4096, 0, -4095, 0, -4096, 0)), "float32", 2)

    cases = [
        ("mono.wav", "pcm16", impulse, 0),
        ("mono.wav", "pcm16", (16384, -16384, 2, -2, 1, -1, 0), -1000),
        ("low-level.wav", "pcm24", wide, 0),
        ("split-image.wav", "float32", (2 ** -36, -(2 ** -36), 0.75), 0),
        ("rounding.wav", "pcm16", (0, 1, 0, -1), 0),
        ("wide-rounding.wav", "pcm24", (0, 1, 0, -1), 0),
        ("cancel.wav", "pcm16", (0, 0), 0),
    ]

    if REAL_PCM:
        with wave.open(REAL_PCM, "rb") as file:
            assert (file.getnchannels(), file.getsampwidth(), file.getframerate()) == (1, 2, RATE)
            real_pcm = tuple(sample[0] for sample in struct.iter_unpack("<h", file.readframes(file.getnframes())))
        copyfile(REAL_PCM, assets / "game-fixture.wav")
        cases += [
            ("game-fixture.wav", "pcm16", real_pcm, 0),
            ("game-fixture.wav", "pcm24", tuple(sample * 256 for sample in real_pcm), 0),
            ("game-fixture.wav", "float32", tuple(sample / 32768 for sample in real_pcm), 0),
        ]
        print(f"Real game fixture: {len(real_pcm)} mono 48k frames exercised in all three formats.")

    for basename, fmt, expected, pan in cases:
        score = f"mix {RATE} {len(expected)}\nlayer {basename} 0 1000 {pan} 0\n"
        receipt = result(assets, outputs, "nora_eval", {"recipe": score, "channels": 1, "format": fmt})
        assert receipt["channels"] == receipt["statistics"]["channels"] == 1
        rendered = outputs / receipt["artifact"]
        assert waveform(rendered, fmt, 1, len(expected)) == expected, (basename, fmt)
        assert rendered.stat().st_nlink == 1
        inspected = result(assets, outputs, "nora_inspect", {"artifact": receipt["handle"]})
        assert inspected["channels"] == 1 and inspected["frames"] == len(expected)
        process, from_cli = cli(assets, outputs, score, fmt, ("--channels", "1"))
        assert process.returncode == 0, process.stderr
        assert json.loads(process.stdout)["channels"] == 1
        assert from_cli.read_bytes() == rendered.read_bytes()
        from_cli.unlink()

    score = f"mix {RATE} {len(impulse)}\nlayer mono.wav 0 1000 0 0\n"
    explicit = result(assets, outputs, "nora_eval", {"recipe": score, "channels": 2})
    default = result(assets, outputs, "nora_eval", {"recipe": score})
    assert default["channels"] == explicit["channels"] == 2
    assert (outputs / default["artifact"]).read_bytes() == (outputs / explicit["artifact"]).read_bytes()
    if BASELINE:
        for fmt in FORMATS:
            new = result(assets, outputs, "nora_eval", {"recipe": score, "format": fmt})
            process, before = cli(assets, outputs, score, fmt, (), BASELINE)
            assert process.returncode == 0, process.stderr
            assert before.read_bytes() == (outputs / new["artifact"]).read_bytes()
            before.unlink()

    batch = result(assets, outputs, "nora_batch", {"recipes": [score] * 2, "channels": 1, "format": "pcm24"})
    assert batch["channels"] == 1 and batch["cache_hits"] == 1
    exported = waveform(outputs / batch["takes"][0]["artifact"], "pcm24", 1, len(impulse))
    assert exported == tuple(sample * 256 for sample in impulse)
    sweep = result(assets, outputs, "nora_sweep", {"recipe": score,
                   "vary": [{"layer": 0, "field": "gain_milli"}], "variants": [[1000], [1000]],
                   "channels": 1, "format": "pcm24"})
    assert sweep["channels"] == 1
    assert waveform(outputs / sweep["takes"][1]["artifact"], "pcm24", 1, len(impulse)) == exported

    mono = result(assets, outputs, "nora_eval", {"recipe": score.replace("48000 7", "48000 192001"), "channels": 1})
    window = {"artifact": mono["handle"], "start_frame": 1, "frame_count": 96000}
    preview = result(assets, outputs, "nora_preview", window)
    assert preview["channels"] == 1 and preview["frame_count"] == 96000
    assert call(assets, outputs, "nora_preview", dict(window, frame_count=96001))["isError"]
    four = result(assets, outputs, "nora_preview", dict(window, frame_count=192000, delivery="artifact"))
    assert four["channels"] == 1
    assert (outputs / four["artifact"]).stat().st_size == 384044
    assert call(assets, outputs, "nora_preview", dict(window, start_frame=0, frame_count=192001, delivery="artifact"))["isError"]
    pair = {"a": mono["handle"], "b": mono["handle"], "start_frame": 0, "frame_count": 6, "delivery": "artifact"}
    mono_pair = result(assets, outputs, "nora_compare", pair)
    assert mono_pair["channels"] == 1
    assert call(assets, outputs, "nora_compare", dict(pair, b=default["handle"]))["isError"]
    assert result(assets, outputs, "nora_analyze", {"artifact": mono["handle"], "frame_count": 6,
                                                  "start_frame": 0, "bins": 1})["waveform"] == [[0, 0, 6, -32768, 32767]]

    before = set(outputs.iterdir())
    for invalid in (0, 3, 1.5, True, "1", None):
        assert call(assets, outputs, "nora_eval", {"recipe": score, "channels": invalid})["isError"]
    assert call(assets, outputs, "nora_batch", {"recipes": [score], "channels": -1})["isError"]
    assert call(assets, outputs, "nora_sweep", {"recipe": score, "vary": [{"layer": 0, "field": "gain_milli"}],
                                              "variants": [[1000]], "channels": 9})["isError"]
    assert before == set(outputs.iterdir())
    assert cli(assets, outputs, score, "pcm16", ("--channels", "bogus"))[0].returncode != 0
    assert cli(assets, outputs, score, "pcm16", ("--channels", "1", "--channels", "2"))[0].returncode != 0

    if "--bench" in sys.argv:
        timing = {1: [], 2: []}
        file_size = {}
        benchmark_asset = "game-fixture.wav" if REAL_PCM else "mono.wav"
        frames = len(real_pcm) if REAL_PCM else len(impulse)
        benchmark = f"mix {RATE} 192000\nlayer {benchmark_asset} 0 1000 0 0 out={frames}\n"
        for trial in range(13):
            for channels in ([1, 2] if trial % 2 else [2, 1]):
                start = perf_counter()
                receipt = result(assets, outputs, "nora_eval", {"recipe": benchmark, "channels": channels})
                elapsed_ms = (perf_counter() - start) * 1000
                if trial:
                    timing[channels].append(elapsed_ms)
                file_size[channels] = (outputs / receipt["artifact"]).stat().st_size
        print(f"4 s PCM16 movable reel, cold process/warm source: mono {median(timing[1]):.2f} ms vs "
              f"stereo {median(timing[2]):.2f} ms; mono {file_size[1]} bytes vs stereo {file_size[2]} bytes.")

print("Nora: true mono WAV, single-round midpoint, PCM24 pad and Float32 fact, stereo parity and scoped audition cap passed")
