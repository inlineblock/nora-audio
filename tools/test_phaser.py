#!/usr/bin/env python3
"""Generated-only native phaser regression with independently pinned pre-effect stock."""
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

def h(data): return sha256(data).hexdigest()

def pcm24(path,rate,blocks):
    with wave.open(str(path),"wb") as f:
        f.setparams((1,3,rate,0,"NONE",""))
        f.writeframes(b"".join(round(max(-1,min(.9999999,x))*(1<<23)).to_bytes(3,"little",signed=True)
                              for x in blocks))

def audio(blob):
    assert blob[:4]==b"RIFF" and blob[8:12]==b"WAVE"
    at=12; header=data=None
    while at+8<=len(blob):
        kind=blob[at:at+4]; size=int.from_bytes(blob[at+4:at+8],"little")
        raw=blob[at+8:at+8+size]
        if kind==b"fmt ": header=raw[:16]
        if kind==b"data": data=raw
        at+=8+size+(size&1)
    assert header and data
    enc,channels,rate,_,_,bits=struct.unpack("<HHIIHH",header)
    assert enc in (1,3) and channels==2 and bits==(32 if enc==3 else 24)
    if enc==3: vals=[x[0] for x in struct.iter_unpack("<f",data)]
    else: vals=[int.from_bytes(data[i:i+3],"little",signed=True)/(1<<23)
                for i in range(0,len(data),3)]
    return rate,list(zip(vals[::2],vals[1::2]))

def peak_diff(one,two):
    assert len(one)==len(two)
    return max(max(abs(a-c),abs(b-d)) for (a,b),(c,d) in zip(one,two))

def interpolate(points,t,p):
    while p+1<len(points) and t>=points[p+1][0]: p+=1
    f,v=points[p]
    return (v if p+1==len(points) else v+(points[p+1][1]-v)*(t-f)/(points[p+1][0]-f)),p

def oracle(rows, rate, lo,hi,clock,wet,spread,points=None):
    # First-order all-pass recursion derived from H=(a+z^-1)/(1+a*z^-1).
    # This uses an analytic phase evaluated from frame index, independent of
    # the implementation's recurrent stereo oscillator and 128-frame reset.
    warped=lambda f: math.tan(math.pi*f/rate)
    coef=lambda f:(warped(f)-1)/(warped(f)+1)
    a,b=coef(lo),coef(hi)
    state=([0.0]*4,[0.0]*4); p=0; out=[]
    for i,row in enumerate(rows):
        phase=math.tau*((i*clock)%(rate*1000))/(rate*1000)
        if points: cv,p=interpolate(points,i,p)
        else: cv=1000
        w=wet*cv*1e-6; pair=[]
        for ch,x in enumerate(row):
            k=a+(b-a)*(1+math.sin(phase+math.tau*spread*ch/360))*0.5
            f=x
            for j,z in enumerate(state[ch]):
                y=k*f+z
                state[ch][j]=f-k*y
                f=y
            pair.append((1-w)*x+w*f if w else x)
        out.append(tuple(pair))
    return out

def run(binary,assets,outputs,queries):
    calls=[{"id":0,"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2025-11-25"}}]
    for i,(name,args) in enumerate(queries,1):
        calls.append({"id":i,"jsonrpc":"2.0","method":"tools/call","params":{"name":"nora_"+name,"arguments":args}})
    io="".join(json.dumps(q,separators=(",",":"))+"\n" for q in calls)
    p=subprocess.run([str(binary),"mcp","--assets",str(assets),"--outputs",str(outputs)],input=io,
                     capture_output=True,text=True,timeout=75,check=True)
    replies=[json.loads(l) for l in p.stdout.splitlines()]
    r={x["id"]:x["result"] for x in replies}
    assert sorted(r)==list(range(len(calls))) and len(replies)==len(r),(p.stderr,r)
    return [r[i] for i in range(1,len(calls))]

def render(binary,assets,outputs,recipe,stems,fmt="pcm24"):
    reply,=run(binary,assets,outputs,[("eval",dict(recipe=recipe,format=fmt,stems=stems))])
    assert not reply["isError"],reply
    data=reply["structuredContent"]
    assert len(data["stems"])==len(stems),data
    a={}
    for name,row in zip(stems,data["stems"]):
        f=outputs/row["artifact"];a[name]=f.read_bytes();f.unlink()
    return a

def dense(binary,assets,outputs,text):
    recipe=assets/"Dense.nora"; out=outputs/"Dense.wav"
    recipe.write_text(text)
    subprocess.run([str(binary),"eval",str(recipe),"--format","pcm24","--out",str(out)],
                   cwd=assets,check=True,capture_output=True,text=True,timeout=45)
    data=out.read_bytes();out.unlink();recipe.unlink()
    return data


import argparse
import os

STOCK_LINUX="21967a2c473e3f972542efaef5ab103ab3da95f99babb30f061904ecc57d2246"
# Values obtained from the pre-phaser optimized Linux executable, not this candidate.
OLD={
 "dry":("5fba1b756468d8752e7177952ce87d809c22f7b320dbb4e3d119fc1b1b977095",
        "d6732ace5a51eedd6eb46eedf52ec50c020cba0fbdb7687dd02ae2682b05f21d"),
 "input":("93231da332eed963523b05ff17cec5cc935c8bea3e74b6134b6c9824ce85ef54",
          "1e223536cff988241f3b9e2f31fa613eaad375ddd83a2bcc2a4d05ecc1a4eb0a"),
 "old_delay":("b5650b2ee930f5dc8ed76e7f873e996201f434d7086e76158787a43793d60a40",
              "47fa83b4b8f8f5c1fdfda8026d47ea9fb5c270bfb473a5271f58ce2879b86de2"),
}

