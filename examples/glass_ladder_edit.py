#!/usr/bin/env python3
"""Write and render Glass Ladder from generated local tones, then edit one phrase."""

import argparse
from hashlib import sha256
import json
from math import cos, exp, pi, sin
from pathlib import Path
import struct
import subprocess
import wave


RATE = 48_000
BARS = 8
FRAMES = BARS * RATE * 2
CHORDS = ((62, 65, 69, 72), (60, 64, 67, 71),
          (57, 60, 64, 69), (55, 59, 62, 69))
NAMES = {"soft": ("Soft-A.wav", "Soft-B.wav"), "firm": ("Firm-A.wav", "Firm-B.wav")}


def jsonl(row):
    return (json.dumps(row, separators=(",", ":")) + "\n").encode()


def client(nora, assets, output, tool, **arguments):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "glass-ladder-example", "version": "1"}}}
    ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {"name": "nora_" + tool, "arguments": arguments}}
    call = jsonl(request)
    process = subprocess.run(
        [str(nora), "mcp", "--assets", str(assets), "--outputs", str(output),
         "--writable-assets"], input=jsonl(init) + jsonl(ready) + call,
        capture_output=True, timeout=25, check=True)
    replies = {row["id"]: row for row in map(json.loads, process.stdout.splitlines())
               if "id" in row}
    assert replies[1]["result"]["protocolVersion"] == "2025-11-25"
    result = replies[2]["result"]
    if result.get("isError"):
        raise RuntimeError(result["content"][0]["text"])
    return result["structuredContent"], len(call)


def tone(path, firm, alternate):
    """Synthetic one-shot at C4 with two touch layers and two timbres per layer."""
    length = RATE // 5
    pcm = bytearray()
    for i in range(length):
        age = i / RATE
        phase = 2 * pi * 261.625565 * age
        envelope = min(1, i / 120, (length - i - 1) / 220) * exp(-age * 31)
        if firm:
            color = .31 * sin(2 * phase + alternate * .25) + .16 * sin(4 * phase)
        else:
            color = .13 * sin(2 * phase - alternate * .3) + .05 * cos(3 * phase)
        pcm.extend(struct.pack("<h", round((15500 if firm else 8000)
                                           * envelope * (sin(phase) + color))))
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)


def note_text(rows):
    return "pattern 1 480\n" + "".join("note {} {} {} {}\n".format(*row) for row in rows)


