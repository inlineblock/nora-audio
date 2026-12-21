#!/usr/bin/env python3
"""Black-box stateful wet-curve test; public vectors generated, optional authorized real oracle."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

NORA = str(Path(os.environ["NORA"]).resolve())
RATE = 48000
HEAD = "effect Guitar moddelay 18000 2200 430 -340"
SYN_POINTS = [(0,0),(5000,0),(12000,210),(18337,650),(27191,650),(31618,0),(39512,0),
              (43709,375),(51280,0),(57999,0)]
SYN_PROTECT = [(0,5001),(31618,39513),(51280,58000)]

def hash_bytes(raw):
    return sha256(raw).hexdigest()

def pcm24(raw):
    with tempfile.SpooledTemporaryFile() as f:
        f.write(raw)
        f.seek(0)
        with wave.open(f,"rb") as w:
            assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(2,3,RATE)
            samples=w.readframes(w.getnframes())
    return [int.from_bytes(samples[i:i+3],"little",signed=True) for i in range(0,len(samples),3)]

def float32(raw):
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    o=12;want=None
    while o+8<=len(raw):
        chunk,length=struct.unpack_from("<4sI",raw,o)
        if chunk==b"fmt ":
            assert struct.unpack_from("<HHIIHH",raw,o+8)==(3,2,48000,384000,8,32)
        if chunk==b"data":
            want=list(struct.unpack_from(f"<{length//4}f",raw,o+8))
        o+=8+length+(length&1)
    assert want is not None
    return want

def synthetic_wave(path,frames):
    def triangle(i,hz,amp):
        phase=(i*hz)%RATE
        wave=(2*min(phase,RATE-phase)-RATE//2)*amp//(RATE//2)
        return wave+(2500 if i%6127==0 else 0)
    with wave.open(str(path),"wb") as w:
        w.setparams((2,2,RATE,0,"NONE",""))
        values=[v for i in range(frames) for v in (triangle(i,617,5400),triangle(i,887,3800))]
        w.writeframes(struct.pack(f"<{len(values)}h",*values))

def points(name, knots):
    return f"curve {name} "+" ".join(f"{at}:{milli}" for at,milli in knots)+"\n"

def ideal(dry, full, knots):
    assert len(dry)==len(full)
    j=0
    for i in range(len(dry)//2):
        while j+1<len(knots) and i>=knots[j+1][0]: j+=1
        a,level=knots[j]
        if j+1<len(knots):
            b,next_level=knots[j+1]
            level+=(i-a)*(next_level-level)/(b-a)
        wet=level/1000
        for k in (2*i,2*i+1):
            yield round((dry[k]*(1-wet)+full[k]*wet)*(1<<23))

class Pipe:
    def __init__(self, assets, outputs, binary=NORA):
        self.assets,self.outputs,self.binary=assets,outputs,binary
        self.n=0
    def __enter__(self):
        self.proc=subprocess.Popen([self.binary,"mcp","--assets",str(self.assets),"--outputs",str(self.outputs)],
                                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        self.rpc("initialize",{"protocolVersion":"2025-11-25"})
        return self
    def __exit__(self,*args):
        self.proc.stdin.close()
        assert self.proc.wait(15)==0
    def rpc(self,method,data):
        self.n+=1
        self.proc.stdin.write(json.dumps({"jsonrpc":"2.0","id":self.n,"method":method,"params":data},
                                        separators=(",",":"))+"\n")
        self.proc.stdin.flush()
        response=json.loads(self.proc.stdout.readline())
        assert response["id"]==self.n and "error" not in response,response
        return response["result"]
    def call(self,tool,bad=False,**args):
        before=set(self.outputs.iterdir()) if bad else None
        r=self.rpc("tools/call",{"name":"nora_"+tool,"arguments":args})
        assert r["isError"]==bad,r
        if bad:
            assert before==set(self.outputs.iterdir())
            return r["content"][0]["text"]
        return r["structuredContent"]
    def render(self,spec,fmt="pcm24",dense=False):
        if dense:
            txt=self.assets/"validation.nora"
            txt.write_text(spec)
            out=self.outputs/"validation.wav"
            subprocess.run([self.binary,"eval",txt.name,"--format",fmt,"--out",str(out)],
                           cwd=self.assets,check=True,capture_output=True,timeout=30)
            data=out.read_bytes();out.unlink();txt.unlink()
            return data
        r=self.call("eval",recipe=spec,format=fmt)
        assert r.get("clipped_samples",0)==0
        out=self.outputs/r["artifact"]
        data=out.read_bytes();out.unlink()
        return data

def check_windows(dynamic, dry, ranges):
    d=pcm24(dynamic);u=pcm24(dry)
    assert len(d)==len(u)
    assert any(a!=b for a,b in zip(d,u))
    for lo,hi in ranges:
        assert d[lo*2:hi*2]==u[lo*2:hi*2],(lo,hi)
    return d,u

def test_synthetic(p,baseline):
    synthetic_wave(p.assets/"synth.wav",58000)
    dry="mix 48000 58000\nbus Guitar master\nlayer synth.wav 0 1000 0 0 bus=Guitar\n"
    static=dry+HEAD+" 1000 90\n"
    dynamic=dry+points("Focus",SYN_POINTS)+HEAD+" 1000 90 wet_curve=Focus\n"
    zero=dry+points("Mute",[(0,0),(57999,0)])+HEAD+" 1000 90 wet_curve=Mute\n"
    flat=dry+points("Open",[(0,1000),(57999,1000)])+HEAD+" 1000 90 wet_curve=Open\n"
    uncooked=p.render(dry)
    full=p.render(static)
    contour=p.render(dynamic)
    assert p.render(static,dense=True)==full and p.render(dynamic,dense=True)==contour
    assert p.render(flat)==full and p.render(zero)==uncooked
    assert p.render(dynamic)==contour
    if baseline:
        with Pipe(p.assets,p.outputs,baseline) as base:
            assert base.render(static)==full and base.render(dry)==uncooked
    got, before = check_windows(contour,uncooked,SYN_PROTECT)
    want=ideal(float32(p.render(dry,"float32")),float32(p.render(static,"float32")),SYN_POINTS)
    max_count=max(abs(a-b) for a,b in zip(got,want))
    assert max_count<=1,max_count
    assert any(g!=d for g,d in zip(got[43709*2:48000*2],before[43709*2:48000*2]))
    rack=p.assets/"Sweep.nore"
    rack.write_text("effect 1\nmacro mix 1000 0 1000\nmoddelay 18000 2200 430 -340 $mix 90 wet_curve=Focus\n")
    rack_report=p.call("inspect",asset=rack.name)
    assert rack_report["stages"]==["moddelay"] and rack_report["wet_curves"]==["Focus"]
    via_preset=dry+points("Focus",SYN_POINTS)+f"effect Guitar preset {rack.name}\n"
    assert p.render(via_preset)==contour
    invalids=[
        (dry+HEAD+" 1000 90 wet_curve=Missing\n", "unknown moddelay wet curve"),
        (dry+points("Wrong",[(0,0),(57999,1001)])+HEAD+" 1000 90 wet_curve=Wrong\n", "moddelay wet curve values must be 0..1000"),
        (dry+points("Wrong",[(0,0),(58000,100)])+HEAD+" 1000 90 wet_curve=Wrong\n", "gain point lies outside mix"),
    ]
    for invalid,error in invalids:
        assert error in p.call("preflight",bad=True,recipe=invalid).lower()
        assert error in p.call("eval",bad=True,recipe=invalid).lower()
    return {"synthetic_pcm24_sha":hash_bytes(contour),"max_pcm24_count_vs_ideal":max_count,
            "dense_stream_identical":True,"static_baseline_matched":bool(baseline)}

def test_real(p, reference):
    receipts=json.loads((reference/"Workflow-Receipt.json").read_text())["proof"]
    projected=reference/"assets"
    for name in ("E2_s1_01.wav","Breaker.nore","Chorus.nore","pianet-65-firm-1.flac"):
        shutil.copyfile(projected/name,p.assets/name)
    assert hash_bytes((p.assets/"E2_s1_01.wav").read_bytes())==receipts["source_di"]
    assert hash_bytes((p.assets/"pianet-65-firm-1.flac").read_bytes())==receipts["pianet"]
    rack=(p.assets/"Chorus.nore").read_text().rstrip().rsplit("\n",1)
    (p.assets/"Chorus-Automated.nore").write_text(rack[0]+"\n"+rack[1]+" wet_curve=Focus\n")
    src=("mix 48000 204800\nbus Guitar master\n"
         "layer E2_s1_01.wav 0 325 0 0 in=0 out=192000 bus=Guitar\n"
         "effect Guitar preset Breaker.nore\n")
    keys=("layer pianet-65-firm-1.flac 833 200 78 0 in=0 out=64000 resample\n"
          "layer pianet-65-firm-1.flac 98930 160 -90 0 in=0 out=58000 resample\n")
    target=src+points("Focus",receipts["points"])+"effect Guitar preset Chorus-Automated.nore mix=1000\n"+keys
    actual=p.render(target)
    assert p.render(target,dense=True)==actual
    dry_ref,wet_ref=receipts["pair_artifacts"]
    dry=(reference/"outputs"/dry_ref).read_bytes()
    oracle=(reference/"outputs"/wet_ref).read_bytes()
    assert hash_bytes(dry)==receipts["asset_SHA"]["dryA"]
    assert hash_bytes(oracle)==receipts["asset_SHA"]["contourB"]
    # Protect exact current-engine dry bytes. The archived float32 oracle
    # may round at a different PCM24 tie; bound that path separately.
    candidate_dry=p.render(src+keys)
    assert max(abs(a-b) for a,b in zip(pcm24(candidate_dry),pcm24(dry)))<=1
    got,clean=check_windows(actual,candidate_dry,receipts["dry_peak_null_ranges"])
    first=next(i//2 for i,(a,b) in enumerate(zip(got,clean)) if a!=b)
    assert abs(first-receipts["first_difference_frame"])<=1,first
    ref=pcm24(oracle)
    max_count=max(abs(a-b) for a,b in zip(got,ref))
    assert max_count<=1,max_count
    assert any(g!=d for g,d in zip(got[162476*2:170000*2],clean[162476*2:170000*2]))
    return {"actual_di_sha":receipts["source_di"],"one_state_pcm24_sha":hash_bytes(actual),
            "max_count_vs_real_oracle":max_count,"first_wet_frame":first,"three_exact_dry_ranges":True}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--real",type=Path,help="Authorized Remy oracle directory; do not commit")
    parser.add_argument("--baseline",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-wet-tests-") as d:
        root=Path(d)
        a,o=root/"assets",root/"outputs"
        a.mkdir();o.mkdir()
        with Pipe(a,o) as m:
            results=test_synthetic(m,str(args.baseline.resolve()) if args.baseline else None)
            if args.real: results.update(test_real(m,args.real.resolve()))
        print(json.dumps(results,indent=2))
if __name__=="__main__":
    main()
