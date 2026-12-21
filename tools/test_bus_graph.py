#!/usr/bin/env python3
"""Exercise rendered WAVs from the CLI and stdio MCP. NORA=/path/to/nora."""
import json
import math
import os
import shutil
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
RATE = 48000


def write_wav(path, mono):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes(struct.pack(f"<{len(mono)}h", *mono))


def read_wav(path, frames):
    with wave.open(str(path), "rb") as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getnframes()) == (RATE, 2, frames)
        pcm = struct.unpack(f"<{2 * frames}h", clip.readframes(frames))
    return pcm[::2], pcm[1::2]


def recipe(frames, body):
    return f"mix {RATE} {frames}\n{body}\n"


def evaluate(root, frames, body, error=None):
    score = root / "graph.nora"
    output = root / "render.wav"
    score.write_text(recipe(frames, body))
    result = subprocess.run([NORA, "eval", score.name, "--out", output.name], cwd=root,
                            capture_output=True, text=True, timeout=5)
    if error:
        assert result.returncode and error in result.stderr, (body, result)
        assert "panic" not in result.stderr.lower() and not output.exists()
        return
    assert result.returncode == 0, (body, result.stderr)
    assert json.loads(result.stdout)["frames"] == frames
    pcm = read_wav(output, frames)
    output.unlink()
    return pcm


def eq_inputs(root):
    frames = 24000
    bass = [round(8000 * math.sin(math.tau * 100 * i / RATE)) for i in range(frames)]
    treble = [round(8000 * math.sin(math.tau * 6000 * i / RATE)) for i in range(frames)]
    write_wav(root / "bass.wav", bass)
    write_wav(root / "treble.wav", treble)
    plain = """bus Bass Instruments
bus Treble Instruments
bus Instruments master
layer bass.wav 0 1000 -1000 0 bus=Bass
layer treble.wav 0 1000 1000 0 bus=Treble
"""
    left, right = evaluate(root, frames, plain)
    assert left == tuple(bass) and right == tuple(treble)
    left, right = evaluate(root, frames, plain + "effect Bass highpass 1000 0.70710678")
    bass_in = sum(sample ** 2 for sample in bass[12000:])
    bass_out = sum(sample ** 2 for sample in left[12000:])
    assert bass_out / bass_in < 0.00011  # near -40 dB at one decade below corner
    assert tuple(treble) == right

    write_wav(root / "full.wav", [30000] * 32)
    write_wav(root / "negative.wav", [-30000] * 32)
    # Each child surpasses PCM16, but they cancel in Q20 before export.
    nested = """bus A Group
bus B Group
bus Group master
effect A gain 0:4000
effect B gain 0:4000
effect Group gain 0:500
layer full.wav 0 1000 0 0 bus=A
layer negative.wav 0 1000 0 0 bus=B
"""
    assert evaluate(root, 32, nested) == ((0,) * 32,) * 2
    assert evaluate(root, 32, "effect master gain 0:500\nlayer full.wav 0 1000 0 0") == ((15000,) * 32,) * 2
    ramp = "effect master gain 0:0 4:1000\nlayer full.wav 0 1000 0 0 out=8"
    assert evaluate(root, 8, ramp) == ((0, 7500, 15000, 22500, 30000, 30000, 30000, 30000),) * 2


def check_sidechain(root):
    frames = 16385
    write_wav(root / "bed.wav", [8192] * frames)
    write_wav(root / "key.wav", [16384] * 6)
    keyed = """bus Bed master
bus Key Silent
bus Silent master
effect Silent gain 0:0
effect Bed compressor -12.041199826559248 4 0 0 0 key=Key
layer bed.wav 0 1000 0 0 bus=Bed
layer key.wav 8189 1000 0 0 bus=Key
"""
    dressed = evaluate(root, frames, keyed)
    target = round(8192 * 0.5 ** 0.75)
    expected = (8192,) * 8189 + (target,) * 6 + (8192,) * (frames - 8195)
    assert dressed == (expected,) * 2
    attenuated_key = keyed + "effect Key gain 0:500"
    assert evaluate(root, frames, attenuated_key) == ((8192,) * frames,) * 2
    return recipe(frames, keyed), dressed, frames


