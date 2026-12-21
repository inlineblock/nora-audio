#!/usr/bin/env python3
"""Generated, licensed-media-free full-graph bus export regression via stdio MCP."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import wave

INIT = {"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
    "capabilities": {}, "clientInfo": {"name": "nora-stem-fixture", "version": "1"}}}
READY = {"method": "notifications/initialized"}
FRAMES = 36_001

RECIPE = f"""mix 48000 {FRAMES}
bus Key master
bus Print master
bus Piano Print
bus Return Print
effect Piano compressor -38 6 0 900 0 key=Key
effect Return reverb impulse.wav 0 1
layer kick.wav 1100 850 0 0 bus=Key
layer dry.wav 2300 620 0 13:28 out=22000 bus=Piano
layer dry.wav 2300 260 0 13:28 out=22000 bus=Return
layer dry.wav 35000 180 0 3:0 out=21 bus=Return
"""
STEMS = ["Piano", "Key", "Return", "master", "Print"]

def encode(request):
    return (json.dumps(dict(request, jsonrpc="2.0"), separators=(",", ":")) + "\n").encode()

def call(i, tool, **arguments):
    return {"id": i, "method": "tools/call", "params": {"name": "nora_" + tool, "arguments": arguments}}

def wav16(path, values):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 48000, len(values), "NONE", "not compressed"))
        out.writeframes(struct.pack("<" + "h" * len(values), *values))

def wav24(raw, channels, frames):
    assert raw[:4] == b"RIFF" and raw[36:40] == b"data"
    assert struct.unpack_from("<HHIIHH", raw, 20) == (1, channels, 48000, 48000 * 3 * channels, 3 * channels, 24)
    assert struct.unpack_from("<I", raw, 40)[0] == frames * channels * 3
    assert len(raw) == 44 + frames * channels * 3 + (frames * channels * 3) % 2
    return [int.from_bytes(raw[i:i+3], "little", signed=True)
            for i in range(44, 44 + frames * channels * 3, 3)]

def rpc(command, *requests):
    raw = subprocess.run(command, input=b"".join(map(encode, (INIT, READY, *requests))),
                         capture_output=True, timeout=30, check=True)
    rows = {row["id"]: row for row in map(json.loads, raw.stdout.splitlines())}
    size = {row["id"]: len(line) + 1 for line in raw.stdout.splitlines() for row in [json.loads(line)]}
    assert rows[0]["result"]["protocolVersion"] == "2025-11-25"
    return rows, size

def result(row):
    assert not row["result"]["isError"], row
    return row["result"]["structuredContent"]

def sample_mix_error(a, b, target):
    return max(abs(a0+b0-y) for a0,b0,y in zip(a,b,target))

def db_difference(a, b):
    return 10.0 * math.log10(sum(x*x for x in a) / sum(x*x for x in b))

def publish_failure_fixture(assets):
    # A float WAV with legitimately discoverable layout and invalid PCM, not
    # an exploit. The first invalid sample is in the third streaming window.
    n = 30_000
    raw = bytearray(n * 4)
    struct.pack_into("<f", raw, 18_000 * 4, math.nan)
    header = struct.pack("<4sI4s4sIHHIIHH4sI",
        b"RIFF", len(raw) + 36, b"WAVE", b"fmt ", 16, 3, 1, 48000, 192000, 4, 32, b"data", len(raw))
    (assets / "invalid-pcm.wav").write_bytes(header + raw)
    return "mix 48000 30000\nbus Track master\nlayer invalid-pcm.wav 0 500 0 0 bus=Track\n"

def cancellation(command, assets, outputs):
    # Keep the job running well past stage creation; do not guess a sleep to
    # fake cancellation or race short renders on a fast machine.
    long_source = ("mix 48000 2880000\nbus Key master\nbus Music master\n"
        "effect Music compressor -28 6 0 300 0 key=Key\n"
        "layer dry.wav 0 700 0 0 plays=120 bus=Key\n"
        + "layer dry.wav 0 20 0 0 plays=120 bus=Music\n" * 12)
    protected = outputs / ".nora-00000000000000000000000000000000.tmp"
    protected.write_bytes(b"not this request")
    baseline = set(outputs.iterdir())
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0) as proc:
        try:
            proc.stdin.write(encode(INIT) + encode(READY) +
                encode(call(20, "eval", recipe=long_source, stems=["Music", "master"])))
            deadline = time.monotonic() + 8
            while True:
                ours = set(outputs.glob(".nora-*.tmp")) - baseline
                assert set(outputs.glob("nora-render-*.wav")) <= baseline, "file leaked before commit"
                if ours:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError("could not observe genuine private staging")
                time.sleep(0.001)
            cancel = {"method": "notifications/cancelled", "params": {"requestId": 20, "reason": "fixture"}}
            raw, err = proc.communicate(encode(cancel), timeout=20)
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
    rows = {row["id"]: row for row in map(json.loads, raw.splitlines())}
    assert proc.returncode == 0 and 0 in rows and 20 not in rows, (rows, err)
    assert set(outputs.iterdir()) == baseline and protected.read_bytes() == b"not this request"

def run(binary):
    with tempfile.TemporaryDirectory(prefix="nora-stems-") as td:
        assets, outputs = (Path(td) / name for name in ("assets", "output"))
        assets.mkdir()
        outputs.mkdir()
        wav16(assets / "kick.wav", [(-1 if i % 8 >= 4 else 1) * 14500 for i in range(18600)])
        wav16(assets / "dry.wav", [((i * 731) % 10001) - 5000 for i in range(24000)])
        wav16(assets / "impulse.wav", [16000 if i == 0 else 9000 if i == 273 else
                                     -3700 if i == 541 else 0 for i in range(545)])
        original_assets = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in assets.iterdir()}
        command = [binary, "mcp", "--assets", str(assets), "--outputs", str(outputs)]
        named_reference = call(3, "eval", recipe=RECIPE, format="pcm24")
        selection = call(2, "eval", recipe=RECIPE, stems=STEMS, format="pcm24")
        # Reference isolation leaves the true key active yet routes audible key
        # and the printed return into a silent downstream parent. Independent
        # ordinary eval verifies exact sound, not merely that a file exists.
        silent_key_route = RECIPE.replace("bus Key master", "bus Key Silent\nbus Silent master")
        silent_key_route = silent_key_route.replace("bus Return Print", "bus Return Silent")
        silent_key_route += "effect Silent gain 0:0\n"
        no_key = "\n".join(line for line in silent_key_route.splitlines() if "layer kick.wav" not in line) + "\n"
        requests = (
            call(1, "preflight", recipe=RECIPE, stems=STEMS, format="pcm24"),
            selection, named_reference, call(4, "eval", recipe=silent_key_route, format="pcm24"),
            call(5, "eval", recipe=no_key, format="pcm24"),
            call(6, "eval", recipe=RECIPE, stems=["master"], format="pcm24", channels=1),
            call(7, "eval", recipe=RECIPE, format="pcm24", channels=1),
            call(8, "eval", recipe=RECIPE, format="float32", stems=["master"]),
            call(9, "eval", recipe=RECIPE, format="float32"),
        )
        rows, sizes = rpc(command, *requests)
        before, receipt = result(rows[1]), result(rows[2])
        assert [v["bus"] for v in receipt["stems"]] == STEMS
        assert len(set(v["handle"] for v in receipt["stems"])) == len(STEMS)
        assert (receipt["rate"], receipt["frames"], receipt["channels"], receipt["sample_format"]) == (48000, FRAMES, 2, "pcm24")
        assert before["stem_count"] == len(STEMS) and before["output_wav_bytes"] == receipt["output_wav_bytes"]
        assert before["stem_encoder_bytes_upper"] == 8192 * 6 * len(STEMS)
        stems = {v["bus"]: (outputs / v["artifact"]).read_bytes() for v in receipt["stems"]}
        assert sum(map(len, stems.values())) == receipt["output_wav_bytes"]
        get = lambda req: (outputs / result(rows[req])["artifact"]).read_bytes()
        assert stems["master"] == get(3)
        assert stems["Piano"] == get(4)
        raw_mono = (outputs / result(rows[6])["stems"][0]["artifact"]).read_bytes()
        assert raw_mono == get(7) and raw_mono[-1] == 0
        wav24(raw_mono, 1, FRAMES)  # odd PCM24 mono data, one RIFF padding byte
        assert (outputs / result(rows[8])["stems"][0]["artifact"]).read_bytes() == get(9)
        pcm = {key: wav24(value, 2, FRAMES) for key, value in stems.items()}
        root_reassembly = sample_mix_error(pcm["Key"], pcm["Print"], pcm["master"])
        group_reassembly = sample_mix_error(pcm["Piano"], pcm["Return"], pcm["Print"])
        assert root_reassembly <= 1 and group_reassembly <= 1
        without_detector_db = db_difference(wav24(get(5), 2, FRAMES), pcm["Piano"])
        assert without_detector_db >= 10.0
        assert not any(pcm["Piano"][2*22000+2*2300:])
        assert any(pcm["Return"][2*35021:]), "tail must survive past the final short dry event"
        assert not any(pcm["Print"][:2*2300]), "full premix alignment, no trimming between assets"
        assert all(len(s) > 0 for s in stems.values())
        activated_handle = receipt["stems"][0]["handle"]
        readers, _ = rpc(command, call(10, "inspect", artifact=activated_handle))
        assert result(readers[10])["frames"] == FRAMES

        invalid_pcm = publish_failure_fixture(assets)
        baseline = set(outputs.iterdir())
        over = [f"B{i}" for i in range(10)]
        over_budget = "mix 48000 28800000\n" + "".join(f"bus {name} master\n" for name in over) + \
            "layer dry.wav 0 1 0 0 bus=B0\n"
        rejected = (dict(recipe=RECIPE, stems=[]), dict(recipe=RECIPE, stems=["Piano", "Piano"]),
            dict(recipe=RECIPE, stems=["../outside"]), dict(recipe=RECIPE, stems=["Master"]),
            dict(recipe=RECIPE, stems=["master"], reel={}), dict(recipe=RECIPE, stems=["master"], output="same.wav"),
            dict(recipe=invalid_pcm, stems=["Track", "master"]), dict(recipe=over_budget, stems=over, format="float32"))
        replies, _ = rpc(command, *(call(i, "eval", **r) for i,r in enumerate(rejected, 11)))
        assert all(v["result"]["isError"] for k,v in replies.items() if k != 0), replies
        assert "aggregate WAV output budget" in str(replies[18]), replies[18]
        assert set(outputs.iterdir()) == baseline, "invalid or partial render leaked outputs"
        cancellation(command, assets, outputs)
        assert original_assets == {name: hashlib.sha256((assets / name).read_bytes()).hexdigest() for name in original_assets}
        return dict(frames=FRAMES, channels=2, stems=len(STEMS), selected_request_bytes=len(encode(selection)),
            selected_response_bytes=sizes[2], output_wav_bytes=receipt["output_wav_bytes"],
            max_master_reassembly_pcm24_counts=root_reassembly, max_group_reassembly_pcm24_counts=group_reassembly,
            disabled_detector_rms_difference_db=round(without_detector_db, 3),
            wave_sha256={key:hashlib.sha256(value).hexdigest() for key,value in stems.items()})

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nora", default=os.environ.get("NORA"), required=not os.environ.get("NORA"))
    args = parser.parse_args()
    print(json.dumps(run(str(Path(args.nora).resolve())), sort_keys=True))
