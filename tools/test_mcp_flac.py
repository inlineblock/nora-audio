#!/usr/bin/env python3
"""Scoped FLAC intake contract; FFmpeg independently encodes test fixtures."""
import base64
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import tempfile

from test_flac import crc, h, native_header, wave_file

NORA = Path(os.environ["NORA"]).resolve()
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")


def transact(assets, outputs, calls):
    rows = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "flac-mcp-check", "version": "1"},
        }},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    rows.extend({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                 "params": {"name": name, "arguments": arguments}}
                for i, (name, arguments) in enumerate(calls, 1))
    run = subprocess.run([NORA, "mcp", "--assets", assets, "--outputs", outputs],
                         input="".join(json.dumps(row) + "\n" for row in rows),
                         text=True, capture_output=True, timeout=15, check=True)
    replies = [json.loads(line) for line in run.stdout.splitlines()]
    assert replies[0]["id"] == 0
    indexed = {reply["id"]: reply for reply in replies}
    assert len(replies) == len(indexed) == len(rows) - 1 and set(indexed) == set(range(len(rows) - 1)), replies
    return [indexed[i].get("result", indexed[i].get("error")) for i in range(1, len(rows) - 1)]


def result(reply):
    assert not reply.get("isError") and "structuredContent" in reply, reply
    return reply["structuredContent"]


def reported_error(reply, want):
    assert (reply.get("isError") or "code" in reply) and want in str(reply), reply


def render_recipe(name, frames=9000, start=80, end=5750, rate=48000, flags=""):
    return f"mix {rate} {frames}\ncue HIT 29\nlayer {name} @HIT 927 -355 13:23 in={start} out={end}{flags}\n"


def encoded_asset(root, name, rate, ch, bits, vals):
    wav, flac = root / (name + ".wav"), root / (name + ".flac")
    wave_file(wav, rate, ch, bits, vals)
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", wav,
                    "-c:a", "flac", "-compression_level", "7", flac], check=True, timeout=10)
    return wav, flac


def stored_bytes(reply, outputs):
    details = result(reply)
    assert details["artifact"].startswith("nora-render-") and details["artifact"].endswith(".wav")
    assert details["handle"].startswith("nora-output:")
    return (outputs / details["artifact"]).read_bytes()


def first_pcm(chunk):
    return base64.b64decode(next(x["data"] for x in chunk["content"] if x["type"] == "audio"))


def metadata_checks(root, assets, outputs, mono_flac, frames):
    corrupt_bytes = mono_flac.read_bytes()
    (assets / "corrupt.flac").write_bytes(corrupt_bytes[:-1] + bytes([corrupt_bytes[-1] ^ 1]))
    oversized = assets / "oversized.flac"
    with oversized.open("wb") as out:
        out.write(corrupt_bytes)
        out.truncate(16 * 1024 * 1024 + 1)
    big_files = [f"bytes_{i}.flac" for i in range(4)]
    for name in big_files:
        with (assets / name).open("wb") as out:
            out.write(native_header(48000, 1, 16, 512))
            out.truncate(16 * 1024 * 1024 - 100)
    (assets / "loud_count.flac").write_bytes(native_header(48000, 2, 24, 4_000_000) + b"\0")
    (assets / "unknown.flac").write_bytes(native_header(48000, 2, 24, 0) + b"\0")
    (assets / "artist.ogg").write_bytes(b"OggS" + b"\0" * 65)
    (assets / "link.flac").symlink_to(mono_flac)
    os.mkfifo(assets / "fifo.flac")
    assert not list(outputs.iterdir())
    def pre(name):
        return ("nora_preflight", {"recipe": render_recipe(name)})
    group = [
        ("nora_assets", {"limit": 64}),
        ("nora_assets", {"after": "mono.flac", "limit": 1}),
        ("nora_inspect", {"asset": "mono.flac"}),
        ("nora_inspect", {"asset": "corrupt.flac"}),
        pre("mono.flac"), pre("corrupt.flac"),
        pre("../mono.flac"), pre("link.flac"), pre("fifo.flac"),
        pre("oversized.flac"), pre("artist.ogg"), pre("loud_count.flac"), pre("unknown.flac"),
        ("nora_preflight", {"recipe":
            "mix 48000 20\n" + "".join(f"layer {name} 0 1000 0 0 in=0 out=10\n" for name in big_files)
        }),
        ("nora_preflight", {"recipe":
            "mix 48000 40\nlayer mono.flac 0 1000 0 0 in=0 out=20\nlayer mono.flac 20 1000 0 0 in=0 out=20\n"
        }),
        ("nora_preflight", {"recipe": f"mix 48000 5\nlayer mono.flac 0 1000 0 0 in={frames} out={frames + 1}\n"}),
    ]
    replies = transact(assets, outputs, group)
    names = result(replies[0])["assets"]
    assert names == sorted(names)
    assert "mono.flac" in names and "stereo.wav" in names and "stereo.flac" in names
    assert not set(names) & {"link.flac", "fifo.flac", "oversized.flac", "artist.ogg"}
    nextpage = result(replies[1])
    assert nextpage["assets"] == [name for name in names if name > "mono.flac"][:1]
    assert nextpage["next_after"] == nextpage["assets"][0]
    for ix, file in [(2, mono_flac), (3, assets / "corrupt.flac")]:
        meta = result(replies[ix])
        assert meta == {"ok": True, "source_container": "flac", "sample_format": "pcm16",
                        "rate": 48000, "channels": 1, "frames": frames, "stored_bytes": file.stat().st_size,
                        "decoded_audio_bytes_est": 2 * frames, "metered": False}, meta
        assert len(json.dumps(replies[ix])) < 550
    preflight = result(replies[4])
    assert preflight == result(replies[5])  # CRC bytes are not read in admission.
    assert preflight["pcm_checked"] is False and preflight["input_read_bytes_est"] >= mono_flac.stat().st_size
    assert preflight["flac_index_bytes_upper"] > 0 and preflight["flac_initial_work_units_upper"] == frames * 33
    assert preflight["decoded_audio_bytes_est"] <= 2_500_000
    for i, want in enumerate([
        "portable basename", "regular file, not a link", "regular file, not a link", "FLAC input exceeds 16 MiB",
        "portable basename", None, "known bounded sample count", "cumulative job input",
    ], 6):
        if want is None:
            large = result(replies[i])
            assert not large["pcm_checked"] and large["decoded_audio_bytes_est"] < 3 * 1024 * 1024
        else:
            reported_error(replies[i], want)
    unique = result(replies[14])
    assert unique["assets"] == 1 and unique["input_read_bytes_est"] >= mono_flac.stat().st_size
    assert unique["flac_index_bytes_upper"] == preflight["flac_index_bytes_upper"]
    reported_error(replies[15], "source range outside recording")
    assert not list(outputs.iterdir())


