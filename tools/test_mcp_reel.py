#!/usr/bin/env python3
"""MCP reel contract over deterministic synthetic PCM."""
import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import wave

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--nora", default=os.getenv("NORA"), required=not os.getenv("NORA"))
args = parser.parse_args()
binary = str(Path(args.nora).resolve())

def rpc(assets, outputs, name, arguments):
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
        "capabilities": {}, "clientInfo": {"name": "reel-test", "version": "1"}}}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    request = "\n".join(map(json.dumps, (init, call))) + "\n"
    raw = subprocess.run([binary, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
        input=request, text=True, capture_output=True, check=True, timeout=10).stdout
    return json.loads(raw.splitlines()[1])["result"]

def source(asset, document):
    return {"asset": asset, "license": "CC0-1.0", "reference": "https://example.com/synthetic/" + document}

with tempfile.TemporaryDirectory(prefix="nora-reel-") as tmp:
    root = Path(tmp)
    assets, outputs = root / "assets", root / "output"
    assets.mkdir(); outputs.mkdir()
    with wave.open(str(assets / "recording.wav"), "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        w.writeframes(bytes.fromhex("0010 0230 0150 2050 0200 0111 0112 0114"))
    recipe = ("mix 48000 8\ncue begin 0\ncue boundary 4\ncue last 7\n"
              "layer recording.wav 0 1000 0 0 in=0 out=4\nlayer recording.wav 4 1000 0 0 in=4 out=8\n")
    reel = {"takes": [{"name": "lead", "end_frame": 4}, {"name": "trail", "end_frame": 8}],
        "sources": [source("recording.wav", "fixture-a")]}
    request = {"recipe": recipe, "channels": 1, "reel": reel}
    response = rpc(assets, outputs, "nora_eval", request)
    assert not response["isError"], response
    receipt = response["structuredContent"]
    assert receipt["reel"] == {"version": 1, "sample_rate": 48000, "sources": reel["sources"], "takes": [
      {"name": "lead", "start_frame": 0, "end_frame": 4,
       "markers": [{"name": "begin", "frame": 0, "take_frame": 0}],
       "layers": [{"asset": "recording.wav", "start_frame": 0, "source_in_frame": 0, "source_out_frame": 4}]},
      {"name": "trail", "start_frame": 4, "end_frame": 8,
       "markers": [{"name": "boundary", "frame": 4, "take_frame": 0}, {"name": "last", "frame": 7, "take_frame": 3}],
       "layers": [{"asset": "recording.wav", "start_frame": 4, "source_in_frame": 4, "source_out_frame": 8}]}]}
    old = rpc(assets, outputs, "nora_eval", {"recipe": recipe, "channels": 1})["structuredContent"]
    assert "reel" not in old
    assert (outputs / receipt["artifact"]).read_bytes() == (outputs / old["artifact"]).read_bytes()
    baseline = set(outputs.iterdir())
    rejected = []
    for edit in (
        lambda r: r["takes"][0].update(end_frame=5),
        lambda r: r["takes"][1].update(end_frame=7),
        lambda r: r["takes"][1].update(name="lead"),
        lambda r: r["takes"][1].update(end_frame=4),
        lambda r: r["sources"].append(copy.deepcopy(r["sources"][0])),
        lambda r: r["sources"][0].update(asset="absent.wav"),
        lambda r: r["sources"][0].update(reference="file:///etc/passwd"),
        lambda r: r["sources"][0].update(license=""),
        lambda r: r["sources"].clear(),
        lambda r: r.update(unknown="data"),
        lambda r: r["takes"][0].update(name="two words"),
    ):
        bad = copy.deepcopy(reel); edit(bad)
        rejected.append(dict(request, reel=bad))
    rejected.extend([dict(request, reel=None), dict(request, recipe=recipe.replace(" out=4", "")),
        dict(request, recipe=recipe.replace(" out=4", " out=4 resample")),
        dict(request, recipe=recipe.replace(" out=4", " out=4 plays=2")),
        dict(request, recipe=recipe.replace(" out=8", " out=9"))])
    for bad in rejected:
        result = rpc(assets, outputs, "nora_eval", bad)
        assert result["isError"], (bad, result)
        assert set(outputs.iterdir()) == baseline
    print(f"PASS versioned reel manifest, exact boundaries, existing eval bytes unchanged; {len(rejected)} invalid requests publish nothing")
