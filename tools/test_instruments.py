#!/usr/bin/env python3
"""Black-box Instruments tests, CLI + MCP. NORA=/abs/path/nora python3 tools/test_instruments.py"""
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

BIN = str(Path(os.environ["NORA"]).resolve())


def write(name, signal, rate=48000):
    with wave.open(str(assets / name), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(struct.pack(f"<{len(signal)}h", *signal))


def rpc(tool, args, fail=False):
    messages = [{"jsonrpc": "2.0", "method": "initialize", "id": 1,
                 "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "method": "tools/call", "id": 2,
                 "params": {"name": "nora_" + tool, "arguments": args}}]
    data = "".join(json.dumps(m) + "\n" for m in messages)
    run = subprocess.run([BIN, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                         input=data, cwd=root, check=True, capture_output=True, text=True, timeout=8)
    result = json.loads(run.stdout.splitlines()[-1])["result"]
    assert result["isError"] == fail, (tool, result)
    return result.get("structuredContent")


def render(recipe, fail=False):
    (assets / "song.nora").write_text(recipe)
    target = assets / "render.wav"
    if target.exists():
        target.unlink()
    run = subprocess.run([BIN, "eval", "song.nora", "--out", target.name],
                         capture_output=True, cwd=assets, text=True, timeout=8)
    remote = rpc("eval", {"recipe": recipe}, fail)
    if fail:
        assert run.returncode and not target.exists() and "panic" not in run.stderr.lower(), run
        return
    assert run.returncode == 0, run.stderr
    assert (outputs / remote["artifact"]).read_bytes() == target.read_bytes(), recipe
    with wave.open(str(target), "rb") as w:
        data = struct.unpack(f"<{2*w.getnframes()}h", w.readframes(w.getnframes()))
    return data[::2], data[1::2]


with tempfile.TemporaryDirectory(prefix="nora-bank-") as work:
    root = Path(work)
    assets, outputs = root / "assets", root / "outputs"
    assets.mkdir()
    outputs.mkdir()
    for name, value in (("a", 1270), ("b", 2540), ("c", 3810)):
        write(name + ".wav", [value] * 600)

    bank = assets / "kit.nori"
    header = "mix 48000 4000\ninstrument d kit.nori\n"
    bank.write_text("""# Recorded levels stay intact.
instrument 1 dynamics=recorded
zone 36 36 36 1 79 a.wav
zone 36 36 36 80 127 b.wav
zone 36 36 36 80 127 c.wav gain=500
zone 42 42 42 1 127 b.wav choke=1
zone 46 46 46 1 127 a.wav choke=1
""")
    recipe = header + """bus drums master
cue offbeat 700
note d 0 36 79 bus=drums
note d @offbeat 36 80 bus=drums
note d 1400 36 127 pan=-1000
note d 2100 36 80 gain=-500
note d 2800 46 100 pan=-1000
note d 3000 42 100 pan=1000
"""
    left, right = render(recipe)
    assert (left[0], left[700], left[1400], right[1400], left[2100]) == (1270, 2540, 1905, 0, -1270)
    assert (left[3000], left[3072], left[3144], right[3000]) == (1270, 635, 0, 2540)
    expected = (assets / "render.wav").read_bytes()
    batch = rpc("batch", {"recipes": [recipe, recipe]})
    assert [ (outputs / take["artifact"]).read_bytes() for take in batch["takes"] ] == [expected] * 2
    info = rpc("inspect", {"asset": "kit.nori"})
    assert info["zones"][1] == {"keys":[36,36],"velocity":[80,127],"root":36,"takes":2,"choke":0}
    assert info["dynamics"] == "recorded"
    assert "kit.nori" not in rpc("assets", {})["assets"]
    assert rpc("assets", {"kind":"instrument"})["assets"] == ["kit.nori"]
    rpc("assets", {"kind":"instrument", "after":"a.wav"}, True)
    rpc("assets", {"kind":"invalid"}, True)
    sweep = dict(recipe=recipe, vary=[{"layer":0,"field":"start_frame"}], variants=[[1],[2]])
    rpc("sweep", sweep, True)
    sweep.update(vary=[{"layer":0,"field":"pan_milli"}])
    rpc("sweep", sweep)

    linear = assets / "voice.nori"
    linear.write_text("instrument 1\nzone 60 60 60 1 127 a.wav release=20\n")
    simple = "mix 48000 4000\ninstrument v voice.nori\n"
    left, _ = render(simple + "note v 0 60 64 duration=120\nnote v 3900 60 127\n")
    assert (left[0], left[109], left[119], left[120], left[-11], left[-1]) == (640,320,0,0,635,0)
    body = "".join(f"note v {i} 60 127 duration=1\n" for i in range(512))
    assert render(simple + body)[0][:512] == (1270,) * 512
    # Sparse MCP events can reuse voice slots. Dense and stream renderers
    # still both reject 513 simultaneous contributions.
    extended = rpc("eval", {"recipe": simple + body + "note v 0 60 1\n"})
    assert extended["statistics"]["peak_pcm"] == 1280
    render(simple + "note v 0 60 1 duration=1\n" * 513, True)

    # Same input, different pitch or duration: a conversion-cache key must
    # distinguish both. Compare the MCP batch and CLI sample-for-sample.
    tone = [round(5000 * math.sin(2 * math.pi * 440 * n / 48000)) for n in range(48000)]
    write("tone.wav", tone)
    linear.write_text("instrument 1\nzone 48 72 60 1 127 tone.wav release=40\n")
    pitched = """mix 48000 82000
instrument v voice.nori
note v 0 48 127 duration=24000
note v 25000 72 127 duration=24000
note v 50000 67 127 duration=24000
note v 75000 67 127 duration=9000
"""
    left, _ = render(pitched)
    for start, frequency in [(0,220),(25000,880),(50000,659.255)]:
        segment = left[start:start+24000]
        cycles = sum(a <= 0 < b for a, b in zip(segment, segment[1:]))
        assert abs(cycles*2-frequency) < 3, (cycles, frequency)
    assert left[-1] == 0 and left[75000:78000] == left[50000:53000]
    expected = (assets / "render.wav").read_bytes()
    batch = rpc("batch", {"recipes": [pitched, pitched]})
    assert all((outputs / take["artifact"]).read_bytes() == expected for take in batch["takes"])
    work = rpc("preflight", {"recipe": pitched})
    assert work["assets"] == 1 and work["resampler_work_units"] > 0 and work["frame_visits"] == 161000
    # A pitched source can land exactly on the mix clock.
    write("half.wav", tone[:2000], 24000)
    linear.write_text("instrument 1\nzone 60 72 60 1 127 half.wav\n")
    assert render(simple+"note v 0 72 127\n")[0][:2000] == tuple(tone[:2000])

    for bad in ("note d 0 35 1", "note d 0 36 0", "note d 0 36 128", "note d 0 36 1 gain=1 gain=1",
                "note d 0 36 1 duration=0", "note d 0 36 1 bus=unknown", "note d 0 36 1 pan=1001",
                "note d 1 42 80\nnote d 0 46 80", "note d 0 46 80\nnote d 0 42 80",
                "instrument d kit.nori", "instrument bad ../kit.nori", "instrument bad ../assets/kit.nori",
                "note d 0 36 1\nlayer b.wav 500 1000 0 0 xfade=100"):
        render(header + bad + "\n", True)
    row = "zone 36 36 36 1 127 a.wav\n"
    song = header + "note d 0 36 127\n"
    # A long authored map is not invalid merely because it contained a
    # 257th equal-range alternate. Preserve the original one-take PCM.
    bank.write_text("instrument 1\n"+row)
    previous=render(song)
    bank.write_text("instrument 1\n"+row*257)
    info=rpc("inspect", {"asset":"kit.nori"})
    assert info["zone_count"]==1 and info["zones"][0]["takes"]==257
    assert render(song)==previous
    for bad in ("instrument 2\n"+row, "instrument 1\n",
                "instrument 1\n"+row+"#"+("x"*4096)+"\n",
                "instrument 1\n" + row + "zone 36 38 36 40 80 b.wav\n",
                "instrument 1\nzone 36 36 10 1 127 a.wav\n", "instrument 1\n"+row.replace("a.wav","../a.wav"),
                "instrument 1\n"+row.rstrip()+" choke=0\n", "instrument 1\n"+row.rstrip()+" gain=4001\n"):
        bank.write_text(bad)
        render(song, True)
        err = rpc("preflight", {"recipe": song}, True)
        assert err["line"] == 2 and err["field"] == "instrument", err
    bank.unlink()
    bank.symlink_to(linear)
    render(song, True)
    rpc("inspect", {"asset":"kit.nori"}, True)
    bank.unlink()
    os.mkfifo(bank)
    render(song, True)
    bank.unlink()
    (assets / "linked.wav").symlink_to(assets / "a.wav")
    bank.write_text("instrument 1\n"+row.replace("a.wav", "linked.wav"))
    render(song, True)
    render(header + "layer linked.wav 0 1000 0 0\nnote d 500 36 127\n", True)
print("Instruments passed: CLI/MCP parity, velocity, pitch, release, hats, discovery, sweeps, budgets and unsafe inputs.")