def audio_checks(assets, outputs):
    flac_16, wav_16 = (render_recipe("mono." + ext) for ext in ["flac", "wav"])
    flac_24, wav_24 = (render_recipe("stereo." + ext, flags=" resample") for ext in ["flac", "wav"])
    as_wave = [{"asset": "mono." + ext, "start_frame": 350, "frame_count": 700} for ext in ["flac", "wav"]]
    as_artifact = [{"asset": "stereo." + ext, "start_frame": 4200, "frame_count": 3171, "delivery": "artifact"}
                   for ext in ["flac", "wav"]]
    analysis = [{"asset": "stereo." + ext, "start_frame": 4900, "frame_count": 1040, "bins": 7, "meters": True}
                for ext in ["flac", "wav"]]
    # An explicitly credited FLAC source survives in the normal reel receipt.
    reel = {"takes": [{"name": "Hit", "end_frame": 9000}],
            "sources": [{"asset": "mono.flac", "license": "tested", "reference": "https://example.invalid/fixture"}]}
    room = [f"mix 48000 4000\nlayer mono.wav 0 1000 0 0 in=0 out=1000\neffect master reverb mono.{ext} 1 0.3 out=1400\n"
            for ext in ["flac", "wav"]]
    jobs = [
        ("nora_eval", {"recipe": flac_16, "channels": 1, "reel": reel}),
        ("nora_eval", {"recipe": wav_16, "channels": 1}),
        ("nora_eval", {"recipe": flac_24, "format": "pcm24"}),
        ("nora_eval", {"recipe": wav_24, "format": "pcm24"}),
        ("nora_preview", as_wave[0]), ("nora_preview", as_wave[1]),
        ("nora_preview", as_artifact[0]), ("nora_preview", as_artifact[1]),
        ("nora_analyze", analysis[0]), ("nora_analyze", analysis[1]),
        ("nora_batch", {"recipes": [flac_24] * 3, "format": "pcm24"}),
        ("nora_sweep", {"recipe": flac_24, "vary": [{"layer": 0, "field": "gain_milli"}],
                       "variants": [[927], [927]], "format": "pcm24"}),
        ("nora_eval", {"recipe": room[0]}), ("nora_eval", {"recipe": room[1]}),
        ("nora_eval", {"recipe": flac_16.replace("mono.flac", "corrupt.flac"), "output": "none.wav"}),
        ("nora_preview", {"asset": "corrupt.flac", "start_frame": 4, "frame_count": 200, "delivery": "artifact"}),
        ("nora_eval", {"recipe": flac_16, "output": "invalid.flac"}),
        ("nora_preview", {"asset": "stereo.flac", "start_frame": 999999, "frame_count": 200}),
        ("nora_preview", {"asset": "stereo.flac", "start_frame": 0, "frame_count": 60000}),
    ]
    replies = transact(assets, outputs, jobs)
    for left, right in [(0, 1), (2, 3), (6, 7), (12, 13)]:
        assert stored_bytes(replies[left], outputs) == stored_bytes(replies[right], outputs)
    assert result(replies[0])["reel"]["sources"] == reel["sources"]
    assert result(replies[4]) == result(replies[5]) and first_pcm(replies[4]) == first_pcm(replies[5])
    assert result(replies[8]) == result(replies[9])
    want_24 = stored_bytes(replies[2], outputs)
    for ix, hits in [(10, 2), (11, 1)]:
        batch = result(replies[ix])
        assert batch["decoded_assets"] == 1 and batch["cache_hits"] == hits, batch
        assert all((outputs / take["artifact"]).read_bytes() == want_24 for take in batch["takes"]), batch
    for index, want in enumerate(["frame data CRC", "frame data CRC", "portable WAV basename",
                                  "outside FLAC frame range", "preview exceeds PCM byte limit"], 14):
        reported_error(replies[index], want)
    assert not (outputs / "none.wav").exists()
    assert len(list(outputs.iterdir())) == 13, list(outputs.iterdir())



