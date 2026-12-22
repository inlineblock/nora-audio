#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_preflight.py"""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


def verify(root):
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    with wave.open(str(assets / "Bowl_Loop.wav"), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<16h", *range(16)))
    (assets / "alias.wav").symlink_to(assets / "Bowl_Loop.wav")
    # Exact shape is valid; float sample itself is deliberately not.
    (assets / "BadFloat.wav").write_bytes(
        struct.pack("<4sI4s4sIHHIIHH4sIf", b"RIFF", 40, b"WAVE", b"fmt ", 16,
                    3, 1, 48000, 192000, 4, 32, b"data", 4, float("nan"))
    )
    with subprocess.Popen([os.environ["NORA"], "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
        index = 0

        def rpc(method, params):
            nonlocal index
            index += 1
            request = {"jsonrpc":"2.0","id":index,"method":method,"params":params}
            server.stdin.write((json.dumps(request) + "\n").encode())
            server.stdin.flush()
            reply = json.loads(server.stdout.readline())
            assert reply["id"] == index and "error" not in reply, reply
            return reply["result"]

        def call(name, recipe, **options):
            return rpc("tools/call", {"name":name,"arguments":{"recipe":recipe,**options}})

        def fail(recipe, line, field, reason, resource=None):
            result = call("nora_preflight", recipe)
            assert result["isError"], result
            data = result["structuredContent"]
            expected={"ok":False, "line":line, "field":field, "error":reason}
            if resource is not None:expected["resource"]=resource
            assert data == expected, data
            assert not any(outputs.iterdir())

        rpc("initialize", {"protocolVersion":"2025-11-25","capabilities":{},
                           "clientInfo":{"name":"preflight-check","version":"1"}})
        tools = rpc("tools/list", {})["tools"]
        assert next(tool for tool in tools if tool["name"] == "nora_preflight")["annotations"]["readOnlyHint"]
        intro = "# Pier Nine\n\nmix 48000 96\nbus Wide master\ncue wall 24\n"
        good = intro+"layer Bowl_Loop.wav 0 900 0 0 out=8 resample bus=Wide\n"+                     "layer Bowl_Loop.wav @wall 500 0 0 out=8 resample bus=Wide\n"
        pre = call("nora_preflight", good, channels=1, format="pcm24")
        assert not pre["isError"], pre
        estimates = pre["structuredContent"]
        assert estimates == {
            "ok": True, "rate":48000, "frames":96, "channels":1, "sample_format":"pcm24",
            "output_pcm_bytes":288, "assets":1, "input_read_bytes_est":76,
            "decoded_audio_bytes_est":32, "flac_index_bytes_upper":0,
            "flac_initial_work_units_upper":0, "frame_visits":128, "resampler_work_units":305472,
            "voice_work_units":0, "voice_bytes_peak_est":0,
            "bus_work_units":96, "q20_bus_bytes_upper":3072, "room_effects":0,
            "room_budget_checked":True, "pcm_checked":False,
        }, estimates
        assert not any(outputs.iterdir())
        fail(good.replace("@wall", "@missing"), 7, "start", "unknown cue; define cue NAME FRAME before using @NAME")
        fail(good.replace("out=8", "out=300", 1), 6, "in/out", "source range outside recording or empty")
        fail(good.replace(" out=8 resample", " out=8", 1), 6, "resample", "sample-rate mismatch; add resample to the layer")
        fail(good.replace("Bowl_Loop.wav", "../private.wav", 1), 6, "asset", "WAV or FLAC asset must be a portable basename")
        private_file = "asset must be a private regular file, not a link"
        fail(good.replace("Bowl_Loop.wav", "alias.wav", 1), 6, "asset", private_file)
        linked = assets / "linked.wav"
        os.link(assets / "Bowl_Loop.wav", linked)
        try:
            fail(good.replace("Bowl_Loop.wav", linked.name, 1), 6, "asset", private_file)
            fail(good, 6, "asset", private_file)
        finally:
            linked.unlink()
        restored = call("nora_preflight", good, channels=1, format="pcm24")
        assert not restored["isError"] and restored["structuredContent"] == estimates, restored
        fail(good.replace("Bowl_Loop.wav", "absent.wav", 1), 6, "asset", "cannot read asset",resource="absent.wav")
        fail(good.replace("Wide master", "Wide Nonexistent"), None, "graph", "bus routes to an unknown output bus")
        fail(intro+"effect Wide reverb Bowl_Loop.wav 1 .5", None, "reverb", "reverb impulse rate must match the mix; resample it first")

        room = call("nora_preflight", good+"effect Wide delay 1 1")
        assert not room["isError"] and room["structuredContent"]["room_effects"] == 1, room
        assert not room["structuredContent"]["room_budget_checked"], room
        invalid = "mix 48000 2\nlayer BadFloat.wav 0 1000 0 0"
        assert not call("nora_preflight", invalid)["isError"]
        assert call("nora_eval", invalid)["isError"]
        assert not any(outputs.iterdir())
        rendered = call("nora_eval",good,channels=1,format="pcm24")
        assert not rendered["isError"], rendered
        wav = (outputs / rendered["structuredContent"]["artifact"]).read_bytes()
        payload_start = wav.index(b"data")
        assert struct.unpack_from("<I", wav, payload_start + 4)[0] == estimates["output_pcm_bytes"]
        server.stdin.close()
        assert server.wait(timeout=10) == 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nora-preflight-") as temp:
        verify(Path(temp))
    print("Nora: compact located errors, metadata-only budgets, render parity and scoped WAV checks passed")
