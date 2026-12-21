#!/usr/bin/env python3
"""Make synthetic Nora demo and integration fixtures using only Python 3 stdlib.

Generated audio and note patterns are dedicated to the public domain under
CC0-1.0. No recordings, transcriptions, network access or external codec.
"""
import argparse
import hashlib
from pathlib import Path
import struct
import wave

RATE = 48000
BLOCK = 128
HIT = "Click-A.flac"
KICK = "Pulse.flac"
SNARE = "BrushLike.flac"
HAT_B = "Click-B.flac"
TONE = "Tone.wav"
ORIGIN = "Nora synthetic fixture generator"
RIGHTS = "CC0-1.0 " + ORIGIN
SCORE_NAME = "Clock-Study.nora"
DRUM_NAMES = (HIT, HAT_B, KICK, SNARE)


def create(path, body):
    with path.open("xb") as handle:
        handle.write(body)


def put_text(root, name, body):
    create(root / name, body.encode("ascii"))


def _crc_table(bits, poly):
    mask = (1 << bits) - 1
    values = []
    for byte in range(256):
        value = byte << (bits - 8)
        for _ in range(8):
            value = ((value << 1) ^ (poly if value & (1 << (bits - 1)) else 0)) & mask
        values.append(value)
    return values


_C8 = _crc_table(8, 0x07)
_C16 = _crc_table(16, 0x8005)


