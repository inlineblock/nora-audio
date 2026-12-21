#!/usr/bin/env python3
"""Black-box scoped PCM24/Float32 MCP master, analysis and long-file preview tests."""
import base64
import io
import json
import math
import os
from pathlib import Path
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import perf_counter
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "masters-test", "version": "1"},
}}


def call(assets, outputs, tool, arguments):
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    request = "\n".join(map(json.dumps, (INIT, req))) + "\n"
    raw = subprocess.run([NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                         input=request, text=True, capture_output=True, check=True, timeout=10).stdout.splitlines()
    assert len(raw) == 2 and json.loads(raw[1])["id"] == 1
    return json.loads(raw[1])["result"], len(raw[1].encode())


def result(assets, outputs, tool, arguments):
    reply, _ = call(assets, outputs, tool, arguments)
    assert not reply["isError"], (tool, reply)
    return reply["structuredContent"]


def wave_header(fmt, rate, channels, payload_bytes):
    kind, width = (1, 3) if fmt == "pcm24" else (3, 4)
    block = channels * width
    size = 36 + payload_bytes + payload_bytes % 2
    return b"RIFF" + struct.pack("<I", size) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, kind, channels, rate, rate * block, block, width * 8,
    ) + b"data" + struct.pack("<I", payload_bytes)


def codec24(data):
    return b"".join(sample.to_bytes(3, "little", signed=True) for sample in data)


def write_wide(path, values, fmt, rate=48000, channels=1):
    samples = codec24(values) if fmt == "pcm24" else struct.pack(f"<{len(values)}f", *values)
    path.write_bytes(wave_header(fmt, rate, channels, len(samples)) + samples + b"\0" * (len(samples) % 2))


def sparse_wide(path, frames, fmt, channels=2, rate=48000, tail=b""):
    width = 3 if fmt == "pcm24" else 4
    size = frames * channels * width
    with path.open("wb") as file:
        file.write(wave_header(fmt, rate, channels, size))
        file.truncate(file.tell() + size + size % 2)
        if tail:
            file.seek(44 + size - len(tail))
            file.write(tail)


def read_pcm16(byte_string):
    with wave.open(io.BytesIO(byte_string), "rb") as file:
        assert file.getsampwidth() == 2
        return tuple(sample[0] for sample in struct.iter_unpack("<h", file.readframes(file.getnframes())))