def recipe(pattern):
    return ("mix 48000 {}\nclock 480\ntempo 0 120\n"
            "bus Ladder master\nbus Bed master\ninstrument ladder Ladder.nori\n"
            "instrument bed Bed.nori\npattern ladder {} tick=0 bus=Ladder\n").format(
                FRAMES, pattern) + "".join(
          "note bed {} {} 65 duration=79920 bus=Bed\n".format(
              bar * 2 * RATE, CHORDS[(bar // 2) % len(CHORDS)][0] - 24)
          for bar in range(BARS))


def pcm(path):
    with wave.open(str(path), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(),
                wav.getnframes()) == (2, 3, RATE, FRAMES)
        return wav.readframes(FRAMES)


def run(nora, directory):
    directory.mkdir()  # Refuse an existing destination; never overwrite assets.
    assets, output = directory / "assets", directory / "outputs"
    assets.mkdir()
    output.mkdir()

    def rpc(tool, **args):
        return client(nora, assets, output, tool, **args)

    for layer, names in NAMES.items():
        for index, name in enumerate(names):
            tone(assets / name, layer == "firm", index)

    mapping = "instrument 1 dynamics=recorded\n" + "".join(
        "zone {0} {0} 60 {1} {2} {3} release=450\n".format(key, lo, hi, name)
        for key in range(55, 73)
        for lo, hi, layer in ((1, 79, "soft"), (80, 127, "firm"))
        for name in NAMES[layer])
    (assets / "Ladder.nori").write_text(mapping, encoding="utf-8")
    (assets / "Bed.nori").write_text(
        "instrument 1\nvoice harmonic low=24 high=54 attack_ms=25 decay_ms=140 "
        "sustain_milli=710 release_ms=180 partials=1:1000,2:160,3:65\n",
        encoding="utf-8")

    page, _ = rpc("inspect", asset="Ladder.nori", limit=20)
    rest, _ = rpc("inspect", asset="Ladder.nori", offset=page["next_offset"],
                  revision=page["revision"], limit=20)
    assert page["zone_count"] == 36 and rest["next_offset"] is None
    assert rest["revision"] == page["revision"]
    assert all(zone["takes"] == 2 for zone in page["zones"] + rest["zones"])

    contour = (0, 1, 2, 0, 3, 2, 1, 2)
    notes = [(bar * 1920 + i * 80, CHORDS[(bar // 2) % 4][contour[i % 8]],
              98 if i % 6 == 0 else 65 + i % 11, 51 + i % 7)
             for bar in range(BARS) for i in range(24)]
    original = note_text(notes)
    for label in ("Original", "Typed", "Whole"):
        (assets / (label + ".norn")).write_text(original, encoding="utf-8")
        (assets / (label + ".nora")).write_text(recipe(label + ".norn"), encoding="utf-8")

    index = 6 * 24
    pivot = notes[index][0]
    inserts = [(pivot + 26, 65, 99, 40), (pivot + 64, 69, 86, 42)]
    wanted = note_text(notes[:index] + inserts + notes[index + 1:])
    read, typed_read_bytes = rpc("library", action="read_events", name="Typed.norn",
                                 start_tick=pivot, end_tick=pivot + 1, limit=1)
    assert read["events"][0] == [index, *notes[index]]
    whole, whole_read_bytes = rpc("library", action="get", name="Whole.norn")
    assert whole["revision"] == read["revision"]
    typed, typed_bytes = rpc("library", action="patch_events", name="Typed.norn",
                             revision=read["revision"], delete_indices=[index],
                             inserts=[dict(zip(("tick", "key", "velocity", "duration"), row))
                                      for row in inserts])
    rewritten, whole_bytes = rpc("library", action="replace", name="Whole.norn",
                                 revision=whole["revision"], text=wanted)
    assert typed["revision"] == rewritten["revision"]
    assert (assets / "Typed.norn").read_bytes() == (assets / "Whole.norn").read_bytes()
    assert (assets / "Original.norn").read_bytes() == original.encode()

    def render(label, buses):
        options = {"recipe_file": label + ".nora", "stems": buses, "format": "pcm24"}
        rpc("preflight", **options)
        take, _ = rpc("eval", **options)
        files = {entry["bus"]: output / entry["artifact"] for entry in take["stems"]}
        return {bus: pcm(file) for bus, file in files.items()}, {
            bus: file.relative_to(directory).as_posix() for bus, file in files.items()}

    before, original_files = render("Original", ["Bed", "master"])
    after, edited_files = render("Typed", ["Bed", "master"])
    whole_result, _ = render("Whole", ["master"])
    control = whole_result["master"]
    assert after["master"] == control != before["master"]
    assert any(after["Bed"]) and after["Bed"] == before["Bed"]
    prefix = pivot * (RATE // 960) * 6  # 120 BPM, stereo PCM24.
    assert after["master"][:prefix] == before["master"][:prefix]
    return {"fixture": "Glass Ladder (all tones generated locally)",
            "number_of_original_notes": len(notes), "instrument_zones": 36,
            "same_edited_pcm": True, "unchanged_bed_stem": True,
            "wav_files": {"original": original_files, "edited": edited_files},
            "master_pcm24_sha256": sha256(control).hexdigest(),
            "request_bytes": {"edit_only": {"typed": typed_bytes, "whole": whole_bytes},
                              "read_then_edit": {"typed": typed_read_bytes + typed_bytes,
                                                 "whole": whole_read_bytes + whole_bytes}}}


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--nora", type=Path, required=True, help="current native Nora executable")
    args.add_argument("--output", type=Path, required=True, help="new directory for sources and WAVs")
    options = args.parse_args()
    report = run(options.nora.resolve(strict=True), options.output.resolve())
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
