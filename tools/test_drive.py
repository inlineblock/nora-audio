#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_drive.py; offline and dependency-free."""
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

BINARY = str(Path(os.environ["NORA"]).resolve())
PRESET = (Path(__file__).resolve().parents[1] / "examples" / "Breaker.nore").read_text()
RATE = 48000
SAMPLES = 24611  # Three full 8192-frame blocks and a partial tail.
INPUT = "mix 48000 24611\nlayer stereo.wav 0 1000 0 0\n"
RACK = "effect master preset Breaker.nore\n"
INLINE = ("effect master highpass 110 0.707\neffect master drive 18 -14 1000\n"
          "effect master eq 1450 0.8 2\neffect master lowpass 5300 0.707\n")


def read_pcm(blob):
    from io import BytesIO
    with wave.open(BytesIO(blob), "rb") as reader:
        assert reader.getnframes() == SAMPLES and reader.getnchannels() == 2
        pcm = reader.readframes(SAMPLES)
        return list(struct.iter_unpack("<hh", pcm))


def check_shape(reference, driven):
    # Independent analytic interval integral. The first previous sample is
    # silence; the same expectation applies across every block boundary.
    history = [0.0, 0.0]
    for inputs, outputs in zip(read_pcm(reference), read_pcm(driven)):
        for ch, sample in enumerate(inputs):
            x = sample * 10.0 ** (18.0 / 20.0) / 32768
            prev = history[ch]
            y = ((math.hypot(x, 1) - math.hypot(prev, 1)) / (x - prev)
                 if x != prev else x / math.hypot(x, 1))
            expected = y * 10.0 ** (-14.0 / 20.0) * 32768
            assert abs(expected - outputs[ch]) < 0.501, (ch, expected, outputs[ch])
            history[ch] = x


def test():
    with tempfile.TemporaryDirectory(prefix="nora-drive-") as temp:
        a, o = Path(temp) / "assets", Path(temp) / "outputs"
        a.mkdir()
        o.mkdir()
        with wave.open(str(a / "stereo.wav"), "wb") as w:
            w.setparams((2, 2, RATE, 0, "NONE", ""))
            w.writeframes(b"".join(struct.pack("<hh",
                round(17000 * math.sin(2 * math.pi * 319 * i / RATE)),
                0 if i < 8192 else (9000 if i < 16384 else -9000))
                for i in range(SAMPLES)))
        with subprocess.Popen([BINARY, "mcp", "--assets", str(a), "--outputs", str(o),
                               "--writable-assets"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as proc:
            serial = 0

            def rpc(method, params):
                nonlocal serial
                serial += 1
                proc.stdin.write(json.dumps(dict(jsonrpc="2.0", id=serial, method=method, params=params)) + "\n")
                proc.stdin.flush()
                response = json.loads(proc.stdout.readline())
                assert response["id"] == serial and "error" not in response, response
                return response["result"]

            def call(tool, bad=False, **args):
                files = set(o.iterdir()) if bad else None
                result = rpc("tools/call", {"name": "nora_" + tool, "arguments": args})
                assert result["isError"] == bad, (tool, args, result)
                if bad:
                    assert files == set(o.iterdir())
                return result.get("structuredContent")

            def library(action, bad=False, **kw):
                return call("library", bad=bad, action=action, name="Breaker.nore", **kw)

            def render(recipe, fmt="pcm16"):
                return (o / call("eval", recipe=recipe, format=fmt)["artifact"]).read_bytes()

            rpc("initialize", {"protocolVersion": "2025-11-25"})
            schema = json.dumps(next(t for t in rpc("tools/list", {})["tools"] if t["name"] == "nora_sweep"))
            assert all(f in schema for f in ("drive_db", "trim_db", "wet_milli"))
            first = library("create", text=PRESET)
            assert library("get")["text"] == PRESET
            assert call("inspect", asset="Breaker.nore")["stages"] == ["highpass", "drive", "eq", "lowpass"]
            changed = PRESET.replace("macro push 18", "macro push 22")
            second = library("replace", revision=first["revision"], text=changed)
            assert render(INPUT + RACK) == render(INPUT + INLINE.replace("drive 18", "drive 22"))
            library("replace", bad=True, revision=first["revision"], text=PRESET)
            restored = library("replace", revision=second["revision"], text=PRESET)
            for fmt in ("pcm16", "pcm24", "float32"):
                dry = render(INPUT, fmt)
                assert render(INPUT + "effect master drive 48 -36 0\n", fmt) == dry
                driven = render(INPUT + "effect master drive 18 -14 1000\n", fmt)
                assert driven != dry
                if fmt == "pcm16":
                    check_shape(dry, driven)
                assert call("preflight", recipe=INPUT + RACK, format=fmt)["ok"]
                actual = render(INPUT + RACK, fmt)
                assert actual == render(INPUT + INLINE, fmt)
                batch = call("batch", recipes=[INPUT + RACK, INPUT + INLINE], format=fmt)
                assert all((o / take["artifact"]).read_bytes() == actual for take in batch["takes"])
                (a / "check.nora").write_text(INPUT + RACK)
                target = o / ("dense-" + fmt + ".wav")
                subprocess.run([BINARY, "eval", "check.nora", "--format", fmt, "--out", str(target)],
                               cwd=a, check=True, capture_output=True)
                assert target.read_bytes() == actual
                (a / "check.nora").unlink()

            fields = ["drive_db", "trim_db", "wet_milli"]
            targets = [dict(bus="master", effect=1, field=f) for f in fields]
            rows = [[0, 0, 0], [12, -9, 600], [48, -48, 1000]]
            swept = call("sweep", recipe=INPUT + RACK, vary=targets, variants=rows)
            values = [(o / item["artifact"]).read_bytes() for item in swept["takes"]]
            assert len(set(values)) == len(rows)
            for row, value in zip(rows, values):
                assert value == render(INPUT + INLINE.replace("drive 18 -14 1000", "drive %d %d %d" % tuple(row)))
            for row in ([-1, 0, 0], [49, 0, 0], [1, -49, 0], [1, 1, 0], [1, 0, -1], [1, 0, 1001]):
                call("sweep", bad=True, recipe=INPUT + RACK, vary=targets, variants=[rows[0], row])
            call("sweep", bad=True, recipe=INPUT + RACK,
                 vary=[dict(bus="master", effect=0, field="drive_db")], variants=[[20]])
            for bad in ("49 0 0", "NaN 0 0", "0 -Inf 0", "0 -49 0", "0 1 1",
                        "0 0 1001", "17 0 .5", "0 -10", "2 0 500 extra"):
                call("eval", bad=True, recipe=INPUT + "effect master drive " + bad + "\n")
                library("replace", bad=True, revision=restored["revision"], text="effect 1\ndrive " + bad + "\n")
            assert library("get")["text"] == PRESET
            library("delete", revision=restored["revision"])
            assert not (a / "Breaker.nore").exists()
            proc.stdin.close()
            assert proc.wait(timeout=10) == 0

    print("drive: analytic stereo reference, dry null, full/partial blocks, 3 formats, dense/stream, rack CRUD and sweep bounds passed")


if __name__ == "__main__":
    test()
