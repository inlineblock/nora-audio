#!/usr/bin/env python3
"""Paired Nora stdio benchmark: python3 tools/bench_render_rss.py BASELINE CANDIDATE"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import struct
import sys
import tempfile
import time
import wave


def recorded_asset(path, rate, period, repeats):
    pattern = b"".join(struct.pack("<2h", i * 1229 % 14000 - 7000, i * 5251 % 13000 - 6500)
                       for i in range(period))
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        file.writeframes(pattern * repeats)


def requests(assets):
    recorded_asset(assets / "field.wav", 48000, 4800, 600)
    recorded_asset(assets / "contact.wav", 44100, 441, 180)
    # Unaffected control: long flat render, source snapshot dominates.
    flat = "mix 48000 2880000\nlayer field.wav 0 1000 0 0"
    # Eight simultaneously full-length buffers before liveness scheduling.
    # Seven populated branches, processed child buses, a shared post-effect key,
    # two key readers, direct master input, and nested output routing.
    graph = """mix 48000 960000
bus Crowd Group
bus FX Group
bus Officials Group
bus Booth Group
bus Field Group
bus Key Group
bus Group master
effect Crowd compressor -24 3 100 1000 0 key=Key
effect FX compressor -24 2 30 1000 0 key=Key
effect Booth lowpass 9000 0.707
effect Group gain 0:900 480000:1000
"""
    for index, bus in enumerate(("Crowd", "FX", "Officials", "Booth", "Field", "Key", "Group", "master")):
        graph += f"layer field.wav {index * 211} {630-index*41} {index*103-400} 50:90 in={index*9000} out={index*9000+921600} bus={bus}\n"

    # Exactly one minute of output across 32 takes; each keeps the source's
    # 60-second bed and reuses the Q20 window for the same impact.
    batch = [
        f"mix 48000 90000\nlayer field.wav 0 550 0 0 in={i*301} out={i*301+90000}\n"
        f"layer contact.wav {i*401} {330+i*13} {i*8} 64:64 out=44100 resample\n"
        for i in range(32)
    ]
    # Editing workflow: one small graph varies many cut points in one session.
    edits = [
        f"mix 48000 4800\nbus Crowd master\nbus FX master\neffect Crowd lowpass 2000 0.707\n"
        f"layer field.wav 0 450 0 40 in={i*4} out={i*4+4600} bus=Crowd\n"
        f"layer contact.wav {i*17} {500+i*11} 0 12 in={i*7} out={i*7+441} resample bus=FX\n"
        for i in range(32)
    ]
    return {
        "60-second single render": ("nora_eval", {"recipe": flat}),
        "20-second 8-bus graph": ("nora_eval", {"recipe": graph}),
        "32 takes / 60 seconds, cache reuse": ("nora_batch", {"recipes": batch}),
        "32 short edits / 3 buses each": ("nora_batch", {"recipes": edits}),
    }


def execute(binary, assets, outputs, request, wire_in, wire_out, wire_error):
    tool, args = request
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "nora-rss", "version": "1"}}}
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    wire_in.write_text("\n".join(map(json.dumps, (init, call))) + "\n")
    # wait4 returns the child's peak RSS directly, not Python's sampled view.
    # No Python process creation between spawn and wait is counted.
    with wire_in.open("rb") as inf, wire_out.open("wb") as outf, wire_error.open("wb") as err:
        argv = [str(binary), "mcp", "--assets", str(assets), "--outputs", str(outputs)]
        actions = [(os.POSIX_SPAWN_DUP2, file.fileno(), stream)
                   for stream, file in enumerate((inf, outf, err))]
        start = time.perf_counter_ns()
        pid = os.posix_spawn(str(binary), argv, os.environ, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        elapsed = (time.perf_counter_ns() - start) / 1e6
    assert status == 0, wire_error.read_text()
    replies = [json.loads(line) for line in wire_out.read_text().splitlines()]
    reply = replies[-1]["result"]
    assert not reply["isError"], reply
    data = reply["structuredContent"]
    takes = data.get("takes")
    if takes is None:
        takes = [{"artifact": data["artifact"], "statistics": data["statistics"]}]
    result = []
    for take in takes:
        assert "error" not in take, take
        output = outputs / take.pop("artifact")
        take.pop("handle", None)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        result.append((digest, take))
        output.unlink()
    assert not list(outputs.iterdir())
    rss_mib = usage.ru_maxrss / (1024 ** (2 if sys.platform == "darwin" else 1))
    return result, elapsed, rss_mib


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=lambda path: Path(path).resolve())
    parser.add_argument("candidate", type=lambda path: Path(path).resolve())
    parser.add_argument("--pairs", type=int, default=9)
    args = parser.parse_args()
    assert args.pairs > 0
    with tempfile.TemporaryDirectory(prefix="nora-rss-") as temp:
        root = Path(temp)
        assets, outputs = root / "assets", root / "outputs"
        assets.mkdir()
        outputs.mkdir()
        scratch = [root / name for name in ("in", "out", "err")]

        binaries = [args.baseline, args.candidate]
        for label, request in requests(assets).items():
            baseline = None
            measured = [[], []]
            for trial in range(args.pairs + 1):
                for index in (range(2) if trial % 2 == 0 else range(1, -1, -1)):
                    output, ms, rss = execute(binaries[index], assets, outputs, request, *scratch)
                    if baseline is None:
                        baseline = output
                    assert output == baseline, label
                    if trial:
                        measured[index].append((ms, rss))
            before, after = (statistics.median(ms for ms, _ in result) for result in measured)
            peak_before, peak_after = (max(rss for _, rss in result) for result in measured)
            print(f"{label}: {before:.2f} → {after:.2f} ms median; "
                  f"{peak_before:.2f} → {peak_after:.2f} MiB peak RSS; exact WAV and receipts.",
                  flush=True)


if __name__ == "__main__":
    main()
