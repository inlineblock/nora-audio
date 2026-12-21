#!/usr/bin/env python3
"""Generated test for proposed scoped Nora pitch mode; no real recordings or tooling required for WAV."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import wave

def wav(path, rate, channels, seconds, render):
    n = int(rate * seconds)
    samples = [render(i,i / rate,c) for i in range(n) for c in range(channels)]
    with wave.open(str(path),"wb") as out:
        out.setparams((channels,2,rate,0,"NONE",""))
        out.writeframes(struct.pack(f"<{len(samples)}h",*samples))

def hz(t,h,level=7000): return round(level*math.sin(math.tau*t*h))

def generate(a):
    wav(a/"WrongLabel-C4.wav",48000,1,1.1,lambda i,t,c:hz(t,523.2511306))
    wav(a/"StereoOpposite.wav",44100,2,1.1,lambda i,t,c:hz(t,440)*(1 if c==0 else -1))
    wav(a/"StereoTakes.wav",44100,2,1.1,lambda i,t,c:hz(t,(440,659.2551138)[c]))
    wav(a/"AlternateRange.wav",48000,1,2.8,lambda i,t,c:hz(t,220 if t<1.40 else 329.6275569))
    wav(a/"StrongHarmonic.wav",24000,1,1.1,lambda i,t,c:hz(t,110,1600)+hz(t,330,5800))
    wav(a/"PianoA0.wav",48000,1,1.1,lambda i,t,c:hz(t,27.5,6300))
    wav(a/"TooHigh.wav",48000,1,1.1,lambda i,t,c:hz(t,4186.009,7000))
    wav(a/"Short.wav",12000,1,.09,lambda i,t,c:hz(t,329.6275569))
    wav(a/"Silence.wav",12000,1,1.1,lambda i,t,c:0)
    wav(a/"DC.wav",12000,1,1.1,lambda i,t,c:2200)
    wav(a/"ChangedPitch.wav",12000,1,1.1,lambda i,t,c:hz(t,219.8 if t<.225 else 349.0))
    rng=random.Random(50417)
    wav(a/"Noise.wav",12000,1,1.1,lambda i,t,c:rng.randrange(-3300,3301))

def hsh(p): return sha256(p.read_bytes()).hexdigest()

def rpc(exe,a,o,cases):
    name="nora_analyze"
    calls=[dict(id=0,jsonrpc="2.0",method="initialize",params={"protocolVersion":"2025-11-25"})]
    for i,args in enumerate(cases,1):
        calls.append(dict(id=i,jsonrpc="2.0",method="tools/call",params={"name":name,"arguments":args}))
    wire="".join(json.dumps(c,separators=(",",":"))+"\n" for c in calls)
    res=subprocess.run([str(exe),"mcp","--assets",str(a),"--outputs",str(o)],text=True,
        input=wire,capture_output=True,check=True,timeout=60)
    replies=[json.loads(l) for l in res.stdout.splitlines()]
    # Multiple render workers may legitimately return independent IDs out of order.
    by_id={x["id"]:x for x in replies}
    assert len(replies)==len(by_id)==len(cases)+1
    assert sorted(by_id)==list(range(len(cases)+1))
    return [by_id[i]["result"] for i in range(1,len(cases)+1)]

def test(exe,a,o,ffmpeg):
    cases=[
        {"asset":"WrongLabel-C4.wav","pitch":{"declared_midi":60}},
        {"asset":"WrongLabel-C4.wav","pitch":{"declared_midi":72}},
        {"asset":"StereoOpposite.wav","pitch":{"channel":0}},
        {"asset":"StereoOpposite.wav","pitch":{"channel":1}},
        {"asset":"StereoTakes.wav","pitch":{"channel":0}},
        {"asset":"StereoTakes.wav","pitch":{"channel":1}},
        {"asset":"AlternateRange.wav","pitch":{}},
        {"asset":"AlternateRange.wav","pitch":{},"start_frame":67200,"frame_count":60000},
        {"asset":"StrongHarmonic.wav","pitch":{}},
        *({"asset":n+".wav","pitch":{}} for n in ("Short","Silence","DC","ChangedPitch","Noise")),
        {"asset":"Noise.wav","pitch":{"kind":"unpitched"}},
        {"asset":"WrongLabel-C4.wav","bins":3,"rail_limit":2},
        {"asset":"StereoTakes.wav","pitch":{"channel":2}},
        {"asset":"WrongLabel-C4.wav","pitch":{"channel":1}},
        {"asset":"WrongLabel-C4.wav","pitch":{"declared_midi":128}},
        {"asset":"AlternateRange.wav","pitch":{},"start_frame":0,"frame_count":67201},
        {"asset":"AlternateRange.wav","pitch":{},"start_frame":134399,"frame_count":2},
        {"asset":"AlternateRange.wav","pitch":{},"bins":4},
        {"asset":"../Outside.wav","pitch":{}},
        {"asset":"Link.wav","pitch":{"kind":"unpitched"}},
    ]
    (a/"Link.wav").symlink_to(a.parent/"Outside.wav")
    flacs=[]
    if ffmpeg:
        subprocess.run([ffmpeg,"-v","error","-y","-i",str(a/"AlternateRange.wav"),
             "-sample_fmt","s32",str(a/"Long.flac")],check=True,timeout=30)
        p=a/"Long.flac"
        content=p.read_bytes()
        assert len(content)>8000
        (a/"Long-BadCRC.flac").write_bytes(content[:-1]+bytes([content[-1]^1]))
        flacs=[{"asset":n,"pitch":{},"start_frame":0,"frame_count":48000}
                for n in ("Long.flac","Long-BadCRC.flac")]
    snapshot={p.name:hsh(p) for p in a.iterdir() if not p.is_symlink()}
    replies=rpc(exe,a,o,[*cases,*flacs])
    assert {p.name:hsh(p) for p in a.iterdir() if not p.is_symlink()}==snapshot
    assert not list(o.iterdir())
    for i,want,hz_w in [(0,72,523.25),(1,72,523.25),(2,69,440),(3,69,440),
            (4,69,440),(5,76,659.25),(6,57,220),(7,64,329.63),(8,45,110)]:
        got=replies[i]["structuredContent"]["pitch"]
        assert got["status"]=="measured" and got["nearest_midi"]==want,got
        assert abs(1200*math.log2(got["hz"]/hz_w))<15,got
    wrong, corrected=(replies[i]["structuredContent"]["pitch"] for i in (0,1))
    assert wrong["comparison"]=="octave_mismatch" and corrected["comparison"]=="within_tolerance"
    # A declaration is for comparison, not a hint to the estimator.
    assert wrong["hz"]==corrected["hz"] and wrong["nearest_midi"]==corrected["nearest_midi"]
    for i in range(9,14):
        assert replies[i]["structuredContent"]["pitch"]["status"]=="ambiguous",replies[i]
    unpitched=replies[14]["structuredContent"]["pitch"]
    assert unpitched["status"]=="exempt_unpitched" and "nearest_midi" not in unpitched,unpitched
    assert "waveform" in replies[15]["structuredContent"] and "pitch" not in replies[15]["structuredContent"]
    for i in range(16,24): assert replies[i]["isError"],replies[i]
    wide=rpc(exe,a,o,[{"asset":"PianoA0.wav","pitch":{}},{"asset":"TooHigh.wav","pitch":{}}])
    assert wide[0]["structuredContent"]["pitch"]["nearest_midi"]==21,wide[0]
    assert wide[1]["structuredContent"]["pitch"]["status"]=="ambiguous",wide[1]
    if flacs:
        assert replies[24]["structuredContent"]["pitch"]["nearest_midi"]==57
        assert replies[25]["isError"] and "CRC" in str(replies[25]),replies[25]
    print(json.dumps({"verified_native_pitch_mode":True,"cases":len(replies)+len(wide),"did_full_flac_CRC_witness":bool(flacs)}))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--nora",type=Path)
    p.add_argument("--ffmpeg")
    a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-sample-pitch-proof-") as d:
        w=Path(d);assets=w/"assets";outputs=w/"outputs"
        assets.mkdir();outputs.mkdir()
        generate(assets)
        (w/"Outside.wav").write_bytes((assets/"WrongLabel-C4.wav").read_bytes())
        if not a.nora:
            print(json.dumps({"synthetic_fixture_generation_only":True,
                 "native_pitch_feature_verified":False,"wav_fixtures":{p.name:hsh(p) for p in sorted(assets.iterdir())}},indent=2))
        else:
            test(a.nora.resolve(),assets,outputs,a.ffmpeg)
if __name__=="__main__": main()
