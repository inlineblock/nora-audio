#!/usr/bin/env python3
"""Native combined gate: archive publications and scoped pattern edits."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

nora = str(Path(os.environ["NORA"]).resolve())
with tempfile.TemporaryDirectory(prefix="nora-joined-storage-") as tmp:
    root, out = Path(tmp) / "assets", Path(tmp) / "out"
    root.mkdir()
    out.mkdir()
    def call(action, status=True, **request):
        raw = subprocess.run(
            [nora, "library", "--assets", str(root), "--outputs", str(out),
             "--writable-assets", json.dumps({"action": action, **request})],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=7)
        assert (raw.returncode == 0) == status, (action, raw)
        return json.loads(raw.stdout) if status else raw.stdout + raw.stderr

    original = "pattern 1 480\nnote 0 62 90 20\n"
    amended = original.replace("62", "63")
    name = "Song.norn"
    resource = root / name
    resource.write_text(original)
    lines = [name]
    for i in range(519):
        key = f"Row-{i:04}.norn"
        (root / key).write_text(original)
        lines.append(key)
    manifest = "pack 2 Stage 1.0.0\n" + "".join(f"pattern {p}\n" for p in sorted(lines, key=str.lower))
    (root / "Encode.txt").write_text(manifest)
    seed = call("read_events", name=name)

    # Simulate a different process already past the per-pattern handshake.
    registry = root / ".nora-pattern-writers"
    registry.mkdir(mode=0o700)
    pattern_lock = registry / "song.norn"
    pattern_lock.mkdir()
    assert "pattern edits in progress" in call(
        "archive_create", status=False, name="Stage.norp", manifest="Encode.txt")
    assert not (root / "Stage.norp").exists()
    assert pattern_lock.exists() and resource.read_text() == original
    assert call("read_events", name=name) == seed
    pattern_lock.rmdir()

    # Likewise simulate the reverse order. A failed independent write must
    # not remove the transaction marker or change the guarded revision.
    root_lock = root / ".nora-library-lock"
    root_lock.mkdir()
    assert "transaction in progress" in call(
        "patch_events", status=False, name=name, revision=seed["revision"],
        edits=[{"index": 0, "key": 63}])
    assert root_lock.exists() and resource.read_text() == original
    root_lock.rmdir()

    call("archive_create", name="Stage.norp", manifest="Encode.txt")
    # Archive page offset is an archive index, not limited to 512 notes.
    tail = call("archive_members", name="Stage.norp", offset=513, limit=7)
    assert len(tail["items"]) == 7 and tail["next_offset"] is None
    assert tail["items"][-1]["name"] == name

    pattern_lock.mkdir()
    assert "pattern edits in progress" in call(
        "archive_import", status=False, name="Stage.norp")
    assert not (root / "Stage-1.0.0").exists()
    call("archive_extract", name="Stage.norp", member=name)
    assert (out / name).read_text() == original
    pattern_lock.rmdir()
    call("patch_events", name=name, revision=seed["revision"],
         edits=[{"index": 0, "key": 63}])
    assert resource.read_text() == amended
    dest = call("archive_import", name="Stage.norp")["directory"]
    assert (root / dest / name).read_text() == original
    assert not list(registry.iterdir())
    assert not any(path.name.startswith(".nora-") for path in root.iterdir() if path!=registry)
print("PASS: archive/pattern shared two-way writer gate; readonly & scoped output independent; 520 indexed members and archive offset 513")
