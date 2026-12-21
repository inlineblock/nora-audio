#!/usr/bin/env python3
"""Synthetic decoder regression; FFmpeg is a fixture encoder, not part of Nora."""
import hashlib
import json
import math
import os
import random
import struct
import subprocess
import tempfile
from pathlib import Path

NORA = Path(os.environ["NORA"]).resolve()
FFMPEG = os.getenv("FFMPEG", "ffmpeg")


def cli(cwd, *args, failure=None):
    result = subprocess.run([NORA, *args], cwd=cwd, capture_output=True, text=True, timeout=5)
    if failure:
        assert result.returncode == 1 and failure in result.stderr, (
            args, result.returncode, result.stdout, result.stderr,
        )
        return
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    return json.loads(result.stdout)


def wave_file(path, rate, channels, bits, samples):
    bps = bits // 8
    raw = b"".join(n.to_bytes(bps, byteorder="little", signed=True) for n in samples)
    wav = struct.pack("<HHIIHH", 1, channels, rate, rate * channels * bps, channels * bps, bits)
    payload = b"WAVEfmt " + struct.pack("<I", len(wav)) + wav + b"data" + struct.pack("<I", len(raw)) + raw
    if len(raw) % 2:
        payload += b"\0"
    path.write_bytes(b"RIFF" + struct.pack("<I", len(payload)) + payload)


def render(cwd, name, asset, frames, rate, channels, bits, in_frame=0):
    return render_range(cwd, name, asset, frames, rate, channels, bits, in_frame, frames)


def render_range(cwd, name, asset, frames, rate, channels, bits, in_frame, out_frame):
    recipe = cwd / (name + ".nora")
    out = cwd / (name + ".wav")
    recipe.write_text(f"mix {rate} {frames}\nlayer {asset} 0 1000 0 0 in={in_frame} out={out_frame}\n")
    cli(cwd, "eval", recipe.name, "--out", out.name, "--format", f"pcm{bits}", "--channels", str(channels))
    return out.read_bytes()


def crc(data, width, polynomial):
    v = 0
    for b in data:
        v ^= b << (width - 8)
        for _ in range(8):
            v = ((v << 1) ^ (polynomial if v & (1 << (width - 1)) else 0)) & ((1 << width) - 1)
    return struct.pack(">B" if width == 8 else ">H", v)


def native_header(rate, ch, nbits, count):
    flags = (rate << 44) | ((ch - 1) << 41) | ((nbits - 1) << 36) | count
    return b"fLaC\x80\0\0\x22" + struct.pack(">HH", 16, 16) + b"\0" * 6 + struct.pack(">Q", flags) + b"\0" * 16


