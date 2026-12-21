#!/usr/bin/env python3
"""Generate Paper Steps from original mathematical sounds, no sample library."""
import argparse
import math
from pathlib import Path
import struct
import wave

RATE = 48000
TAKE_FRAMES = 24000
LOOP_FRAMES = 192000
NAMES = ("paper-kick.wav", "paper-tick.wav", "paper-chord.wav", "paper-sub.wav")

def synth(path, frames, f):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, frames, "NONE", "not compressed"))
        signal = [round(max(-1, min(1, f(i, i / RATE))) * 32700) for i in range(frames)]
        out.writeframes(struct.pack("<" + "h" * frames, *signal))

def tone(dst):
    tau = math.tau
    rng = 71
    earlier = 0.
    def tick(i, t):
        nonlocal rng, earlier
        rng = (1664525 * rng + 1013904223) & 0xffffffff
        current = rng / 2147483648 - 1
        high = (current - earlier) * .23
        earlier = current
        return (high + .06 * math.sin(tau * 3197 * t)) * math.exp(-54 * t) * min(1., i / 25)
    synth(dst / NAMES[0], 7680, lambda i, t: .63 * math.sin(tau * (49*t + 1.55 * (1-math.exp(-40*t)))) * math.exp(-25*t) * min(1., i/28))
    synth(dst / NAMES[1], 3840, tick)
    synth(dst / NAMES[2], 12000, lambda i, t: (sum(math.sin(tau*f*t) for f in (220,261.6256,329.6276,392))*.09 +
          math.sin(tau*659.2552*t)*.035) * math.exp(-10*t)*min(1.,i/260))
    synth(dst / NAMES[3], 10560, lambda i, t: .35 * (math.sin(tau*55*t)+.12*math.sin(tau*165*t))*math.exp(-10*t)*min(1.,i/180))

def recipe(take=None):
    # Change gain and pan on layer 2, and start frame on layer 3.
    gain, pan, start = (430, -165, 7350) if take is None else take
    if take is not None:
        return f"""mix 48000 {TAKE_FRAMES}
cue beat 0
bus Pulse master
bus Color master
effect Pulse highpass 22 .707
effect Color lowpass 9200 .707
layer paper-kick.wav 0 900 0 48:128 bus=Pulse
layer paper-tick.wav 5300 480 400 35:90 bus=Pulse
layer paper-chord.wav 480 {gain} {pan} 150:420 bus=Color
layer paper-sub.wav {start} 590 0 240:510 bus=Pulse
layer paper-tick.wav 17330 420 -380 35:90 bus=Pulse
"""
    rows = ["mix 48000 "+str(LOOP_FRAMES),"bus Pulse master","bus Color master","effect Pulse highpass 22 .707","effect Color lowpass 9200 .707"]
    for bar in range(4):
        b=48000*bar
        rows.append(f"cue bar{bar+1} {b}")
        for i in (0,23100):
            rows.append(f"layer paper-kick.wav {b+i} 915 0 48:128 bus=Pulse")
        for i,p in ((5760,-420),(17480,390),(29120,-300),(39280,430)):
            rows.append(f"layer paper-tick.wav {b+i} 473 {p} 35:90 bus=Pulse")
        for i in (840,24850):
            rows.append(f"layer paper-chord.wav {b+i} {430+(bar%2)*52} {-150+bar*95} 150:420 bus=Color")
        for i in (2050,24430,35250):
            rows.append(f"layer paper-sub.wav {b+i} 613 0 240:510 bus=Pulse")
    return "\n".join(rows)+"\n"

def create(dst):
    dst.mkdir(parents=True, exist_ok=True)
    if any((dst / n).exists() for n in (*NAMES, "Paper-Steps.nora")):
        raise FileExistsError("Choose an empty destination; no file is overwritten.")
    tone(dst)
    (dst / "Paper-Steps.nora").write_text(recipe(), encoding="utf-8")
    return dst

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path, help="a fresh output directory")
    args=p.parse_args()
    print(create(args.output))
