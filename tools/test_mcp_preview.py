#!/usr/bin/env python3
"""Black-box preview and concurrent publisher tests for the compiled Nora binary."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import wave


NORA = str(Path(os.environ["NORA"]).resolve())
INITIALIZE = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "preview-check", "version": "1"},
}


def request(request_id, method, params):
    return json.dumps({
        "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
    }) + "\n"


def tool_call(request_id, name, arguments):
    return request(request_id, "tools/call", {"name": name, "arguments": arguments})


def run_tools(assets, outputs, *calls):
    commands = request("boot", "initialize", INITIALIZE) + "".join(
        tool_call(i, name, arguments) for i, (name, arguments) in enumerate(calls)
    )
    completed = subprocess.run(
        [NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
        input=commands, capture_output=True, text=True, check=True, timeout=10,
    )
    boot, *replies = [json.loads(line) for line in completed.stdout.splitlines()]
    assert boot["result"]["protocolVersion"] == "2025-11-25"
    indexed = {reply["id"]: reply for reply in replies}
    assert len(replies) == len(indexed) == len(calls) and set(indexed) == set(range(len(calls)))
    return [indexed[i]["result"] for i in range(len(calls))]


def read_preview(reply):
    assert not reply["isError"], reply
    content = next(block for block in reply["content"] if block["type"] == "audio")
    return decode_audio(content, reply["structuredContent"])


def decode_audio(content, info):
    assert content["mimeType"] == "audio/wav"
    wav = base64.b64decode(content["data"], validate=True)
    with wave.open(io.BytesIO(wav), "rb") as clip:
        assert clip.getsampwidth() == 2
        assert (clip.getframerate(), clip.getnchannels(), clip.getnframes()) == (
            info["rate"], info["channels"], info["frame_count"],
        )
        return clip.readframes(clip.getnframes())


with tempfile.TemporaryDirectory(prefix="nora-preview-") as work:
    root = Path(work)
    assets, outputs, other_outputs = (root / name for name in ("input", "output", "other"))
    for directory in (assets, outputs, other_outputs):
        directory.mkdir()

    # RIFF fixture has odd-sized padding and fmt after data. It is still PCM16.
    pcm = struct.pack("<5h", 1000, 2000, -1000, 32767, -32768)
    chunks = (
        b"JUNK" + struct.pack("<I", 3) + b"foo\x00"
        + b"data" + struct.pack("<I", len(pcm)) + pcm
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 96000, 2, 16)
    )
    (assets / "source.wav").write_bytes(b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks)
    source = {"asset": "source.wav", "start_frame": 1, "frame_count": 3}
    ok, bad_end, bad_num, both, bad_start, bad_count = run_tools(
        assets, outputs,
        ("nora_preview", source),
        ("nora_preview", dict(source, start_frame=4)),
        ("nora_preview", dict(source, frame_count=1.5)),
        ("nora_preview", dict(source, artifact="invalid")),
        ("nora_preview", dict(source, start_frame=-1)),
        ("nora_preview", dict(source, frame_count=0)),
    )
    assert read_preview(ok) == pcm[2:8]
    assert ok["structuredContent"]["source_frames"] == 5
    assert all(reply["isError"] for reply in (bad_end, bad_num, both, bad_start, bad_count))

    # The malformed chunk occurs *after* the audio: don't silently accept it.
    malformed = chunks + b"JUNK" + struct.pack("<I", 3) + b"odd"
    (assets / "bad.wav").write_bytes(b"RIFF" + struct.pack("<I", len(malformed) + 4) + b"WAVE" + malformed)
    (assets / "link.wav").symlink_to(assets / "source.wav")
    for name in ("bad.wav", "link.wav", "../input/source.wav"):
        [reply] = run_tools(assets, outputs, ("nora_preview", dict(source, asset=name)))
        assert reply["isError"]

    recipe = "mix 48000 48001\nlayer source.wav 1 1000 0 0\n"
    workers = 6
    barrier = threading.Barrier(workers, timeout=10)
    def render(alias=None):
        arguments = {"recipe": recipe}
        if alias is not None:
            arguments["output"] = alias
        barrier.wait()
        return run_tools(assets, outputs, ("nora_eval", arguments))[0]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        unique = list(pool.map(lambda _: render(), range(workers)))
        competing = list(pool.map(lambda _: render("take.wav"), range(workers)))
    assert all(not reply["isError"] for reply in unique)
    winners = [reply for reply in competing if not reply["isError"]]
    assert len(winners) == 1
    receipts = [reply["structuredContent"] for reply in unique + winners]
    assert len({receipt["job_id"] for receipt in receipts}) == workers + 1
    assert len(list(outputs.glob("nora-render-*.wav"))) == workers + 1
    assert not list(outputs.glob(".nora-*.tmp"))

    chosen = receipts[-1]
    assert chosen["artifact"] == "take.wav"
    handle = chosen["handle"]
    assert re.fullmatch(r"nora-output:[a-f0-9]{32}", handle)
    assert (outputs / "take.wav").samefile(outputs / f"nora-render-{chosen['job_id']}.wav")
    saved = (outputs / "take.wav").read_bytes()
    inspect, exact, largest, above_limit, reserved, unscoped = run_tools(
        assets, outputs,
        ("nora_inspect", {"artifact": handle}),
        ("nora_preview", {"artifact": handle, "start_frame": 2, "frame_count": 4}),
        ("nora_preview", {"artifact": handle, "start_frame": 1, "frame_count": 48000}),
        ("nora_preview", {"artifact": handle, "start_frame": 0, "frame_count": 48001}),
        ("nora_eval", {"recipe": recipe, "output": f"NORA-RENDER-{chosen['job_id']}.wav"}),
        ("nora_inspect", {"artifact": "take.wav"}),
    )
    assert inspect["structuredContent"]["frames"] == 48001
    with wave.open(io.BytesIO(saved), "rb") as clip:
        clip.setpos(2)
        assert read_preview(exact) == clip.readframes(4)
        clip.setpos(1)
        assert read_preview(largest) == clip.readframes(48000)
    assert above_limit["isError"] and reserved["isError"] and unscoped["isError"]
    assert (outputs / "take.wav").read_bytes() == saved

    # Handles cannot resolve outside the configured output root or through links.
    [missing] = run_tools(assets, other_outputs, ("nora_inspect", {"artifact": handle}))
    (other_outputs / f"nora-render-{chosen['job_id']}.wav").symlink_to(outputs / "take.wav")
    [linked] = run_tools(
        assets, other_outputs,
        ("nora_preview", {"artifact": handle, "start_frame": 1, "frame_count": 4}),
    )
    assert missing["isError"] and linked["isError"]

print("Nora: sample-exact bounded MCP audio, scoped handles and 12 concurrent render jobs passed")

with tempfile.TemporaryDirectory(prefix="nora-compare-") as work:
    root = Path(work)
    assets, outputs = (root / name for name in ("input", "output"))
    assets.mkdir()
    outputs.mkdir()
    # Deterministic test signal, not a claim of realistic Foley. A delayed
    # 440 Hz burst should be audibly different but bit-identical after alignment.
    samples = [2 * round(9000 * math.cos(2 * math.pi * 440 * i / 48000)) for i in range(4800)]
    with wave.open(str(assets / "tone.wav"), "wb") as clip:
        clip.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        clip.writeframes(struct.pack("<4800h", *samples))
    barrier = threading.Barrier(2, timeout=10)

    def worker(start_and_gain):
        start, gain = start_and_gain
        recipe = f"mix 48000 24000\nlayer tone.wav {start} {gain} 0 0\n"
        barrier.wait()
        [reply] = run_tools(assets, outputs, ("nora_eval", {"recipe": recipe}))
        assert not reply["isError"]
        return reply["structuredContent"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, delayed = list(pool.map(worker, [(2400, 500), (8400, 1000)]))
    assert first["job_id"] != delayed["job_id"]
    order = [delayed["handle"], first["handle"]]
    arguments = {"a": order[0], "b": order[1], "start_frame": 0, "frame_count": 24000}
    # Independent third process reads PCM from output handles, not recipe details.
    [blind, matched, silent, invalid_bool] = run_tools(
        assets, outputs,
        ("nora_compare", arguments),
        ("nora_compare", dict(arguments, match_rms=True)),
        ("nora_compare", dict(arguments, start_frame=0, frame_count=2400, match_rms=True)),
        ("nora_compare", dict(arguments, match_rms="true")),
    )
    assert not blind["isError"] and not matched["isError"] and not silent["isError"]
    assert invalid_bool["isError"]
    plain_info, matched_info = blind["structuredContent"], matched["structuredContent"]
    assert plain_info["matching"] == "off"
    assert matched_info["matching"] == "rms" and matched_info["gain_q15"] == [16384, 32768]
    assert silent["structuredContent"]["matching"] == "silent_input"
    assert all(handle not in json.dumps(matched_info) for handle in order)

    plain_audio = [decode_audio(block, plain_info) for block in blind["content"] if block["type"] == "audio"]
    matched_audio = [decode_audio(block, matched_info) for block in matched["content"] if block["type"] == "audio"]
    assert len(plain_audio) == len(matched_audio) == 2

    def onset(clip):
        return next(i for i in range(0, len(clip), 4) if clip[i:i + 4] != b"\0" * 4) // 4

    onsets = [onset(clip) for clip in matched_audio]
    assert onsets == [8400, 2400] and (onsets[0] - onsets[1]) / 48000 == 0.125
    assert matched_audio[1] == plain_audio[1]  # quieter clip is untouched
    assert matched_audio[0] != plain_audio[0]  # louder clip is attenuated only for preview
    difference = [
        abs(a - b)
        for (a,), (b,) in zip(
            struct.iter_unpack("<h", matched_audio[0][8400 * 4:13200 * 4]),
            struct.iter_unpack("<h", matched_audio[1][2400 * 4:7200 * 4]),
        )
    ]
    assert max(difference) <= 1  # only final PCM rounding differs
    for receipt, expected in zip([delayed, first], plain_audio):
        with wave.open(str(outputs / receipt["artifact"]), "rb") as master:
            assert master.readframes(master.getnframes()) == expected
    pcm_bytes = sum(len(clip) for clip in matched_audio)
    wire_audio_chars = sum(len(block["data"]) for block in matched["content"] if block["type"] == "audio")
    text_content_bytes = len(matched["content"][0]["text"].encode("utf-8"))
    assert "data" not in matched_info and text_content_bytes < 256
    print(f"Nora: blinded two-process A/B; onset differs 125 ms; {text_content_bytes} text bytes, "
          f"{pcm_bytes} PCM bytes, {wire_audio_chars} base64 audio characters in audio blocks")

with tempfile.TemporaryDirectory(prefix="nora-batch-") as work:
    root = Path(work)
    assets, outputs = (root / name for name in ("input", "output"))
    assets.mkdir()
    outputs.mkdir()
    # One 60s source is ~11 MiB. The old per-layer reader would exceed its 48
    # MiB budget when asked to reuse it five times; a batch reuses one snapshot.
    with wave.open(str(assets / "field.wav"), "wb") as clip:
        clip.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        impulse = struct.pack("<8h", 1000, 1000, -2000, -2000, 3000, 3000, 0, 0)
        clip.writeframes(impulse + b"\x00" * (48000 * 60 * 4 - len(impulse)))
    variants = [
        f"mix 48000 7200\nlayer field.wav {i} 1000 0 0 in=0 out=4\n"
        for i in range(32)
    ]
    [all_takes] = run_tools(assets, outputs, ("nora_batch", {"recipes": variants}))
    assert not all_takes["isError"]
    manifest = all_takes["structuredContent"]
    assert (manifest["decoded_assets"], manifest["decoded_bytes"], manifest["cache_hits"]) == (1, 11520000, 31)
    assert [take["index"] for take in manifest["takes"]] == list(range(32))
    handles = {take["handle"] for take in manifest["takes"]}
    assert len(handles) == len(list(outputs.glob("*.wav"))) == 32
    for take in (manifest["takes"][0], manifest["takes"][-1]):
        [preview] = run_tools(
            assets, outputs, ("nora_preview", {
                "artifact": take["handle"], "start_frame": take["index"], "frame_count": 4,
            }),
        )
        assert read_preview(preview) == impulse
    assert all(block["type"] == "text" for block in all_takes["content"])

    # Parsing/aggregate size failures publish nothing, rather than completing
    # a prefix of a malformed macro job. Independent operational errors instead
    # have a per-take receipt and do not discard earlier successful outputs.
    too_many, too_long, malformed = run_tools(
        assets, outputs,
        ("nora_batch", {"recipes": variants + variants[:1]}),
        ("nora_batch", {"recipes": ["mix 48000 1440001\n"] * 2}),
        ("nora_batch", {"recipes": [variants[0], "not a recipe"]}),
    )
    assert all(reply["isError"] for reply in (too_many, too_long, malformed))
    assert len(list(outputs.glob("*.wav"))) == 32
    [partial] = run_tools(assets, outputs, ("nora_batch", {"recipes": [
        variants[0], variants[1].replace("field.wav", "missing.wav"), variants[2],
    ]}))
    assert [("handle" in take) for take in partial["structuredContent"]["takes"]] == [True, False, True]
    assert partial["structuredContent"]["decoded_assets"] == 1
    assert partial["structuredContent"]["cache_hits"] == 1
    assert not list(outputs.glob(".nora-*.tmp"))

    # Reuse is only by validated basename inside the session. Five independent
    # private files conservatively charge five inputs, even with identical bytes.
    for i in range(5):
        shutil.copyfile(assets / "field.wav", assets / f"field-{i}.wav")
    [budgeted] = run_tools(assets, outputs, ("nora_batch", {"recipes": [
        variants[0].replace("field.wav", f"field-{i}.wav") for i in range(5)
    ]}))
    assert [("handle" in take) for take in budgeted["structuredContent"]["takes"]] == [
        True, True, True, True, False,
    ]
    assert budgeted["structuredContent"]["decoded_assets"] == 4
    assert budgeted["structuredContent"]["decoded_bytes"] == 4 * 11520000
    print("Nora: 32 variants share one 11.52 MB decoded source; batch frame, input and partial-failure limits passed")