def rejection_cases(root):
    missing_audio = "\nlayer absent.wav 0 1000 0 0"
    for body, error in [
        ("bus A B\nbus B A" + missing_audio, "cycle"),
        ("bus A master\nbus B A\neffect B compressor -18 2 0 0 0 key=A" + missing_audio, "cycle"),
        ("bus A master\neffect A compressor -18 2 0 0 0 key=A", "cycle"),
        ("bus A missing", "unknown output bus"),
        ("bus A master\neffect master compressor -18 2 0 0 0 key=missing", "unknown key bus"),
        ("bus A master\nbus B master\neffect master compressor -18 2 0 0 0 key=A\n"
         "effect master compressor -18 2 0 0 0 key=B", "only one sidechain"),
        ("bus master A", "reserved bus"),
        ("bus A A", "route to itself"),
        ("layer nonexistent.wav 0 1000 0 0 bus=missing", "define a layer"),
        ("effect unnamed gain 0:1000", "define an effect"),
        ("effect master eq NaN 1 2", "finite"),
        ("effect master eq 24000 1 2", "Nyquist"),
        ("effect master gain 8:200", "outside mix"),
        ("effect master gain 2:500 2:300", "strictly increasing"),
        ("bus A master\nlayer bed.wav 0 1000 0 0\nlayer key.wav 0 1000 0 0 bus=A xfade=2", "same bus"),
    ]:
        evaluate(root, 8, body, error)
    # The streaming CLI no longer allocates one full-duration PCM buffer
    # per bus. Preserve the old 10M case as a positive native admission
    # test, checking actual complete silent output, not just the header.
    frames = 10_000_000
    score = root / "graph.nora"
    output = root / "render.wav"
    score.write_text(recipe(frames, "bus A master"))
    run = subprocess.run([NORA,"eval",score.name,"--out",output.name,"--channels","1"],
                         cwd=root,capture_output=True,text=True,timeout=15)
    assert run.returncode==0,run.stderr
    stats=json.loads(run.stdout)
    assert stats["frames"]==frames and stats["channels"]==1
    assert stats["peak_pcm"]==stats["sum_squares"]==stats["clipped_samples"]==0
    silence=bytes(65536)
    with wave.open(str(output),"rb") as rendered:
        assert (rendered.getframerate(),rendered.getnchannels(),rendered.getsampwidth(),rendered.getnframes())==(RATE,1,2,frames)
        left=frames
        while left:
            got=rendered.readframes(min(left,32768))
            assert len(got)==2*min(left,32768) and got==silence[:len(got)]
            left-=len(got)//2
        assert rendered.readframes(1)==b""
    assert output.stat().st_size==44+frames*2
    output.unlink()

    # Preserve a genuine early graph rejection with the production
    # proportional check: 18 routes and 288 ordered stages, >8B units.
    buses=[f"B{i:02d}" for i in range(18)]
    routes=[f"bus {bus} master" for bus in buses]
    dsp=[f"effect {bus} gain 0:500" for bus in buses for _ in range(16)]
    evaluate(root, 28_800_000, "\n".join(routes+dsp), "bus graph effect work exceeds budget")


def mcp_render(root, graph, expected, frames):
    assets = root / "mcp-assets"
    assets.mkdir()
    output = root / "mcp-outputs"
    output.mkdir()
    for name in ("bed.wav", "key.wav"):
        shutil.copyfile(root / name, assets / name)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "nora_eval", "arguments": {"recipe": graph, "output": "sidechain.wav"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "nora_eval", "arguments": {"recipe": recipe(128, "bus A B\nbus B A"), "output": "cycle.wav"}}},
    ]
    result = subprocess.run([NORA, "mcp", "--assets", str(assets), "--outputs", str(output)],
                            input="".join(json.dumps(request) + "\n" for request in requests),
                            capture_output=True, text=True, timeout=5, check=True)
    messages = {message["id"]: message for message in map(json.loads, result.stdout.splitlines())}
    assert messages[2]["result"]["structuredContent"]["artifact"] == "sidechain.wav"
    assert read_wav(output / "sidechain.wav", frames) == expected
    assert messages[3]["result"]["isError"] and not (output / "cycle.wav").exists()
    assert "cycle" in str(messages[3])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nora-bus-test-") as directory:
        root = Path(directory)
        eq_inputs(root)
        graph, expected, frames = check_sidechain(root)
        rejection_cases(root)
        mcp_render(root, graph, expected, frames)
    print("Nora: named buses, nested routing, filter isolation, post-effect keys, master automation and cycle rejection passed")
