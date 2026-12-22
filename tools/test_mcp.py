#!/usr/bin/env python3
"""Black-box Nora MCP integration. Set NORA to the freshly built Nora executable."""
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import tempfile
import wave

NORA = str(Path(os.environ["NORA"]).resolve())

with tempfile.TemporaryDirectory(prefix="nora-mcp-") as work:
    root = Path(work)
    assets, outputs = root / "inputs", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    with wave.open(str(assets / "hit.wav"), "wb") as f:
        f.setparams((1, 2, 48000, 4, "NONE", "not compressed"))
        f.writeframes(struct.pack("<4h", 1000, 2000, -1000, 0))
    proc = subprocess.Popen([NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            bufsize=0)
    def send(line):
        proc.stdin.write(line + b"\n")
    def receive(i):
        assert select.select([proc.stdout], [], [], 5)[0], "server timed out"
        obj = json.loads(proc.stdout.readline())
        assert obj["jsonrpc"] == "2.0" and obj["id"] == i, obj
        return obj
    def rpc(i, method, params=None):
        req = {"jsonrpc":"2.0", "id":i, "method":method}
        if params is not None:
            req["params"] = params
        send(json.dumps(req).encode())
        return receive(i)
    def tool(i, name, args=None):
        return rpc(i,"tools/call",{"name":name,"arguments":args or {}})["result"]
    try:
        assert rpc(0, "tools/list")["error"]["code"] == -32002
        i = rpc("boot", "initialize", {"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"check","version":"1"}})
        assert i["result"]["protocolVersion"] == "2025-11-25"
        send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
        tools = rpc(1,"tools/list")["result"]["tools"]
        assert [t["name"] for t in tools] == ["nora_diagnose","nora_spec","nora_inspect","nora_preflight","nora_eval","nora_preview","nora_compare","nora_batch","nora_assets","nora_output_status","nora_sweep","nora_analyze","nora_library"]
        spec = tool(2,"nora_spec")["content"][0]["text"]
        assert "mix RATE FRAMES" in spec
        info = tool(3,"nora_inspect",{"asset":"hit.wav"})["structuredContent"]
        assert (info["rate"], info["channels"], info["frames"], info["rail_hits"]) == (48000,1,4,0)
        recipe = "# Unicode stays in the recipe: 🎧\nmix 48000 6\nlayer hit.wav 1 1000 0 0\n"
        r = tool(4,"nora_eval",{"recipe":recipe,"output":"mix.wav"})
        assert r["structuredContent"]["artifact"] == "mix.wav", r
        assert r["structuredContent"]["statistics"]["clipped_samples"] == 0
        with wave.open(str(outputs / "mix.wav"),"rb") as f:
            assert (f.getframerate(), f.getnchannels(), f.getnframes()) == (48000,2,6)
            assert struct.unpack("<12h",f.readframes(6)) == (0,0,1000,1000,2000,2000,-1000,-1000,0,0,0,0)
        original=(outputs / "mix.wav").read_bytes()
        assert tool(5,"nora_eval",{"recipe":recipe,"output":"mix.wav"})["isError"]
        assert (outputs / "mix.wav").read_bytes()==original
        assert tool(6,"nora_inspect",{"asset":"missing.wav"})["isError"]
        assert tool(70,"nora_preflight",{"recipe":"mix 48000 2880001\n"})["structuredContent"]["ok"]
        assert tool(7,"nora_eval",{"recipe":"mix 48000 28800001\n","output":"large.wav"})["isError"]
        assert not (outputs / "large.wav").exists()
        send(b'{"jsonrpc":"2.0","id":8,"method":"ping","method":"tools/list"}')
        assert receive(None)["error"]["code"] == -32700
        send(b' '*(100*1024))
        assert receive(None)["error"]["code"] == -32700
        assert rpc(9,"ping")["result"] == {}
        (assets / "link.wav").symlink_to(outputs / "mix.wav")
        assert tool(10,"nora_inspect",{"asset":"link.wav"})["isError"]
        assert tool(11,"nora_inspect",{"asset":"../outputs/mix.wav"})["isError"]
        assert tool(12,"nora_eval",{"recipe":recipe,"output":"../outside.wav"})["isError"]
        assert not (root / "outside.wav").exists()
        (outputs / "link.wav").symlink_to(assets / "hit.wav")
        assert tool(13,"nora_eval",{"recipe":recipe,"output":"link.wav"})["isError"]
        proc.stdin.close()
        assert proc.wait(timeout=5)==0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
print("Nora: MCP framing, discovery, inspect, render, PCM readback and limits passed")