def varframe(number, block, bits, parts, assign):
    assert number < 128 and block < 256
    depth = {16: 8, 24: 12}[bits]
    header = bytes([0xff, 0xf9, 0x6a, (assign << 4) | depth, number, block - 1])
    capture = ''.join(parts)
    capture += '0' * (-len(capture) % 8)
    payload = int(capture, 2).to_bytes(len(capture) // 8, "big")
    frame = header + crc(header, 8, 7) + payload
    return frame + crc(frame, 16, 0x8005)


def h(i, w):
    return f"{i & ((1 << w) - 1):0{w}b}"


def varied_fixtures(cwd):
    reports = []
    rng = random.Random(27)
    for rate, ch, bits, nframes, level, flavor in [
        (48000, 1, 16, 12385, 8, "silence+tone"),
        (44100, 2, 16, 12379, 5, "correlated"),
        (96000, 2, 24, 12289, 12, "noise"),
        (32000, 1, 24, 12001, 0, "ramp"),
        (47999, 2, 24, 9771, 8, "correlated"),
        (8000, 1, 16, 1, 5, "ramp"),
        (48000, 2, 24, 12289, 8, "opposed"),
        (48000, 1, 16, 13117, 8, "lsbs"),
        (48000, 1, 24, 1000021, 5, "long"),
    ]:
        code = f"p_{rate}_{ch}_{bits}_{flavor.replace('+', '')}"
        half = 1 << (bits - 1)
        samples = []
        for i in range(nframes):
            a = int((half - 2) * .36 * (math.sin(i * .041) + .55 * math.cos(i * .0973)))
            b = a + i % 5 - 2
            if flavor == "silence+tone" and i < 8192:
                a = b = 0
            elif flavor == "noise":
                a, b = rng.randrange(-half, half), rng.randrange(-half, half)
            elif flavor == "ramp":
                a = -half if i == 0 else ((i * 1024) % (2 * half)) - half
            elif flavor == "opposed":
                a, b = half - 1 if i % 2 else -half, -half if i % 2 else half - 1
            elif flavor == "lsbs":
                a = ((i // 11) % 256 - 128) << 7
            samples.extend((a, b) if ch == 2 else (a,))
        source = cwd / (code + ".wav")
        encoded = cwd / (code + ".flac")
        wave_file(source, rate, ch, bits, samples)
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", source, "-c:a", "flac",
                        "-compression_level", str(level), encoded], check=True, timeout=15)
        stats = cli(cwd, "inspect", encoded.name)
        assert (stats["frames"], stats["rate"], stats["channels"]) == (nframes, rate, ch), stats
        stock = render(cwd, code + "-stock", source.name, nframes, rate, ch, bits)
        candidate = render(cwd, code + "-candidate", encoded.name, nframes, rate, ch, bits)
        assert stock == candidate, code
        if nframes > 9000:
            left, right = 1003, 8105
            reference = render_range(cwd, code + "-crop-w", source.name, right - left, rate, ch, bits, left, right)
            converted = render_range(cwd, code + "-crop-f", encoded.name, right - left, rate, ch, bits, left, right)
            assert reference == converted, code
            for tag, asset in [("wave", source.name), ("flac", encoded.name)]:
                recipe = cwd / (code + f"-mix-{tag}.nora")
                recipe.write_text(f"mix 44100 12000\nbus ambience master\neffect ambience gain 0:400 400:1000\n"
                                  f"layer {asset} 523 711 -313 301:122 in={left} out={right} bus=ambience resample\n")
                cli(cwd, "eval", recipe.name, "--out", f"{code}-mix-{tag}.wav", "--format", "pcm24")
            assert (cwd / (code + "-mix-wave.wav")).read_bytes() == (cwd / (code + "-mix-flac.wav")).read_bytes(), code
        reports.append((code, source.stat().st_size, encoded.stat().st_size, hashlib.sha256(stock).hexdigest()))
    return reports


def authored_fixtures(cwd):
    # Handwritten variable-block frames independent of FFmpeg encoder defaults:
    # 24-bit decorrelation and Rice-escape, then a valid short final frame.
    for bits in [16, 24]:
        for assign in [8, 9, 10]:
            level, opposite = (19, -33) if bits == 16 else (1_478_337, -3_486_724)
            a = level if assign == 8 else (level - opposite if assign == 9 else (level + opposite) // 2)
            b = opposite if assign == 9 else level - opposite
            right_width = bits + int(assign != 9)
            # Fixed predictor order 0, one escaped partition, then constant.
            width = 7 if bits == 16 else 24
            fixed = "00010000" + "00" + "0000" + "1111" + h(width, 5)
            frames = []
            for before, block in [(0, 16), (16, 5)]:
                first = fixed + h(a, width) * block
                wasted = int(b % 2 == 0)
                second = h(wasted, 8) + ("1" if wasted else "") + h(b >> wasted, right_width - wasted)
                frames.append(varframe(before, block, bits, [first, second], assign))
            asset = f"assigned_{bits}_{assign}.flac"
            reference = f"assigned_{bits}_{assign}.wav"
            expected = [level, opposite] * 21
            (cwd / asset).write_bytes(native_header(48000, 2, bits, 21) + b"".join(frames))
            wave_file(cwd / reference, 48000, 2, bits, expected)
            assert render(cwd, "v" + asset, asset, 21, 48000, 2, bits) == render(
                cwd, "w" + asset, reference, 21, 48000, 2, bits), asset
            oracle = subprocess.run(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", cwd / asset,
                 "-f", f"s{bits}le", "-c:a", f"pcm_s{bits}le", "pipe:1"], capture_output=True, timeout=5, check=True)
            assert oracle.stdout == b"".join(x.to_bytes(bits // 8, "little", signed=True) for x in expected), asset


def invalid_fixtures(cwd):
    source = (cwd / "assigned_16_8.flac").read_bytes()

    def reject(name, data, want, streamed=None):
        f = cwd / f"{name}.flac"
        f.write_bytes(data)
        cli(cwd, "inspect", f.name, failure=want)
        recipe = cwd / f"{name}.nora"
        clip = " out=21" if streamed else ""
        recipe.write_text(f"mix 48000 32\nlayer {f.name} 0 1000 0 0{clip}\n")
        cli(cwd, "eval", recipe.name, "--out", f"{name}.wav", failure=streamed or want)
        assert not (cwd / f"{name}.wav").exists()

    reject("junk", b"Not audio", "expected native FLAC or WAV")
    reject("ogg", b"OggS" + bytes(64), "Ogg is not supported")
    reject("truncated", source[:-1], "invalid or truncated FLAC audio frame")
    reject("tail", source + b"\0", "trailing bytes")
    reject("bad_frame_crc", source[:-1] + bytes([source[-1] ^ 1]), "frame data CRC")
    off = 42 + 6
    reject("bad_header_crc", source[:off] + bytes([source[off] ^ 1]) + source[off + 1:], "frame header CRC")
    reject("undetermined", native_header(48000, 2, 16, 0) + source[42:], "known bounded sample count")
    # Inspect checks the full-decode bound. A short valid mix window makes
    # eval prove source frame authentication, not just on-screen duration.
    reject("enormous", native_header(48000, 2, 24, 6000000) + source[42:],
           "resident limit", streamed="invalid FLAC metadata or frame header")
    reject("unsupported", native_header(48000, 2, 32, 21) + source[42:], "mono/stereo 16/24-bit")
    reject("partial_metadata", b"fLaC\0" + source[5:42], "invalid FLAC metadata")
    oversize = cwd / "beyond.flac"
    with oversize.open("wb") as f:
        f.write(source)
        f.truncate(16 * 1024 * 1024 + 1)
    cli(cwd, "inspect", oversize.name, failure="container byte limit")
    fifo = cwd / "nonregular.flac"
    os.mkfifo(fifo)
    cli(cwd, "inspect", fifo.name, failure="expected a regular audio input")
    # CLI permits regular-file aliases. Its writerless FIFO check must still
    # apply to the opened descriptor when the input name is itself a link.
    fifo_alias = cwd / "fifo-alias.flac"
    fifo_alias.symlink_to(fifo.name)
    cli(cwd, "inspect", fifo_alias.name, failure="expected a regular audio input")
    regular_alias = cwd / "regular-alias.flac"
    regular_alias.symlink_to("assigned_16_8.flac")
    assert cli(cwd, "inspect", regular_alias.name)["frames"] == 21
    assets, outputs = cwd / "assets", cwd / "outputs"
    assets.mkdir()
    outputs.mkdir()
    os.mkfifo(assets / "writerless.wav")
    (assets / "link.wav").symlink_to(regular_alias)
    requests = [
        {"jsonrpc": "2.0", "method": "initialize", "id": 0, "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "nora-test", "version": "1"},
        }},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    requests += [
        {"jsonrpc": "2.0", "method": "tools/call", "id": i,
         "params": {"name": "nora_inspect", "arguments": {"asset": name}}}
        for i, name in enumerate(["writerless.wav", "link.wav"], 1)
    ]
    result = subprocess.run(
        [NORA, "mcp", "--assets", assets, "--outputs", outputs], cwd=cwd,
        input="".join(json.dumps(call) + "\n" for call in requests), capture_output=True,
        text=True, timeout=5, check=True,
    )
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(responses) == 3 and responses[0]["result"]["serverInfo"]["name"] == "nora", responses
    assert all(
        item["result"]["isError"] and "regular file, not a link" in str(item["result"])
        for item in responses[1:]
    ), responses
    assert not list(outputs.iterdir()), responses


def main():
    with tempfile.TemporaryDirectory(prefix="nora-flac-tests-") as tmp:
        cwd = Path(tmp)
        for row in varied_fixtures(cwd):
            print(*row)
        authored_fixtures(cwd)
        invalid_fixtures(cwd)
    print("FLAC parity, scope, CRC and resource bounds passed")


if __name__ == "__main__":
    main()