def check_gold(label,wav):
    at=12
    while at+8<=len(wav):
        n=int.from_bytes(wav[at+4:at+8],"little")
        if wav[at:at+4]==b"data":
            assert (h(wav),h(wav[at+8:at+8+n]))==OLD[label],(label,h(wav))
            return
        at+=8+n+(n&1)
    raise AssertionError("expected native WAV PCM")

def verify(candidate,baseline,p):
    a,o=p/"assets",p/"outputs"; a.mkdir();o.mkdir()
    rate,n=48000,30318  # even mono PCM24 length, satisfies RIFF padding
    pcm24(a/"Motion.wav",rate,[.18*math.sin(math.tau*i*500/rate)+.10*math.sin(math.tau*i*1275/rate) for i in range(n)])
    clean=f"mix {rate} {n}\nlayer Motion.wav 0 1000 0 0\n"
    dry={}
    for label,expr,fmt in [
        ("dry",clean,"pcm24"),("input",clean,"float32"),
        ("old_delay",clean+"effect master moddelay 18000 2200 713 -150 340 90\n","pcm24")]:
        current=render(candidate,a,o,expr,["master"],fmt)["master"]
        check_gold(label,current)
        if baseline is not None:
            previous=render(baseline,a,o,expr,["master"],fmt)["master"]
            check_gold(label,previous)
            assert previous==current
        dry[label]=current

    q=[(0,0),(3301,0),(9200,1000),(12513,1000),(17419,0),(17999,0),(24421,1000),(28117,0)]
    points="curve Focus "+" ".join(f"{x}:{y}" for x,y in q)+"\n"
    expr=clean+points
    stage="phaser 430 1740 713 690 90 wet_curve=Focus"
    active=expr+"effect master "+stage+"\n"
    rate,frames=audio(dry["input"])
    expected=oracle(frames,rate,430,1740,713,690,90,q)
    native=render(candidate,a,o,active,["master"])["master"]
    _,wet=audio(native)
    _,bare=audio(dry["dry"])
    gaps=[(0,3302),(17419,18000),(28117,n)]
    assert all(wet[lo:hi]==bare[lo:hi] for lo,hi in gaps)
    for lo,hi in [(9400,12050),(24200,25500)]:
        assert peak_diff(wet[lo:hi],bare[lo:hi])>.05
    max_delta=peak_diff(wet,expected)*(1<<23)
    assert max_delta<=1.1,max_delta
    assert dense(candidate,a,o,active)==native
    assert render(candidate,a,o,active,["master"])["master"]==native
    symmetric=render(candidate,a,o,active.replace("690 90","690 0"),["master"])["master"]
    assert all(l==r for l,r in audio(symmetric)[1])
    assert max(abs(l-r) for l,r in wet[9400:12400])>.005
    assert render(candidate,a,o,active.replace("690 90","0 90"),["master"])["master"]==dry["dry"]

    (a/"Motion.nore").write_text("effect 1\nmacro amount 690 0 1000\n"+stage.replace(" 690 "," $amount ")+"\n",encoding="utf-8")
    preset=expr+"effect master preset Motion.nore amount=690\n"
    assert render(candidate,a,o,preset,["master"])["master"]==native
    assert render(candidate,a,o,preset.replace("amount=690","amount=0"),["master"])["master"]==dry["dry"]
    def bad(text):
        o0=set(o.iterdir())
        result=run(candidate,a,o,[("preflight",{"recipe":text}),("eval",{"recipe":text})])
        assert len(result)==2 and all(r["isError"] for r in result),result
        assert set(o.iterdir())==o0
    for op in [
        "phaser 400 25000 713 690 90","phaser 1740 430 713 690 90","phaser 430 1740 0 690 90",
        "phaser 430 1740 713 1001 90","phaser 430 1740 713 690 360","phaser 430 1740 713 690 90 wet_curve=Missing",
    ]:
        bad(expr+"effect master "+op+"\n")
    bad(clean+"curve Off 0:2000\neffect master phaser 430 1740 713 690 90 wet_curve=Off\n")
    assert not list(o.iterdir())
    return {"native_sha256":h(candidate.read_bytes()),"prephaser_reference_sha256":STOCK_LINUX,
            "separate_baseline_run":baseline is not None,"native_old_waveform_and_negative_feedback_moddelay_golden":True,
            "generated_stereo_and_zero_spread":True,"independent_analytic_PCM24_max_counts":max_delta,
            "warm_state_and_exact_dry_gaps":gaps,"stored_preset_dense_and_stream_exact":True,
            "seven_bad_requests_publish_nothing":True}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--nora",default=os.environ.get("NORA"),type=Path)
    p.add_argument("--baseline",default=os.environ.get("NORA_PHASER_BASELINE"),type=Path)
    args=p.parse_args()
    if not args.nora: p.error("set NORA or pass --nora")
    exe=args.nora.resolve()
    baseline=args.baseline.resolve() if args.baseline else None
    if baseline and h(baseline.read_bytes())==h(exe.read_bytes()):
        p.error("NORA_PHASER_BASELINE must be a distinct binary")
    with tempfile.TemporaryDirectory(prefix="nora-generated-phaser-") as d:
        print(json.dumps(verify(exe,baseline,Path(d)),indent=2))

