#!/usr/bin/env python3
"""Read v2 member credits without extracting audio or paging the whole table."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

nora = str(Path(os.environ["NORA"]).resolve())
from make_public_fixtures import write_hit
init = {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25",
        "capabilities":{},"clientInfo":{"name":"credits","version":"1"}}}

with tempfile.TemporaryDirectory(prefix="nora-credits-") as tmp:
    root, out = Path(tmp) / "assets", Path(tmp) / "out"
    root.mkdir()
    out.mkdir()
    archive = root / "Kit.norp"

    def request(action, ok=True, write=False, **options):
        args = dict(action=action, name=archive.name, **options)
        req = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="nora_library", arguments=args))
        command = [nora, "mcp", "--assets", str(root), "--outputs", str(out)]
        if write:
            command.append("--writable-assets")
        raw = subprocess.run(command, input=json.dumps(init)+"\n"+json.dumps(req)+"\n", text=True,
                             capture_output=True, timeout=10, check=True)
        row = raw.stdout.splitlines()[-1]
        result = json.loads(row)["result"]
        assert ok == (not result["isError"]), result
        assert len(row.encode()) < 17 * 1024 and str(root) not in row
        return result["structuredContent"] if ok else result["content"][0]["text"]

    # A genuinely valid, generated CC0 FLAC, not a private recording.
    original = write_hit(root)
    role, hit, license_id, source = original.split(maxsplit=3)
    creator = "Nora fixture generator"
    rows = {hit: original + " | creator=" + creator}
    private = ["file:///local/test", "https://example.org/recording?access_token=private",
               "/home/test/recording", "mailto:person@example.org", r"C:\Users\test\file", "https://user:pw@example.org"]
    for i in range(32):
        name = f"Row{i:03}.norn"
        (root/name).write_text("pattern 1 120\nnote 0 36 100 30\n")
        prefix = f"pattern {name}"
        if i < len(private):
            rows[name] = f"{prefix} CC0-1.0 {private[i]}"
        elif i == 6:
            rows[name] = prefix
        elif i == 7:
            rows[name] = prefix + ' CC-BY-4.0 https://example.org/notes | creator=Zoë "A" Ortiz'
        else:
            prefix += " MIT "
            rows[name] = prefix + '"' * (4095 - len(prefix))
    expected = sorted(rows, key=str.lower)
    manifest = "pack 2 Kit 1.0.0\n" + "".join(rows[x] + "\n" for x in expected)
    (root / "Input.txt").write_text(manifest)
    request("archive_create", write=True, manifest="Input.txt")
    assert "member" not in request("archive_inspect")
    page, offset, seen = {}, 0, []
    while offset is not None:
        page = request("archive_members", offset=offset, limit=64)
        assert page["items"]
        seen.extend(page["items"])
        offset = page["next_offset"]
        assert offset is None or offset == len(seen)
    assert [r["name"] for r in seen] == expected
    assert len(page["items"]) < len(seen)  # credit byte budget made a short page
    assert request("archive_members", offset=len(seen))["items"] == []
    assert seen[0]["role"] == role
    assert seen[0]["rights"] == {"license":license_id,"origin":source,"creator":creator}
    assert seen[7]["rights"] is None
    assert seen[8]["rights"] == {"license":"CC-BY-4.0","origin":"https://example.org/notes",
                                 "creator":'Zoë "A" Ortiz'}
    for record in seen[1:1+len(private)]:
        assert record["rights"] == {"license":"CC0-1.0","redacted":True}
    for record in seen:
        name = record["name"]
        assert request("archive_inspect", member=name)["member"] == record
        if name.startswith("Row") and name >= "Row008":
            assert record["rights"]["origin"] == rows[name].split(maxsplit=3)[3]
    assert not list(out.iterdir())
    assert request("archive_extract", write=True, member=hit) == seen[0]
    assert (out/hit).read_bytes() == (root/hit).read_bytes()
    folder = request("archive_import", write=True)["directory"]
    assert (root/folder/"MANIFEST.txt").read_text() == manifest
    assert (root/folder/hit).read_bytes() == (root/hit).read_bytes()

    # Metadata previews must not attach the next row's origin to the wrong file.
    with archive.open("r+b") as f:
        f.seek(-48, 2)
        off = struct.unpack("<8s5Q", f.read(48))[3]
        f.seek(off + manifest.index(hit))
        f.write(b"x")
    request("archive_inspect", ok=False, member=hit)
    request("archive_members", ok=False, offset=0)
print("PASS: generated CC0 credits, bounded pages, text and Unicode, private references, cold import, mismatch")
