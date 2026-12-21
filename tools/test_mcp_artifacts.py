#!/usr/bin/env python3
"""Verify exact deferred audition files; optionally measure o200k_base JSON token costs."""
import base64
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
BASELINE = os.environ.get("NORA_BASELINE")
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "artifact-test", "version": "1"},
}}


def rpc(assets, outputs, method, params=None, binary=NORA):
    request = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        request["params"] = params
    command = [binary, "mcp", "--assets", str(assets), "--outputs", str(outputs)]
    data = "\n".join(json.dumps(r, separators=(",", ":")) for r in (INIT, request)) + "\n"
    stdout = subprocess.run(command, input=data, capture_output=True, text=True, check=True, timeout=10).stdout
    _, raw = stdout.splitlines()
    response = json.loads(raw)
    assert response["id"] == 1, response
    return response["result"], raw


def tool(assets, outputs, name, args):
    return rpc(assets, outputs, "tools/call", {"name": name, "arguments": args})


def decoded(reply):
    return [base64.b64decode(block["data"], validate=True)
            for block in reply["content"] if block["type"] == "audio"]


def cost(line, encoder):
    without_audio = json.loads(line)
    for block in without_audio["result"]["content"]:
        if block["type"] == "audio":
            del block["data"]
    text_json = json.dumps(without_audio, separators=(",", ":"), ensure_ascii=False)
    return {
        "wire_bytes": len(line.encode()),
        "raw_json_if_text_tokens": len(encoder.encode_ordinary(line)),
        "json_excluding_audio_tokens": len(encoder.encode_ordinary(text_json)),
    }


with tempfile.TemporaryDirectory(prefix="nora-deferred-audition-") as directory:
    root = Path(directory)
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    generator = random.Random(41)
    samples = [generator.randint(-16000, 16000) for _ in range(24000)]
    with wave.open(str(assets / "sample.wav"), "wb") as clip:
        clip.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        clip.writeframes(struct.pack("<24000h", *samples))
    recipe = "mix 48000 30000\nlayer sample.wav 100 {gain} 0 0\n"
    a, _ = tool(assets, outputs, "nora_eval", {"recipe": recipe.format(gain=750)})
    b, _ = tool(assets, outputs, "nora_eval", {"recipe": recipe.format(gain=1000)})
    a, b = a["structuredContent"], b["structuredContent"]
    masters = [(outputs / take["artifact"]).read_bytes() for take in (a, b)]

    window = {"artifact": a["handle"], "start_frame": 100, "frame_count": 24000}
    inline_preview, inline_preview_raw = tool(assets, outputs, "nora_preview", window)
    file_preview, file_preview_raw = tool(assets, outputs, "nora_preview", dict(window, delivery="artifact"))
    assert not file_preview["isError"] and decoded(file_preview) == []
    preview_info = file_preview["structuredContent"]
    assert preview_info["mime_type"] == "audio/wav" and preview_info["start_frame"] == 100
    assert (outputs / preview_info["artifact"]).read_bytes() == decoded(inline_preview)[0]
    reopened, _ = tool(assets, outputs, "nora_preview", {
        "artifact": preview_info["handle"], "start_frame": 0, "frame_count": 24000,
    })
    assert decoded(reopened) == decoded(inline_preview)

    compare_args = {"a": a["handle"], "b": b["handle"], "start_frame": 100, "frame_count": 24000, "match_rms": True}
    inline_compare, inline_compare_raw = tool(assets, outputs, "nora_compare", compare_args)
    file_compare, file_compare_raw = tool(assets, outputs, "nora_compare", dict(compare_args, delivery="artifact"))
    assert not file_compare["isError"] and decoded(file_compare) == []
    info = file_compare["structuredContent"]
    assert info["mime_type"] == "audio/wav" and info["matching"] == "rms"
    auditions = info["auditions"]
    assert len({take["handle"] for take in auditions}) == 2
    assert a["handle"] not in json.dumps(info) and b["handle"] not in json.dumps(info)
    assert [(outputs / take["artifact"]).read_bytes() for take in auditions] == decoded(inline_compare)
    assert [(outputs / take["artifact"]).read_bytes() for take in (a, b)] == masters

    saved = set(outputs.iterdir())
    for invalid in (None, "resource", str(root / "outside.wav")):
        result, _ = tool(assets, outputs, "nora_preview", dict(window, delivery=invalid))
        assert result["isError"] and set(outputs.iterdir()) == saved
    assert not list(outputs.glob(".nora-*.tmp"))

    if os.environ.get("NORA_COUNT_TOKENS") == "1":
        import tiktoken
        enc = tiktoken.get_encoding("o200k_base")
        _, menu = rpc(assets, outputs, "tools/list")
        prior_menu = rpc(assets, outputs, "tools/list", binary=BASELINE)[1] if BASELINE else None
        counts = {
            "encoding": enc.name,
            "fixture": "deterministic synthetic PCM, 0.5 seconds stereo 48 kHz per audition",
            "tool_menu_tokens": len(enc.encode_ordinary(menu)),
            "preview_inline": cost(inline_preview_raw, enc),
            "preview_artifact": cost(file_preview_raw, enc),
            "compare_inline": cost(inline_compare_raw, enc),
            "compare_artifact": cost(file_compare_raw, enc),
        }
        if prior_menu:
            counts["baseline_tool_menu_tokens"] = len(enc.encode_ordinary(prior_menu))
        print(json.dumps(counts, indent=2))
print("Nora: exact playable WAV previews and blind A/B artifacts returned without audio in the tool result")
