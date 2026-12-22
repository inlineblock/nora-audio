#!/usr/bin/env python3
"""Synthetic audio-link boundary regression; run with a freshly built Nora."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import wave


def invoke(exe, asset_root, output_root, tool, *, writable=False, **args):
    calls = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2025-11-25"}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "nora_" + tool, "arguments": args}},
    ]
    wire = "".join(json.dumps(c) + "\n" for c in calls).encode()
    result = subprocess.run(
        [exe, "mcp", "--assets", asset_root, "--outputs", output_root] + (["--writable-assets"] if writable else []),
        input=wire, capture_output=True, check=True, timeout=10)
    assert not result.stderr, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(rows) == 2 and [r["id"] for r in rows] == [0, 1], rows
    return rows[1]


def success(reply):
    assert not reply.get("error") and not reply["result"].get("isError"), reply
    return reply["result"]


def refused(reply):
    assert reply.get("error") or reply["result"].get("isError"), reply
    assert not any(c.get("type") == "audio" for c in reply.get("result", {}).get("content", [])), reply


def fixture(path):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        f.writeframes(b"\x00\x00\x10\x10\x20\x20\x30\x30" * 32)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("nora", type=Path, nargs="?", default=os.environ.get("NORA"))
    p.add_argument("--work", type=Path)
    opt = p.parse_args()
    if not opt.nora:
        p.error("provide Nora binary or NORA environment variable")
    exe = opt.nora.resolve()
    with tempfile.TemporaryDirectory(prefix="nora-audio-links-", dir=opt.work) as root:
        root = Path(root)
        a, o = root / "assets", root / "out"
        a.mkdir()
        o.mkdir()
        outside = root / "outside.wav"
        fixture(outside)
        fixture(a / "plain.wav")
        os.link(outside, a / "linked.wav")
        (a / "symlink.wav").symlink_to(outside)
        os.mkfifo(a / "fifo.wav")
        def call(tool, **args):
            return invoke(exe, a, o, tool, **args)
        before = outside.read_bytes()
        for n in ("linked.wav", "symlink.wav", "fifo.wav"):
            refused(call("inspect", asset=n))
            refused(call("preview", asset=n, start_frame=0, frame_count=4))
            refused(call("analyze", asset=n, start_frame=0, frame_count=4))
            refused(call("preflight", recipe=f"mix 48000 1024\nlayer {n} 64 1000 0 0\n"))
        success(call("inspect", asset="plain.wav"))
        preview = success(call("preview", asset="plain.wav", start_frame=0, frame_count=4))
        assert any(c.get("type") == "audio" for c in preview["content"]), preview
        assert not list(o.iterdir())
        # A caller can construct an opaque-looking handle; it is not an ACL.
        # Both linked names must actually live in the trusted output root.
        forged_id = "0" * 32
        forged = o / ("nora-render-" + forged_id + ".wav")
        outside_artifact = root / "outside-artifact.wav"
        fixture(outside_artifact)
        os.link(outside_artifact, forged)
        forged_handle = "nora-output:" + forged_id
        for tool in ("inspect", "analyze", "preview"):
            args = {"artifact": forged_handle}
            if tool != "inspect":
                args.update(start_frame=0, frame_count=4)
            refused(call(tool, **args))
        refused(call("compare", a=forged_handle, b=forged_handle, start_frame=0, frame_count=4))
        refused(invoke(exe, a, o, "library", writable=True, action="create",
                       name="stolen.wav", artifact=forged_handle))
        assert not (a / "stolen.wav").exists()
        forged.unlink()
        # Named render is published as two valid hard links in trusted out.
        rendered = success(call("eval", recipe="mix 48000 1024\nlayer plain.wav 64 1000 0 0\n",
                                output="named.wav"))["structuredContent"]
        handle = rendered["handle"]
        opaque = [x for x in o.glob("nora-render-*.wav")]
        assert len(opaque) == 1 and (o / "named.wav").samefile(opaque[0])
        assert opaque[0].stat().st_nlink == 2
        for tool in ("inspect", "analyze", "preview"):
            args = {"artifact": handle}
            if tool != "inspect":
                args.update(start_frame=0, frame_count=4)
            success(call(tool, **args))
        success(call("compare", a=handle, b=handle, start_frame=0, frame_count=4))
        success(invoke(exe, a, o, "library", writable=True, action="create",
                       name="copied.wav", artifact=handle))
        assert (a / "copied.wav").read_bytes() == opaque[0].read_bytes()
        assert (a / "copied.wav").stat().st_nlink == 1

        assert outside.read_bytes() == before
        # More than two names is never a valid artifact, even when in trusted out.
        os.link(opaque[0], root / "third.wav")
        refused(call("preview", artifact=handle, start_frame=0, frame_count=4))
    print("PASS source hardlink/symlink/FIFO, private input, valid two-name artifact, excessive aliases")


if __name__ == "__main__":
    main()
