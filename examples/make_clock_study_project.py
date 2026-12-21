#!/usr/bin/env python3
"""Create one original Clock Study .norie, then prove it reopens by itself."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from make_public_fixtures import DRUM_NAMES, RATE, SCORE_NAME, TONE, score_files

PROJECT = "Clock-Study.norie"
MASTER = "Playback.wav"
NOTES = "Notes.md"
LICENSE = "CC0-1.0"
CREATOR = "Nora contributors"
ORIGIN = "Original synthetic Clock Study fixture"
RIGHTS = f"{LICENSE} {ORIGIN} | creator={CREATOR}"
NOTES_TEXT = """# Clock Study

An original 18.5-second clock test. Three tempos move a synthetic kit and
a pitched tone through independent patterns. All source sounds were made
from integer waveforms; the project uses no third-party recordings.

- Open this file in Nora Studio to inspect the arrangement and play its
  embedded native render.
- To edit and re-render, import the project using Nora and work in the
  newly created folder.
- The arrangement, notes and generated audio are dedicated to the public
  domain under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
"""


def need(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def wav_check(path):
    pcm = hashlib.sha256()
    peak = 0
    with wave.open(str(path), "rb") as w:
        channels, width, rate, frames = w.getparams()[:4]
        need((channels, width, rate, frames) == (2, 2, RATE, 888000),
             "Clock Study master is not the expected PCM16 stereo render.")
        for data in iter(lambda: w.readframes(32768), b""):
            pcm.update(data)
            peak = max(peak, max(abs(n) for (n,) in struct.iter_unpack("<h", data)))
    need(0 < peak < 32767, "Clock Study master is silent or clipped.")
    return {"rate": rate, "frames": frames, "channels": channels,
            "bits_per_sample": width * 8, "peak_pcm": peak, "pcm_sha256": pcm.hexdigest(),
            "wav_sha256": sha256(path)}


def cmd(binary, cwd, *args):
    result = subprocess.run([str(binary), *map(str, args)], cwd=cwd,
                            capture_output=True, check=False, timeout=60)
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        if not message:
            message = result.stdout.decode("utf-8", errors="replace").strip()
        raise ValueError(message.splitlines()[0] if message else "Nora command failed.")
    return result.stdout


def library(binary, assets, outputs, action, *, writable=False, **options):
    args = ["library", "--assets", assets, "--outputs", outputs]
    if writable:
        args.append("--writable-assets")
    payload = {"action": action, "name": PROJECT, **options}
    return json.loads(cmd(binary, assets, *args, json.dumps(payload, separators=(",", ":"))))


def render(binary, source, recipe, target):
    return json.loads(cmd(binary, source, "eval", recipe, "--out", target,
                          "--format", "pcm16", "--channels", "2"))


def text(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write(value)


def wire(binary, assets, outputs, expected_members, token_encoding=None):
    names = ["inspect", "archive_get_notes", "archive_members"]
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "clock-study-quickstart", "version": "1"}}}
    requests = [init]
    for i, action in enumerate(names, 1):
        arguments = {"action": action, "name": PROJECT}
        if action == "archive_members":
            arguments["limit"] = 32
        requests.append({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                         "params": {"name": "nora_library", "arguments": arguments}})
    messages = [(json.dumps(r, separators=(",", ":")) + "\n").encode("utf-8") for r in requests]
    proc = subprocess.run([str(binary), "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                          input=b"".join(messages), capture_output=True, timeout=30, check=True)
    replies = {json.loads(line)["id"]: line for line in proc.stdout.splitlines(keepends=True)}
    need(set(replies) == set(range(len(requests))), "Unexpected MCP response IDs.")
    need("serverInfo" in json.loads(replies[0])["result"], "MCP initialize failed.")
    metrics = {}
    data = {}
    for i, name in enumerate(names, 1):
        reply = json.loads(replies[i])["result"]
        need(not reply["isError"], f"MCP {name} failed.")
        data[name] = reply["structuredContent"]
        row = {"request_bytes": len(messages[i]), "response_bytes": len(replies[i])}
        if token_encoding is not None:
            row["request_o200k_base_tokens"] = len(token_encoding.encode_ordinary(messages[i].decode("utf-8")))
            row["response_o200k_base_tokens"] = len(token_encoding.encode_ordinary(replies[i].decode("utf-8")))
        metrics[name] = row
    need(data["inspect"].get("format") == 2 and data["inspect"].get("notes") == NOTES,
         "MCP did not discover the expected indexed project and notes.")
    need(data["archive_get_notes"]["text"] == NOTES_TEXT, "MCP notes were not byte-exact.")
    rows = data["archive_members"]["items"]
    need(len(rows) == expected_members and data["archive_members"]["next_offset"] is None,
         "MCP did not list all bundled members.")
    need(all(r["rights"] == {"license": LICENSE, "origin": ORIGIN, "creator": CREATOR}
             for r in rows), "MCP did not retain every declared source right.")
    return metrics


def make(binary, new_directory, tokenizer=None):
    src, cold, outputs = (new_directory / name for name in ("assets", "cold", "outputs"))
    for directory in (src, cold, outputs):
        directory.mkdir()
    score_files(src)
    text(src / NOTES, NOTES_TEXT)
    mix = render(binary, src, SCORE_NAME, MASTER)
    need(mix["clipped_samples"] == 0, "Clipping was reported by Nora.")
    original = wav_check(src / MASTER)
    roles = {**dict.fromkeys(DRUM_NAMES, "oneshot"), TONE: "sample",
             "Kit.nori": "instrument", "Tone.nori": "instrument",
             "Needle.norn": "pattern", "Pickup.norn": "pattern", "Steps.norn": "pattern",
             SCORE_NAME: "song", MASTER: "master", NOTES: "notes"}
    ordered = sorted(roles, key=str.casefold)
    need({p.name for p in src.iterdir()} == set(ordered), "Unexpected fixture files.")
    manifest = f"project 2 Clock-Study 1.0.0 {SCORE_NAME} master={MASTER} notes={NOTES}\n"
    manifest += "".join(f"{roles[n]} {n} {RIGHTS}\n" for n in ordered)
    text(src / "Project.txt", manifest)
    made = library(binary, src, outputs, "archive_create", writable=True, manifest="Project.txt")
    need(made["members"] == len(roles), "Archive builder returned the wrong member count.")
    # Fresh library gets only the project, simulating another person's device.
    archive = src / PROJECT
    shutil.copyfile(archive, cold / PROJECT)
    receipt = library(binary, cold, outputs, "archive_import", writable=True)
    installed = cold / receipt["directory"]
    need({p.name for p in installed.iterdir()} == set(ordered) | {"MANIFEST.txt"},
         "Cold import did not recover every expected file.")
    need((installed / "MANIFEST.txt").read_bytes() == manifest.encode("utf-8"),
         "The manifest changed during transport.")
    members = {n: sha256(src / n) for n in ordered}
    need(all(sha256(installed / n) == members[n] for n in ordered), "Cold import changed member bytes.")
    render(binary, installed, SCORE_NAME, "Reopened.wav")
    need(wav_check(installed / "Reopened.wav") == original, "Cold re-render changed the master.")
    encoding = tokenizer[1] if tokenizer else None
    messaging = wire(binary, cold, outputs, len(ordered), token_encoding=encoding)
    return archive, {"project": PROJECT, "binary_sha256": sha256(binary),
                     "archive_sha256": sha256(archive), "archive_bytes": archive.stat().st_size,
                     "members": members, "master": original, "cold_pcm_match": True,
                     "mcp_read_only_jsonl": messaging,
                     "tokenizer": tokenizer[0] if tokenizer else None}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path, help="new local folder (never overwritten)")
    p.add_argument("--nora", required=True, type=Path, help="built Nora executable with indexed project support")
    p.add_argument("--count-tokens", action="store_true",
                   help="optional: use installed tiktoken o200k_base; it may obtain its encoding table")
    args = p.parse_args()
    dest, binary = args.destination.absolute(), args.nora.resolve()
    try:
        need(binary.is_file() and os.access(binary, os.X_OK), "Choose an executable Nora binary.")
        need(not os.path.lexists(dest), "Choose a new output folder; nothing is overwritten.")
        tokenizer = None
        if args.count_tokens:
            import importlib.metadata
            import tiktoken
            tokenizer = ({"name": "o200k_base", "tiktoken_version": importlib.metadata.version("tiktoken")},
                         tiktoken.get_encoding("o200k_base"))
        with tempfile.TemporaryDirectory(prefix=".clock-study-", dir=dest.parent) as tmp:
            archive, receipt = make(binary, Path(tmp), tokenizer)
            # All checks pass before publication. This creates a fresh folder
            # and links only an already-complete archive (no replace operation).
            dest.mkdir()
            os.link(archive, dest / PROJECT)
            archive.unlink()
            text(dest / "verification.json", json.dumps(receipt, indent=2) + "\n")
        print(f"Created {dest / PROJECT}")
        print(f"Verified {receipt['archive_bytes']:,} bytes, {len(receipt['members'])} members, and exact cold re-render.")
    except (ImportError, OSError, ValueError, subprocess.SubprocessError) as error:
        p.exit(1, f"Clock Study: {error}\n")


if __name__ == "__main__":
    main()
