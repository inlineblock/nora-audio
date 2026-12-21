#!/usr/bin/env python3
"""Generic inspect/get on v1 and indexed .norp. No external files or network."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

nora = str(Path(os.environ["NORA"]).resolve())
init = dict(jsonrpc="2.0", id=0, method="initialize", params=dict(protocolVersion="2025-11-25"))

with tempfile.TemporaryDirectory(prefix="nora-dispatch-") as tmp:
    root, out = Path(tmp)/"assets", Path(tmp)/"out"
    root.mkdir()
    out.mkdir()

    def call(action, name, ok=True, write=False, env=None, **opts):
        args = dict(action=action, name=name, **opts)
        req = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="nora_library", arguments=args))
        command = [nora, "mcp", "--assets", str(root), "--outputs", str(out)]
        if write:
            command.append("--writable-assets")
        raw = subprocess.run(command, input=json.dumps(init)+"\n"+json.dumps(req)+"\n", text=True,
                             capture_output=True, timeout=20, check=True, env=env)
        line = raw.stdout.splitlines()[-1]
        result = json.loads(line)["result"]
        assert ok == (not result["isError"]), result
        assert str(root) not in line
        return result["structuredContent"] if ok else result["content"][0]["text"]

    # Use a real v1 writer; do not hand-construct an obsolete header.
    (root/"Beat.norn").write_text("pattern 1 120\nnote 0 36 100 30\n")
    v1 = "pack 1 One 1.0.0\npattern Beat.norn\n"
    old = call("create", "One.norp", text=v1, write=True)
    cap = dict(os.environ, NORA_ARCHIVE_MAX_BYTES="32")
    assert call("get", "One.norp", env=cap)["text"] == v1
    summary = call("inspect", "One.norp", env=cap)
    assert summary["revision"] == old["revision"] and summary["members"][0]["name"] == "Beat.norn"
    with (root/"One.norp").open("r+b") as f:
        f.seek(-1, 2)
        tail = f.read(1)
        f.seek(-1, 2)
        f.write(bytes([tail[0] ^ 1]))
    assert "checksum" in call("inspect", "One.norp", ok=False)

    # The opt-in large fixture exercises an actual package above the v1 limit.
    n = 50 * 1024**2 if os.getenv("NORA_TEST_ARCHIVE_LARGE") == "1" else 1024
    with (root/"Hit.wav").open("wb") as f:
        f.write(struct.pack("<4sI8sIHHIIHH4sI", b"RIFF", n+36, b"WAVEfmt ", 16, 1, 1, 48000, 96000, 2, 16, b"data", n))
        f.truncate(44+n)
    (root/"Input.txt").write_text("pack 2 Two 1.0.0\nsample Hit.wav CC0-1.0 Generated test signal\n")
    p = root/"Two.norp"
    call("archive_create", p.name, manifest="Input.txt", write=True)
    summary = call("archive_inspect", p.name)
    assert call("inspect", p.name) == {**summary, "format":2, "browse":"archive_members"}
    assert summary["bytes"] > n and summary["members"] == 1
    assert "archive_members" in call("get", p.name, ok=False)
    assert "oversized" in call("inspect", p.name, env=cap, ok=False)
    assert "unexpected" in call("inspect", p.name, member="Hit.wav", ok=False)
    call("inspect", "../Two.norp", ok=False)
    (root/"Song.nora").write_text("mix 48000 96000\nlayer Hit.wav 0 1000 0 0\n")
    (root/"Project.txt").write_text("project 2 Live 1.0.0 Song.nora master=Hit.wav\nmaster Hit.wav CC0-1.0 Generated test signal\nsong Song.nora\n")
    call("archive_create","Live.norie",manifest="Project.txt",write=True)
    project=call("archive_inspect","Live.norie")
    assert call("inspect","Live.norie")=={**project,"format":2,"browse":"archive_members"}
    assert project["entry"]=="Song.nora" and project["master"]=="Hit.wav"
    assert "archive_extract" in call("get","Live.norie",ok=False)
    assert "oversized" in call("inspect","Live.norie",env=cap,ok=False)
    (root/"Imposter.norie").write_bytes((root/"One.norp").read_bytes())
    assert "indexed" in call("inspect","Imposter.norie",ok=False)
    assert "archive" in call("get","Imposter.norie",ok=False)
    (root/"Jump.norp").symlink_to(p)
    assert "regular" in call("inspect", "Jump.norp", ok=False)
    os.link(p, root/"Alias.norp")
    assert "regular" in call("get", p.name, ok=False)
    (root/"Alias.norp").unlink()
    with p.open("r+b") as f:
        f.seek(-48, 2)
        f.write(b"!")
    for action in ["inspect", "get"]:
        assert "footer" in call(action, p.name, ok=False)
    assert not list(out.iterdir())
print(f"PASS: private v1/v2 format dispatch, bounded get, bad checksums/footer, links, host caps, {summary['bytes']} bytes")