def quiet_lpc(path, frames):
    # Legal mono 16-bit, order-12 LPC, frames * 13 predictor work units.
    # Zero coefficients and escaped zero-width residuals keep the fixture tiny.
    order, block = 12, 4096
    streaminfo = native_header(48000, 1, 16, frames)
    encoded = bytearray(streaminfo[:8] + struct.pack(">HH", block, block) + streaminfo[12:])
    subframe = h((31 + order) << 1, 8) + "0" * (16 * order)
    subframe += "0" * (4 + 5 + order) + "000000111100000"
    subframe += "0" * (-len(subframe) % 8)
    subframe = int(subframe, 2).to_bytes(len(subframe) // 8, "big")
    for index, start in enumerate(range(0, frames, block)):
        length = min(frames - start, block)
        number = chr(index).encode("utf-8")
        if length == block:
            header = b"\xff\xf8\xca\x08" + number
        else:
            header = b"\xff\xf8\x7a\x08" + number + struct.pack(">H", length - 1)
        frame = header + crc(header, 8, 7) + subframe
        encoded += frame + crc(frame, 16, 0x8005)
    path.write_bytes(encoded)


def refill_checks(root):
    """Decode late PCM after many encoded refills, without trusting earlier output."""
    assets, outputs = root / "refill-assets", root / "refill-outputs"
    assets.mkdir()
    outputs.mkdir()
    rng = random.Random(8129)
    frames = 90_121
    _, flac = encoded_asset(assets, "long", 48_000, 2, 24,
                            [rng.randrange(-7_500_000, 7_500_000) for _ in range(2 * frames)])
    encoded = flac.read_bytes()
    assert len(encoded) > 6 * 65_536
    (assets / "damaged.flac").write_bytes(encoded[:-1] + bytes([encoded[-1] ^ 1]))
    def preview(asset, first):
        return ("nora_preview", {"asset": asset, "start_frame": first,
                                 "frame_count": 713, "delivery": "artifact"})
    jobs = [preview(name, start) for start in (0, 16_381, 49_151, frames-713)
            for name in ("long.flac", "long.wav")]
    replies = transact(assets, outputs, jobs + [preview("damaged.flac", 0)])
    for i in range(0, 8, 2):
        assert stored_bytes(replies[i], outputs) == stored_bytes(replies[i+1], outputs)
    reported_error(replies[8], "frame data CRC")


def work_budget_checks(root):
    assets, outputs = root / "bounded-assets", root / "bounded-outputs"
    assets.mkdir()
    outputs.mkdir()
    for name in ("work_a.flac", "work_b.flac", "work_c.flac"):
        quiet_lpc(assets / name, 3_600_000)
    quiet_lpc(assets / "too_much.flac", 5_000_000)
    def quiet(name):
        return f"mix 48000 20\nlayer {name} 0 1000 0 0 in=0 out=10\n"
    replies = transact(assets, outputs, [
        ("nora_preflight", {"recipe": quiet("too_much.flac")}),
        ("nora_eval", {"recipe": quiet("too_much.flac")}),
        ("nora_batch", {"recipes": [quiet("work_a.flac"), quiet("work_b.flac"), quiet("work_c.flac")]}),
    ])
    assert result(replies[0])["pcm_checked"] is False
    assert result(replies[1])["statistics"]["peak_pcm"] == 0
    batch = result(replies[2])
    assert sum("artifact" in t for t in batch["takes"]) == 2 and "FLAC decode work limit exceeded" in batch["takes"][2]["error"], batch
    assert len(list(outputs.iterdir())) == 3

def main():
    with tempfile.TemporaryDirectory(prefix="nora-flac-mcp-") as tmp:
        root = Path(tmp)
        assets, outputs = root / "assets", root / "outputs"
        assets.mkdir()
        outputs.mkdir()
        rng = random.Random(8731)
        frames = 15107
        _, mono_flac = encoded_asset(assets, "mono", 48000, 1, 16,
                                     [rng.randrange(-28000, 28000) for _ in range(frames)])
        encoded_asset(assets, "stereo", 44100, 2, 24,
                      [rng.randrange(-4_000_000, 4_000_000) for _ in range(2 * frames)])
        metadata_checks(root, assets, outputs, mono_flac, frames)
        audio_checks(assets, outputs)
        refill_checks(root)
        work_budget_checks(root)
    print("FLAC MCP: scoped discovery, metadata-only admission, bounded PCM windows, exact parity and reel provenance passed")


if __name__ == "__main__":
    main()
