#!/usr/bin/env python3
"""Black-box scoped asset discovery, sweep and analysis contracts."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


BINARY = str(Path(os.environ["NORA"]).resolve())
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "sweep-test", "version": "1"},
}}


def call(assets, outputs, tool, arguments):
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": tool, "arguments": arguments,
    }}
    raw = subprocess.run(
        [BINARY, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
        input="\n".join(map(json.dumps, (INIT, request))) + "\n",
        capture_output=True, text=True, check=True, timeout=10,
    ).stdout
    init, response = map(json.loads, raw.splitlines())
    assert init["result"]["protocolVersion"] == "2025-11-25"
    assert response["id"] == 1
    return response["result"]


def write_pcm(path, samples, rate=48000):
    with wave.open(str(path), "wb") as clip:
        clip.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        clip.writeframes(struct.pack(f"<{len(samples)}h", *samples))


with tempfile.TemporaryDirectory(prefix="nora-sweep-") as directory:
    root = Path(directory)
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    source = [0, 20000, 32767, -32768, 6000, -4000, 0, 0]
    write_pcm(assets / "contact.wav", source)
    write_pcm(assets / "clip-44k.wav", source, 44100)
    for i in reversed(range(67)):
        write_pcm(assets / f"sample-{i:02}.wav", source)
    write_pcm(root / "outside.wav", source)
    write_pcm(outputs / "output-only.wav", source)
    (assets / "alias.wav").symlink_to(root / "outside.wav")
    (assets / "folder.wav").mkdir()
    os.mkfifo(assets / "pipe.wav")
    (assets / ".hidden.wav").write_bytes(b"opaque")
    (assets / "readme.txt").write_text("not a wave")
    with (assets / "oversized.wav").open("wb") as file:
        file.truncate(512 * 1024 * 1024 + 1)
    inventory = ["clip-44k.wav", "contact.wav"] + [f"sample-{i:02}.wav" for i in range(67)]
    listed = []
    cursor = None
    for _ in range(4):
        args = {"limit": 23}
        if cursor is not None:
            args["after"] = cursor
        page = call(assets, outputs, "nora_assets", args)
        assert not page["isError"], page
        fields = page["structuredContent"]
        assert set(fields) == {"assets", "next_after"}
        listed.extend(fields["assets"])
        cursor = fields["next_after"]
        if cursor is None:
            break
    assert cursor is None and listed == inventory
    for invalid in ({"after": "../outside.wav"}, {"after": str(assets / "contact.wav")}, {"limit": 65}):
        assert call(assets, outputs, "nora_assets", invalid)["isError"]

    recipe = "mix 48000 96\nlayer contact.wav 0 1000 0 0 in=0 out=8\n"
    targets = [{"layer": 0, "field": field} for field in ("start_frame", "gain_milli", "pan_milli")]
    rows = [[i, 1000 if i < 2 else 750, 0 if i < 2 else -125] for i in range(32)]
    request = {"recipe": recipe, "vary": targets, "variants": rows}
    sweep = call(assets, outputs, "nora_sweep", request)
    assert not sweep["isError"], sweep
    manifest = sweep["structuredContent"]
    assert (manifest["decoded_assets"], manifest["cache_hits"]) == (1, 31)
    assert len({take["handle"] for take in manifest["takes"]}) == 32
    for (first, gain, pan), take in zip(rows, manifest["takes"]):
        direct = call(assets, outputs, "nora_eval", {
            "recipe": f"mix 48000 96\nlayer contact.wav {first} {gain} {pan} 0 in=0 out=8\n",
        })["structuredContent"]
        assert hashlib.sha256((outputs / take["artifact"]).read_bytes()).digest() == (
            hashlib.sha256((outputs / direct["artifact"]).read_bytes()).digest()
        )
    lean_request = len(json.dumps(request, separators=(",", ":")).encode())
    direct_request = len(json.dumps({"recipes": [
        f"mix 48000 96\nlayer contact.wav {i} {gain} {pan} 0 in=0 out=8\n" for i, gain, pan in rows
    ]}, separators=(",", ":")).encode())
    assert lean_request < direct_request

    baseline = {entry.name for entry in outputs.iterdir()}
    for invalid in (
        dict(request, vary=[{"layer": 0, "field": "path"}]),
        dict(request, vary=[targets[0], targets[0]], variants=[[1, 2]]),
        dict(request, variants=[rows[0], [1, 4500, 0]]),
        dict(request, variants=[rows[0], [1, "two", 0]]),
        dict(request, variants=[rows[0], [1, 2.0, 0]]),
        dict(request, variants=[rows[0], [1, 2]]),
        dict(request, variants=rows + rows[:1]),
        dict(request, recipe=recipe.replace("48000 96", "48000 90001")),
        dict(request, vary=[{"layer": 0, "field": "source_in_frame"}], variants=[[8]]),
        dict(request, recipe=recipe + "layer contact.wav 6 1000 0 0 xfade=2\n"),
    ):
        assert call(assets, outputs, "nora_sweep", invalid)["isError"], invalid
        assert {entry.name for entry in outputs.iterdir()} == baseline

    first, shifted = (take["handle"] for take in manifest["takes"][:2])
    pair = call(assets, outputs, "nora_compare", {
        "a": first, "b": shifted, "start_frame": 0, "b_start_frame": 1, "frame_count": 8,
    })
    assert not pair["isError"]
    assert pair["structuredContent"]["b_start_frame"] == 1
    clips = [base64.b64decode(block["data"], validate=True) for block in pair["content"] if block["type"] == "audio"]
    assert len(clips) == 2 and clips[0] == clips[1]

    window = call(assets, outputs, "nora_analyze", {
        "asset": "contact.wav", "start_frame": 1, "frame_count": 4, "bins": 2, "rail_limit": 1, "meters": True,
    })
    assert not window["isError"], window
    data = window["structuredContent"]
    assert len(window["content"]) == 1 and window["content"][0]["type"] == "text"
    assert (data["rate"], data["start_frame"], data["frames"]) == (48000, 1, 4)
    assert data["waveform"] == [[0, 1, 3, 20000, 32767], [0, 3, 5, -32768, 6000]]
    assert data["rail_locations"] == [[0, 2]] and data["omitted_rail_locations"] == 1
    assert data["channels"][0]["peak_pcm"] == 32768 and data["channels"][0]["rail_samples"] == 2
    assert data["channels"][0]["sum_squares_pcm"] == str(sum(s*s for s in source[1:5]))
    assert data["meters"]["true_peak"]["dbtp"] >= 0
    assert data["meters"]["loudness"] == {"lufs": None, "complete_blocks": 0, "gated_blocks": 0}
    alternative = call(assets, outputs, "nora_analyze", {
        "asset": "clip-44k.wav", "bins": 0, "rail_limit": 0, "meters": True,
    })["structuredContent"]
    assert alternative["waveform"] == [] and alternative["rail_locations"] == []
    assert "unavailable" in alternative["meters"]["true_peak"]
    assert call(assets, outputs, "nora_analyze", {"artifact": first})["structuredContent"]["frames"] == 96
    for invalid in ({"asset": "alias.wav"}, {"asset": "../outside.wav"},
                    {"asset": "contact.wav", "bins": 65}, {"asset": "contact.wav", "frame_count": 2}):
        assert call(assets, outputs, "nora_analyze", invalid)["isError"]

print(f"Nora: scoped 69-name asset catalog, 32 exact typed variants ({lean_request} vs {direct_request} request bytes), aligned A/B and bounded analysis passed")