with tempfile.TemporaryDirectory(prefix="nora-mcp-hd-") as scratch:
    root = Path(scratch)
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    q20_full = 1 << 35
    source24 = [1, -1, 5, -5, 8_388_607, -8_388_608, 0, 0]
    source_float = [1.0 / (1 << 23), -1.0 / (1 << 23), 3.25, -3.25, 0.0, 0.0, 0.0, 0.0]
    write_wide(assets / "pads.wav", source24, "pcm24")
    write_wide(assets / "headroom.wav", source_float, "float32")
    write_wide(assets / "nan.wav", [math.nan], "float32")
    write_wide(assets / "unsupported.wav", [9.0], "float32")

    recipes = {
        "pcm24": "mix 48000 8\nbus Foley master\nlayer pads.wav 0 1000 0 0 bus=Foley\n",
        "float32": "mix 48000 8\nbus Foley master\n" + "layer headroom.wav 0 4000 0 0 bus=Foley\n" * 4,
    }
    receipts = {}
    for fmt, recipe in recipes.items():
        receipt = result(assets, outputs, "nora_eval", {"recipe": recipe, "format": fmt})
        assert receipt["sample_format"] == fmt == receipt["statistics"]["sample_format"]
        (assets / "verify.nora").write_text(recipe)
        independent = assets / "cli-verify.wav"
        subprocess.run([NORA, "eval", "verify.nora", "--out", independent, "--format", fmt],
                       cwd=assets, capture_output=True, text=True, check=True, timeout=10)
        assert independent.read_bytes() == (outputs / receipt["artifact"]).read_bytes()
        independent.unlink()
        receipts[fmt] = receipt

    packed = result(assets, outputs, "nora_analyze", {"artifact": receipts["pcm24"]["handle"], "bins": 8})
    assert packed["sample_format"] == "pcm24"
    assert packed["channels"][0]["rail_samples"] == 2 and packed["rail_locations"][:2] == [[0, 4], [1, 4]]
    assert packed["waveform"][0] == [0, 0, 1, "4096", "4096"]
    hot = receipts["float32"]
    assert hot["statistics"]["over_full_scale_samples"] == 4 and hot["statistics"]["clipped_samples"] == 0
    assert result(assets, outputs, "nora_inspect", {"artifact": hot["handle"]})["over_full_scale_samples"] == 4
    analysis = result(assets, outputs, "nora_analyze", {"artifact": hot["handle"], "meters": True})
    assert analysis["channels"][0]["peak_q20_pcm"] == str(52 * q20_full)
    assert analysis["channels"][0]["over_full_scale_samples"] == 2
    assert analysis["channels"][0]["rail_samples"] == 0
    assert analysis["meters"]["true_peak"]["dbtp"] >= 20 * math.log10(52) - 0.000001
    assert analysis["meters"]["loudness"]["lufs"] is None
    assert result(assets, outputs, "nora_inspect", {"asset": "pads.wav"})["sample_format"] == "pcm24"

    window = {"artifact": hot["handle"], "start_frame": 0, "frame_count": 8}
    rendered_preview, _ = call(assets, outputs, "nora_preview", window)
    deferred = result(assets, outputs, "nora_preview", dict(window, delivery="artifact"))
    audio = next(block for block in rendered_preview["content"] if block["type"] == "audio")
    preview = base64.b64decode(audio["data"], validate=True)
    assert deferred["audition_shift"] == 6 and deferred["source_format"] == "float32"
    assert preview == (outputs / deferred["artifact"]).read_bytes()
    assert read_pcm16(preview)[4:8] == (26624, 26624, -26624, -26624)
    comparison = result(assets, outputs, "nora_compare", {
        "a": receipts["pcm24"]["handle"], "b": hot["handle"], "start_frame": 0, "frame_count": 8,
        "delivery": "artifact",
    })
    assert comparison["source_formats"] == ["pcm24", "float32"] and comparison["audition_shift"] == 6
    assert (outputs / comparison["auditions"][1]["artifact"]).read_bytes() == preview

    # A large, valid source can be discovered and seek-previewed without
    # loading all of it. The exact 4 s output is larger than the inline cap.
    long_frames, last_sample = 60 * 96000, (256, -256)
    sparse_wide(assets / "tackle-session.wav", long_frames, "pcm24", rate=96000, tail=codec24(last_sample))
    assert "tackle-session.wav" in result(assets, outputs, "nora_assets", {})["assets"]
    assert result(assets, outputs, "nora_inspect", {"asset": "tackle-session.wav"}) == {
        "ok": True, "rate": 96000, "channels": 2, "frames": long_frames, "sample_format": "pcm24", "metered": False,
    }
    audition = {"asset": "tackle-session.wav", "start_frame": long_frames - 384000, "frame_count": 384000}
    assert call(assets, outputs, "nora_preview", audition)[0]["isError"]
    deferred_long = result(assets, outputs, "nora_preview", dict(audition, delivery="artifact"))
    sample_file = outputs / deferred_long["artifact"]
    with wave.open(str(sample_file), "rb") as file:
        assert file.getnframes() == 384000
        file.setpos(383999)
        assert file.readframes(1) == struct.pack("<hh", 1, -1)
    analysis = result(assets, outputs, "nora_analyze", {
        "asset": "tackle-session.wav", "start_frame": long_frames - 1, "frame_count": 1, "bins": 1,
    })
    assert analysis["waveform"] == [[0, long_frames - 1, long_frames, "1048576", "1048576"],
                                    [1, long_frames - 1, long_frames, "-1048576", "-1048576"]]
    oversized = dict(audition, start_frame=audition["start_frame"] - 1, frame_count=384001, delivery="artifact")
    assert call(assets, outputs, "nora_preview", oversized)[0]["isError"]

    # The decoder charges Vec<i64> resident usage before reading a second 12 MiB
    # packed input, not after allocating and expanding it.
    sparse_wide(assets / "wide-a.wav", 2097152, "pcm24")
    sparse_wide(assets / "wide-b.wav", 2097152, "pcm24")
    batch_recipes = [f"mix 48000 1\nlayer wide-{name}.wav 0 1000 0 0 out=1\n" for name in "aba"]
    batch = result(assets, outputs, "nora_batch", {"recipes": batch_recipes, "format": "float32"})
    assert batch["sample_format"] == "float32" and batch["decoded_bytes"] == 32 * 1024 * 1024
    assert ["handle" in receipt for receipt in batch["takes"]] == [True, False, True]
    assert "decoded" in batch["takes"][1]["error"]
    sweep = result(assets, outputs, "nora_sweep", {"recipe": recipes["pcm24"],
                   "vary": [{"layer": 0, "field": "gain_milli"}], "variants": [[1000], [500]], "format": "pcm24"})
    assert sweep["sample_format"] == "pcm24" and sweep["cache_hits"] == 1
    assert (outputs / sweep["takes"][0]["artifact"]).read_bytes() == (outputs / receipts["pcm24"]["artifact"]).read_bytes()
    before = set(outputs.iterdir())
    (assets / "shadow.wav").symlink_to(outputs / hot["artifact"])
    for name in ("nan.wav", "unsupported.wav", "shadow.wav", "../outputs/" + hot["artifact"]):
        bad, _ = call(assets, outputs, "nora_eval", {"recipe": f"mix 48000 1\nlayer {name} 0 1000 0 0\n", "format": "float32"})
        assert bad["isError"] and set(outputs.iterdir()) == before

    # Named rooms use the same authorized loader and preserve wide IR taps.
    write_wide(assets / "room-hit.wav", [49153], "pcm24")
    write_wide(assets / "room-ir.wav", [4194305, -1048579], "pcm24")
    room_recipe = (
        "mix 48000 4\nbus CLOSE master\nlayer room-hit.wav 0 1000 0 0 bus=CLOSE\n"
        "effect CLOSE reverb room-ir.wav 0 1\n"
    )
    room = result(assets, outputs, "nora_batch", {"recipes": [room_recipe] * 2, "format": "pcm24"})
    assert room["decoded_assets"] == 2 and room["decoded_bytes"] == 24 and room["cache_hits"] == 2
    expected_end = codec24([24577, 24577, -6144, -6144, 0, 0, 0, 0])
    for take in room["takes"]:
        assert (outputs / take["artifact"]).read_bytes().endswith(expected_end)
        meter = result(assets, outputs, "nora_analyze", {"artifact": take["handle"], "bins": 4})
        assert meter["waveform"][0] == [0, 0, 1, str(24577 * 4096), str(24577 * 4096)]
    (assets / "secret-ir.wav").symlink_to(outputs / hot["artifact"])
    bad_ir, _ = call(assets, outputs, "nora_eval", {
        "recipe": room_recipe.replace("room-ir.wav", "secret-ir.wav"), "format": "pcm24",
    })
    assert bad_ir["isError"]

    if "--bench" in sys.argv:
        # Cold process, warm filesystem with deterministic sparse input. This
        # measures open/scan/seek/decode/export/atomic publish, not playback.
        timings = []
        for i in range(13):
            start = perf_counter()
            preview, reply_bytes = call(assets, outputs, "nora_preview", dict(audition, delivery="artifact"))
            elapsed_ms = (perf_counter() - start) * 1000
            assert not preview["isError"]
            if i:
                timings.append(elapsed_ms)
        print(f"4s/96k PCM24 range from 60s source: median {median(timings):.2f} ms; "
              f"tested range {min(timings):.2f}–{max(timings):.2f} ms; {reply_bytes} response bytes, "
              f"{sample_file.stat().st_size} PCM16 artifact bytes.")

print("Nora: scoped PCM24/Float32 master parity, wide analysis, derived A/B, 4s seek, and source/decoded limits passed")
