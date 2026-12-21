#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_sample_sustain.py"""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave
from test_mcp_flac import transact, result, reported_error, stored_bytes

NORA = Path(os.environ["NORA"]).resolve()


def round_ratio(n, d):
    return (1 if n >= 0 else -1) * ((abs(n) + d // 2) // d)


def synth_reference(data, length, onset, hold, release, begin, end, blend):
    # Independent virtual-source oracle; the export is stereo PCM16.
    scale = 1 << 20
    divisor = max(blend - 1, 1)
    out = []
    for absolute in range(length):
        t = absolute - onset
        if not (0 <= t < hold + release):
            out.extend([0, 0])
            continue
        index = t if t < end else begin + blend + (t - end) % (end - begin - blend)
        alpha = max(0, index - (end - blend)) if blend else 0
        sample = data[index]
        if alpha:
            partner = data[begin + index - (end - blend)]
            sample = round_ratio((sample * (divisor - alpha) + partner * alpha) * scale, divisor)
        else:
            sample *= scale
        if t >= hold:
            sample = round_ratio(sample * (hold + release - t - 1), release)
        value = round_ratio(sample, scale)
        out.extend([value, value])
    return struct.pack("<" + "h" * len(out), *out)


def run(folder):
    assets = folder / "assets"
    out = folder / "out"
    assets.mkdir()
    out.mkdir()
    values = [((i * 1753 + i // 7 * 2221) % 24001) - 12000 for i in range(42000)]
    with wave.open(str(assets / "source.wav"), "wb") as w:
        w.setparams((1,2,48000,0,"NONE","not compressed"))
        w.writeframes(struct.pack("<" + "h" * len(values), *values))
    begin, end, blend = 12929, 13532, 41
    for filename, spec in [
        ("held.nori", f"loop={begin}:{end}:{blend} release=982"),
        ("default.nori", f"loop={begin}:{end} release=551"),
        ("choke.nori", f"loop={begin}:{end}:{blend} release=982 choke=1"),
        ("cut.nori", f"loop={begin}:{end}:0 release=0"),
        ("outside.nori", f"loop={begin}:45000:{blend} release=982"),
        ("bad.nori", f"loop={begin}:{end}:1 release=982"),
    ]:
        (assets / filename).write_text(f"instrument 1 dynamics=recorded\nzone 52 64 57 1 127 source.wav {spec}\n")

    def recipe(inst, duration, *, onset=31, key=57, rate=48000, length=30000):
        return f"mix {rate} {length}\ninstrument held {inst}\nnote held {onset} {key} 110 duration={duration}\n"
    flat = recipe("held.nori", 25013)
    short = recipe("held.nori", 1204)
    plain = recipe("cut.nori", 25013)
    default = recipe("default.nori", 25013)
    pitched = recipe("held.nori", 23911, onset=999, key=64, rate=44100)
    choked = "mix 48000 30000\ninstrument held choke.nori\nnote held 31 57 110 duration=25013 pan=-1000\nnote held 7001 57 110 duration=1100 pan=1000\n"
    tail = recipe("held.nori", 29810)
    arguments = [("nora_eval", {"recipe":x}) for x in (flat,short,plain,default,choked,tail)]
    further = [
        ("nora_preflight", {"recipe":flat}),
        ("nora_preflight", {"recipe":recipe("outside.nori",25013)}),
        ("nora_preflight", {"recipe":recipe("bad.nori",25013)}),
        ("nora_inspect", {"asset":"held.nori"}),
        ("nora_eval", {"recipe":pitched,"format":"pcm24"}),
        ("nora_batch", {"recipes":[pitched,pitched],"format":"pcm24"}),
    ]
    replies = transact(assets, out, arguments + further)
    for i, hold, rel, fade in [(0,25013,982,blend),(1,1204,982,blend),
                              (2,25013,0,0),(3,25013,551,64),(5,29810,159,blend)]:
        want = synth_reference(values,30000,31,hold,rel,begin,end,fade)
        raw = stored_bytes(replies[i],out)
        assert raw[44:] == want,(i,len(raw),len(want))
    choke = stored_bytes(replies[4],out)[44:]
    left = synth_reference(values,30000,31,7001-31,145,begin,end,blend)
    right = synth_reference(values,30000,7001,1100,982,begin,end,blend)
    for at in range(0,len(choke),4):
        assert choke[at:at+4] == left[at:at+2] + right[at+2:at+4],at
    assert not result(replies[6])["pcm_checked"]
    reported_error(replies[7],"sustain loop outside recording")
    reported_error(replies[8],"loop crossfade must be 0 or 2..half the loop")
    loops = result(replies[9])["zones"][0]["loops"]
    assert loops==[dict(take=0,start=begin,end=end,crossfade=blend,release=982)],loops
    mcp = stored_bytes(replies[10],out)
    copies = result(replies[11])
    assert all((out / item["artifact"]).read_bytes() == mcp for item in copies["takes"]),copies
    (assets/"pitched.nora").write_text(pitched)
    dense = assets/"dense.wav"
    subprocess.run([NORA,"eval","pitched.nora","--out",dense,"--format","pcm24"],
                   cwd=assets, check=True,capture_output=True)
    assert dense.read_bytes()==mcp
    print("sample sustain exact phase, release, short gate, loop/default/zero crossfade, choke, more-than-one chunk, pitch and dense vs MCP parity passed")


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="nora-sample-sustain-") as tmp:
        run(Path(tmp))

