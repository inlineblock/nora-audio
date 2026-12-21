"""Generated parity regression for local one-shot media and the native MCP tool surface."""
import argparse
import base64
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True)


def wave_file(path, rate, frames, channels, hz, amplitude):
    values = []
    for i in range(frames):
        s = int(amplitude * math.sin(2 * math.pi * hz * i / rate))
        values.extend((s,) if channels == 1 else (s, s // 2))
    with wave.open(str(path), "wb") as f:
        f.setnchannels(channels)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(struct.pack("<" + "h" * len(values), *values))


class Rig:
    def __init__(self, exe, root):
        self.exe = exe
        self.root = root
        self.assets, self.cli_out, self.mcp_out = (root / n for n in ("assets", "cli", "mcp"))
        for p in (self.assets, self.cli_out, self.mcp_out):
            p.mkdir()

    def cli(self, op, args, expected_error=None):
        r = subprocess.run(
            [str(self.exe), op, "--assets", str(self.assets), "--outputs", str(self.cli_out), compact(args)],
            cwd=self.root, capture_output=True, text=True, timeout=25,
        )
        if expected_error:
            assert r.returncode != 0 and not r.stdout and expected_error in r.stderr, (op, r.stdout, r.stderr)
            return r.stderr.strip()
        assert r.returncode == 0, (op, r.stdout, r.stderr)
        return json.loads(r.stdout)

    def tool(self, name, args, expected_error=None):
        request = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": name, "arguments": args}},
        ]
        r = subprocess.run(
            [str(self.exe), "mcp", "--assets", str(self.assets), "--outputs", str(self.mcp_out)],
            cwd=self.root, input="".join(compact(v) + "\n" for v in request),
            capture_output=True, text=True, timeout=25,
        )
        assert r.returncode == 0, (r.stdout, r.stderr)
        rows = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
        assert set(rows) == {1, 2} and rows[1]["result"]["serverInfo"]["name"] == "nora", rows
        frame = rows[2]
        if expected_error:
            if "error" in frame:
                return frame["error"]["message"]
            result = frame["result"]
            assert result["isError"] is True, result
            return result["content"][0]["text"]
        result = frame["result"]
        assert result["isError"] is False, result
        return result

    def names(self):
        return [{p.name for p in d.iterdir()} for d in (self.cli_out, self.mcp_out)]

    def deny(self, op, tool, args, reason):
        before = self.names()
        assert self.cli(op, args, reason) == self.tool(tool, args, reason)
        assert before == self.names()


def check(exe, root):
    r = Rig(exe, root)
    wave_file(r.assets / "Lead.wav", 48000, 51000, 2, 331.0, 11000)
    wave_file(r.assets / "Key.wav", 48000, 28800, 1, 58.0, 16500)
    wave_file(r.assets / "LowRate.wav", 44100, 27000, 1, 229.0, 10000)
    score = (
        "mix 48000 28800\nbus Lead master\nbus Key master\nbus Room master\n"
        "layer Lead.wav 0 1000 0 0 out=28800 bus=Lead\n"
        "layer Key.wav 0 1000 0 0 bus=Key\n"
        "effect Lead compressor -24 4 0 0 0 key=Key\nsend Lead Room 340\n"
    )
    score_path = r.assets / "Session.nora"
    score_path.write_text(score, encoding="utf-8")
    originals = {p.name: p.read_bytes() for p in r.assets.iterdir()}
    want = {"recipe_file": "Session.nora", "stems": ["Room", "Lead", "master"], "format": "pcm24"}
    one, many = r.cli("stems", want), r.tool("nora_eval", want)
    cli, mcp = one.pop("structuredContent"), many.pop("structuredContent")
    assert one == many, (one, many)
    cli_taps, mcp_taps = cli.pop("stems"), mcp.pop("stems")
    assert cli == mcp and (cli["frames"], cli["rate"], cli["sample_format"]) == (28800, 48000, "pcm24")
    assert [x["bus"] for x in cli_taps] == [x["bus"] for x in mcp_taps] == want["stems"]
    assert r.names() == [{x["artifact"] for x in taps} for taps in (cli_taps, mcp_taps)]
    hashes = {}
    for c, m in zip(cli_taps, mcp_taps):
        x, y = ((p / row["artifact"]).read_bytes() for p, row in ((r.cli_out, c), (r.mcp_out, m)))
        assert x == y and c["handle"].startswith("nora-output:") and m["handle"].startswith("nora-output:")
        hashes[c["bus"]] = hashlib.sha256(x).hexdigest()
    assert len(set(hashes.values())) == 3
    dry = score.replace("effect Lead compressor -24 4 0 0 0 key=Key\n", "")
    dry_tap = r.cli("stems", {"recipe": dry, "stems": ["Lead"], "format": "pcm24"})["structuredContent"]["stems"][0]
    assert hashlib.sha256((r.cli_out / dry_tap["artifact"]).read_bytes()).hexdigest() != hashes["Lead"]

    # Meter the whole rendered artifact and preserve scoped source behavior.
    c_handle, m_handle = (t[-1]["handle"] for t in (cli_taps, mcp_taps))
    meter = r.cli("meters", {"artifact": c_handle, "meters": True, "bins": 0})
    assert meter == r.tool("nora_analyze", {"artifact": m_handle, "meters": True, "bins": 0})
    programme = meter["structuredContent"]["meters"]
    assert programme["loudness"]["lufs"] is not None and programme["true_peak"]["dbtp"] is not None
    low = {"asset": "LowRate.wav", "meters": True, "bins": 0}
    low_report = r.cli("meters", low)
    assert low_report == r.tool("nora_analyze", low)
    low_meters = low_report["structuredContent"]["meters"]
    assert low_meters["loudness"]["lufs"] is not None
    assert low_meters["true_peak"]["dbtp"] is None and low_meters["true_peak"]["unavailable"]

    # Exact same source window, inline bytes and real artifact delivery.
    before = r.names()
    clip = {"asset": "Lead.wav", "start_frame": 219, "frame_count": 513}
    inline = r.cli("preview", clip)
    assert inline == r.tool("nora_preview", clip) and r.names() == before
    inline_pcm = base64.b64decode(inline["content"][1]["data"], validate=True)
    clip["delivery"] = "artifact"
    for data, folder in ((r.cli("preview", clip), r.cli_out), (r.tool("nora_preview", clip), r.mcp_out)):
        info = data["structuredContent"]
        assert (info["start_frame"], info["frame_count"]) == (219, 513)
        path = folder / info["artifact"]
        assert path.read_bytes() == inline_pcm
        with wave.open(str(path), "rb") as f, wave.open(str(r.assets / "Lead.wav"), "rb") as s:
            s.setpos(219)
            assert f.readframes(513) == s.readframes(513)
    a = {"start_frame": 577, "frame_count": 71}
    assert r.cli("preview", dict(a, artifact=c_handle)) == r.tool("nora_preview", dict(a, artifact=m_handle))

    r.deny("stems", "nora_eval", dict(want, stems=["Key", "Key"]), "duplicate stem bus")
    r.deny("stems", "nora_eval", dict(want, stems=["Unknown"]), "stem refers to an unknown bus")
    r.deny("stems", "nora_eval", dict(want, output="ShouldNotExist.wav"), "stems cannot be combined with output or reel")
    r.deny("preview", "nora_preview", dict(clip, delivery="else"), "delivery must be audio or artifact")
    large = {"asset": "Lead.wav", "start_frame": 0, "frame_count": 49000}
    r.deny("preview", "nora_preview", large, "preview exceeds PCM byte limit")
    r.deny("meters", "nora_analyze", dict(low, start_frame=5), "provide both start_frame and frame_count, or neither")

    outside = root / "Outside.wav"
    outside.write_bytes(originals["Lead.wav"])
    (r.assets / "Alias.wav").symlink_to(outside)
    for candidate in ({"asset": "../Outside.wav"}, {"asset": "Alias.wav"}, {"artifact": "Outside.wav"}):
        scoped = dict(candidate, start_frame=0, frame_count=16)
        before = r.names()
        failure = r.tool("nora_preview", scoped, True)
        msg = r.cli("preview", scoped, failure)
        assert msg == failure and str(root) not in msg and r.names() == before
    r.cli("stems", {"recipe_file": "Session.nora"}, "expected selected stems")
    r.cli("meters", {"asset": "Lead.wav"}, "expected meters:true")
    assert all((r.assets / name).read_bytes() == data for name, data in originals.items())
    assert outside.read_bytes() == originals["Lead.wav"]

    # Existing local resource command still returns its original plain shape.
    listing = r.cli("library", {"action": "list", "kind": "recipe"})
    assert listing == {"items": ["Session.nora"], "next_after": None}
    print(json.dumps({"stems_pcm_sha256": hashes, "preview_wav_sha256": hashlib.sha256(inline_pcm).hexdigest(),
                      "same_meters": True, "generated_test_only": True}, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nora", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-cli-media-") as tmp:
        check(args.nora.resolve(), Path(tmp))


if __name__ == "__main__":
    main()
