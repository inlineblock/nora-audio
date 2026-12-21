#!/usr/bin/env python3
"""Defensive source-admission checks on generated, disposable regular files.

The binary under test must have the scoped input hardening. Do not run
negative cases on other builds. No external files or real audio are used.
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

CAP = 16 * 1024 * 1024


def generate_pcm(path, height):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 48000, 0, "NONE", ""))
        output.writeframes(struct.pack("<64h", *([height, -height] * 32)))


def cli(binary, cwd, src, dest, expected_error=None):
    result = subprocess.run(
        [str(binary), "eval", str(src), "--out", str(dest), "--channels", "1"],
        cwd=cwd, capture_output=True, text=True, timeout=10,
    )
    if expected_error is not None:
        assert result.returncode != 0 and expected_error in result.stderr, result
        assert not dest.exists()
        assert not list(dest.parent.glob(".nora-cli-*.tmp"))
        return None
    assert result.returncode == 0, result
    return json.loads(result.stdout)


def scoped(binary, assets, outputs, tool, arguments):
    rows = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": tool, "arguments": arguments}}]
    result = subprocess.run(
        [str(binary), "mcp", "--assets", str(assets), "--outputs", str(outputs)],
        input="".join(json.dumps(row) + "\n" for row in rows),
        capture_output=True, text=True, timeout=16, check=True,
    )
    reply = next(row for row in map(json.loads, result.stdout.splitlines()) if row["id"] == 2)
    return reply["result"]


def body_limit_case(assets):
    # A valid multi-zone map far beyond a text-only MCP request. The ordinary
    # declarations still determine RR; generated documentation is inert.
    name = assets / "Recorded.nori"
    header = "instrument 1 dynamics=recorded\n"
    samples = ("Stage-A-Original-Generated-PCM.wav", "Stage-B-Original-Generated-PCM.wav")
    zones = "".join(
        f"zone {key} {key} {key} {lo} {min(lo+15,127)} {sample}\n"
        for key in range(48, 96) for lo in range(1, 128, 16) for sample in samples
    )
    assert len(zones.encode()) > 32768
    with name.open("wb") as asset:
        asset.write((header + zones).encode())
        row = b"#" + b" " * 1022 + b"\n"
        while asset.tell() < CAP // 2 + 1024:
            asset.write(row)
    assert CAP // 2 < name.stat().st_size < CAP
    for sample, height in zip(samples, (1200, 2400)):
        generate_pcm(assets / sample, height)
    # The positive path spends a large map once, preserving successive takes.
    score = "mix 48000 480\ninstrument One Recorded.nori\n"
    return score + "note One 40 72 100 duration=64\nnote One 240 72 100 duration=64\n"


def main():
    binary = Path(os.environ["NORA"]).resolve()
    with tempfile.TemporaryDirectory(prefix="nora-generated-source-admission-") as tmp:
        root = Path(tmp)
        assets = root / "assets"
        outputs = root / "outputs"
        separate = root / "separate-authored-input"
        for item in (assets, outputs, separate):
            item.mkdir()
        primary = separate / "Small.nora"
        primary.write_text("mix 48000 48\n", encoding="utf-8")
        expected = outputs / "Small.wav"
        assert cli(binary, assets, primary, expected)["frames"] == 48
        large = separate / "LargerLocal.nora"
        large.write_text(primary.read_text(encoding="utf-8") + "# note to author\n" * 4200, encoding="utf-8")
        assert large.stat().st_size > 65536
        chosen = separate / "ExplicitLocalAlias.nora"
        chosen.symlink_to(large)
        replay = outputs / "Replayed.wav"
        assert cli(binary, assets, chosen, replay)["frames"] == 48
        assert expected.read_bytes() == replay.read_bytes()

        # Regular generated file whose metadata demonstrates admission; sparse
        # tail avoids materializing megabytes of irrelevant data on the host.
        excessive = separate / "OutsideBudget.nora"
        with excessive.open("wb") as item:
            item.write(primary.read_bytes())
            item.truncate(CAP + 1)
        cli(binary, assets, excessive, outputs / "NoLarge.wav",
            "local recipe exceeds planning metadata byte limit")
        cli(binary, assets, separate, outputs / "NoDirectory.wav", "recipe must be a regular file")
        try:
            excessive.unlink()
        except FileNotFoundError:
            pass

        score = body_limit_case(assets)
        e = scoped(binary, assets, outputs, "nora_eval",
                   {"recipe": score, "channels": 1, "output": "Recorded.wav"})
        assert not e.get("isError"), e
        with wave.open(str(outputs / "Recorded.wav"), "rb") as rendered:
            frames = struct.unpack("<480h", rendered.readframes(480))
        assert max(abs(x) for x in frames[40:104]) == 1200
        assert max(abs(x) for x in frames[240:304]) == 2400

        # Independently declaring a second alias should still use separate
        # RR state for a normal-size shared map.
        normal = assets / "SmallMap.nori"
        with (assets / "Recorded.nori").open(encoding="utf-8") as large_map:
            part = next(large_map)
        normal.write_text(part +
                          "zone 72 72 72 1 127 Stage-A-Original-Generated-PCM.wav\n"
                          "zone 72 72 72 1 127 Stage-B-Original-Generated-PCM.wav\n", encoding="utf-8")
        pair = ("mix 48000 480\ninstrument One SmallMap.nori\ninstrument Two SmallMap.nori\n"
                "note One 40 72 100 duration=64\nnote Two 140 72 100 duration=64\n"
                "note One 240 72 100 duration=64\n")
        e = scoped(binary, assets, outputs, "nora_eval",
                   {"recipe": pair, "channels": 1, "output": "Separate.wav"})
        assert not e.get("isError"), e
        with wave.open(str(outputs / "Separate.wav"), "rb") as rendered:
            frames = struct.unpack("<480h", rendered.readframes(480))
        assert [max(abs(x) for x in frames[i:i+64]) for i in (40, 140, 240)] == [1200, 1200, 2400]

        double = score.replace("note One 40", "instrument Two Recorded.nori\nnote One 40")
        before = sorted(outputs.iterdir())
        failed = scoped(binary, assets, outputs, "nora_eval", {"recipe": double, "output": "NoPartial.wav"})
        assert failed.get("isError") and "instrument declarations exceed cumulative source byte limit" in str(failed), failed
        assert sorted(outputs.iterdir()) == before
    print(json.dumps({"ok": True, "large_local_regular_recipe": True,
                      "large_map_and_independent_rr": True, "rejected_before_output": 3}))


if __name__ == "__main__":
    main()
