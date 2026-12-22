#!/usr/bin/env python3
"""Real stdio cancellation inside archive copying, using one synthetic 8 MiB input."""
import json
import os
from pathlib import Path
import selectors
import struct
import subprocess
import tempfile
import time

NORA = Path(os.environ["NORA"]).resolve()
PCM_BYTES = 8 * 1024**2
MANIFEST = "pack 2 Test 1.0.0\nsample Tone.wav CC0-1.0 Synthetic silence\n"

def wire(identifier, method, params):
    message = dict(jsonrpc="2.0", method=method, params=params)
    if identifier is not None:
        message["id"] = identifier
    return json.dumps(message).encode() + b"\n"

def request(identifier, action, name="Test.norp", **options):
    return wire(identifier, "tools/call", dict(name="nora_library",
        arguments=dict(action=action, name=name, **options)))

def command(assets, out):
    return [NORA, "mcp", "--assets", assets, "--outputs", out, "--writable-assets"]

def success(assets, out, action, name="Test.norp", **options):
    result = subprocess.run(command(assets, out), input=wire(0, "initialize", dict(protocolVersion="2025-11-25")) + request(1, action, name, **options),
        capture_output=True, check=True, timeout=15)
    reply = next(m["result"] for m in map(json.loads, result.stdout.splitlines()) if m.get("id") == 1)
    assert not reply["isError"], reply
    return reply["structuredContent"]

def cancel_in_copy(assets, out, staged_paths, action, **options):
    process = subprocess.Popen(command(assets, out), stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    try:
        process.stdin.write(wire(0, "initialize", dict(protocolVersion="2025-11-25")))
        with selectors.DefaultSelector() as wait:
            wait.register(process.stdout, selectors.EVENT_READ)
            assert wait.select(5)
            assert json.loads(process.stdout.readline())["id"] == 0
        process.stdin.write(request(1, action, **options))
        deadline = time.monotonic() + 5
        while True:
            partial = False
            for path in staged_paths():
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    continue
                if 0 < size < PCM_BYTES:
                    partial = True
                    break
            if partial:
                break
            assert time.monotonic() < deadline, (action, "copy phase not observed")
            time.sleep(0.0001)
        cancel = wire(None, "notifications/cancelled", dict(requestId=1))
        # A subsequent barrier must complete; this checks worker/lock recovery.
        ping = wire(2, "tools/call", dict(name="nora_library",
            arguments=dict(action="list", limit=1)))
        output, logs = process.communicate(cancel + ping, timeout=15)
        assert process.returncode == 0, logs
        replies = {m["id"]: m["result"] for m in map(json.loads, output.splitlines())}
        assert set(replies) == {2} and not replies[2]["isError"], (action, replies)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
    assert not (assets / ".nora-library-lock").exists(), action
    assert not list(out.glob(".nora-archive-*")), action

with tempfile.TemporaryDirectory(prefix="nora-archive-cancel-") as raw:
    root = Path(raw)
    assets, out = root / "assets", root / "out"
    assets.mkdir()
    out.mkdir()
    with (assets / "Tone.wav").open("wb") as signal:
        signal.write(struct.pack("<4sI8sIHHIIHH4sI", b"RIFF", PCM_BYTES + 36,
            b"WAVEfmt ", 16, 1, 1, 48000, 96000, 2, 16, b"data", PCM_BYTES))
        signal.truncate(44 + PCM_BYTES)
    initial = set(assets.iterdir())
    stage = assets / ".nora-library-lock"
    cancel_in_copy(assets, out, lambda: [stage / "archive"], "archive_create", text=MANIFEST)
    assert set(assets.iterdir()) == initial
    success(assets, out, "archive_create", text=MANIFEST)
    initial = set(assets.iterdir())
    revision = success(assets, out, "archive_inspect")["revision"]
    cancel_in_copy(assets, out, lambda: [stage / "archive"], "archive_replace",
        text=MANIFEST.replace("1.0.0", "2.0.0"), revision=revision)
    assert set(assets.iterdir()) == initial
    assert success(assets, out, "archive_inspect")["revision"] == revision
    cancel_in_copy(assets, out, lambda: [stage / "install" / "Tone.wav"], "archive_import")
    assert set(assets.iterdir()) == initial
    cancel_in_copy(assets, out, lambda: list(out.glob(".nora-archive-*")), "archive_export")
    assert not list(out.iterdir())
    cancel_in_copy(assets, out, lambda: list(out.glob(".nora-archive-*")), "archive_extract", member="Tone.wav")
    assert not list(out.iterdir())
    assert set(assets.iterdir()) == initial
    # A successful retry verifies these actions did not latch a lock or consume a name.
    success(assets, out, "archive_extract", member="Tone.wav")
    assert (out / "Tone.wav").stat().st_size == 44 + PCM_BYTES
    success(assets, out, "archive_import")
    assert (assets / "Test-1.0.0" / "Tone.wav").stat().st_size == 44 + PCM_BYTES
print("PASS: active cancellation during each of five archive copy paths, no publication or stale lock, successful retries")