def mono16_flac(path, samples):
    """Tiny verbatim-frame encoder for this fixed 48kHz synthetic fixture."""
    assert len(samples) and len(samples) % BLOCK == 0 and len(samples) // BLOCK < 128
    payload = struct.pack("<" + str(len(samples)) + "h", *samples)
    # STREAMINFO lists exact min/max block, frame size, format, count and
    # optional PCM MD5. Independent framed codec tests exercise compression.
    frame_bytes = BLOCK * 2 + 10
    flags = (RATE << 44) | (15 << 36) | len(samples)
    info = (struct.pack(">HH", BLOCK, BLOCK) + 2 * frame_bytes.to_bytes(3, "big")
            + struct.pack(">Q", flags) + hashlib.md5(payload, usedforsecurity=False).digest())
    result = bytearray(b"fLaC\x80\x00\x00\x22" + info)
    for number in range(len(samples) // BLOCK):
        head = bytes((0xFF, 0xF8, 0x6A, 0x08, number, BLOCK - 1))
        c8 = 0
        for byte in head:
            c8 = _C8[c8 ^ byte]
        start = number * BLOCK
        frame = head + bytes((c8, 0x02)) + struct.pack(f">{BLOCK}h", *samples[start:start + BLOCK])
        c16 = 0
        for byte in frame:
            c16 = ((c16 << 8) & 0xFFFF) ^ _C16[(c16 >> 8) ^ byte]
        result.extend(frame)
        result.extend(struct.pack(">H", c16))
    create(path, result)


def triangle(i, width):
    n = i % width
    return 2 * min(n, width - n) - width // 2


def drum(name):
    lengths = {HIT:3072, HAT_B:2816, KICK:7168, SNARE:5120}
    seeds = {HIT:19, HAT_B:991, KICK:17, SNARE:531}
    frames = lengths[name]
    state = seeds[name]
    out = []
    for i in range(frames):
        state = (1664525 * state + 1013904223) & 0xFFFFFFFF
        noise = ((state >> 18) & 4095) - 2048
        if name == KICK:
            source = 22 * triangle(i, 622) + noise // 9
        elif name == SNARE:
            source = 2 * noise + 14 * triangle(i, 129)
        else:
            source = 2 * noise + 37 * triangle(i, 31 if name == HIT else 37)
        attack = min(i, 16)
        decay = frames - i
        out.append(source * attack * decay * decay // (16 * frames * frames))
    return out


def write_hit(root):
    mono16_flac(root / HIT, drum(HIT))
    return f"oneshot {HIT} {RIGHTS}"


def write_kit(root):
    for n in DRUM_NAMES:
        mono16_flac(root / n, drum(n))
    put_text(root, "Kit.nori", (
        "instrument 1 dynamics=recorded\n"
        f"zone 36 36 36 1 127 {KICK}\n"
        f"zone 38 38 38 1 127 {SNARE}\n"
        f"zone 42 42 42 1 127 {HIT} choke=1\n"
        f"zone 42 42 42 1 127 {HAT_B} choke=1\n"
    ))


def tone(root):
    frames = 12800
    samples = []
    for i in range(frames):
        # Integer phase, 440 Hz A4. Fade in and out without libm.
        phase = (440 * i) % RATE
        shape = triangle(phase, RATE)
        attack = min(256, i)
        tail = frames - i
        samples.append(shape * attack * tail // (4 * 256 * frames))
    with (root / TONE).open("xb") as handle, wave.open(handle, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", ""))
        wav.writeframes(struct.pack("<" + str(frames) + "h", *samples))
    put_text(root, "Tone.nori", f"instrument 1\nzone 57 81 69 1 127 {TONE} release=500\n")


def pattern(ppq, events):
    return f"pattern 1 {ppq}\n" + "".join("note %d %d %d %d\n" % e
                                         for e in sorted(events, key=lambda v: v[0]))


def patterns():
    # Values generated from small, distinct modular phrases; not any existing
    # score or derived performance. Keep simultaneous events and PPQ/V dynamics.
    return {
        "Steps.norn": pattern(480, [((i * 137 + i % 5 * 11) % 1833,
                                    (36, 42, 38, 42, 42)[i % 5],
                                    63 + (17 * i) % 54, 73 + (i * 53) % 233) for i in range(13)]),
        "Needle.norn": pattern(1000, [(i * 360 + i % 3 * 31,
                                      (69, 62, 74, 66, 71, 64, 77, 72)[i],
                                      60 + (11 * i) % 44, 200 + (47 * i) % 320) for i in range(8)]),
        "Pickup.norn": pattern(960, [(0, 42, 64, 149), (183, 42, 51, 183)]),
    }


def score_text():
    lead = [
        "mix 48000 888000", "clock 480", "tempo 0 96", "tempo 6500 521831us",
        "tempo 10417 91.125", "bus tone master", "effect tone highpass 105 0.707",
        "effect tone gain 0:670", "effect master gain 0:800",
        "instrument tone Tone.nori", "instrument drums Kit.nori",
    ]
    for bar in range(7):
        lead.append(f"pattern drums Steps.norn tick={bar*1920}")
    for at in (1473, 6237, 11681):
        lead.append(f"pattern drums Pickup.norn tick={at}")
    for bar in range(8):
        lead.append(f"pattern tone Needle.norn tick={bar*1680} bus=tone")
    lead += ["cue Resolve tick=13440", f"layer {KICK} @Resolve 850 0 0 resample"]
    return "\n".join(lead) + "\n"


def score_files(root):
    write_kit(root)
    tone(root)
    for name, src in patterns().items():
        put_text(root, name, src)
    put_text(root, SCORE_NAME, score_text())


def rights_rows():
    return [f"oneshot {n} {RIGHTS}" for n in DRUM_NAMES]


def example_pack(root):
    write_kit(root)
    put_text(root, "Steps.norn", patterns()["Steps.norn"])
    put_text(root, "Trim.nore", "effect 1\ngain 0:760\n")
    score = "mix 48000 480000\ninstrument kit Kit.nori\neffect master preset Trim.nore\n"
    for j in range(4):
        score += f"pattern kit Steps.norn {j*120000} 96\n"
    put_text(root, "Demo.nora", score)
    put_text(root, "Pack.txt", "\n".join(["pack 1 Click-Study 1.0.0", "instrument Kit.nori",
                "pattern Steps.norn", "rack Trim.nore", "song Demo.nora", *rights_rows()]) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path, help="fresh or empty output directory")
    p.add_argument("--score", action="store_true", help="generate the mixed-tempo score fixture instead")
    a = p.parse_args()
    a.destination.mkdir(parents=True, exist_ok=True)
    if any(a.destination.iterdir()):
        p.error("please use an empty output directory")
    (score_files if a.score else example_pack)(a.destination)


if __name__ == "__main__":
    main()

