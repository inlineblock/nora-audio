#!/usr/bin/env python3
"""Generated note-expression gate. NORA is required; NORA_BASELINE is optional."""
from hashlib import sha256
import os
import io
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

class Server:
    def __init__(self,exe,assets,out):
        self.assets,self.out,self.exe=assets,out,exe
        self.i=0
    def __enter__(self):
        self.proc=subprocess.Popen([str(self.exe),"mcp","--assets",str(self.assets),"--outputs",str(self.out),
                "--writable-assets"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        self.rpc("initialize",{"protocolVersion":"2025-11-25"})
        return self
    def __exit__(self,*_):
        self.proc.stdin.close()
        assert self.proc.wait(timeout=20)==0
    def rpc(self,method,args):
        self.i+=1
        line=json.dumps({"jsonrpc":"2.0","id":self.i,"method":method,"params":args},separators=(",",":"))+"\n"
        self.proc.stdin.write(line);self.proc.stdin.flush()
        result=json.loads(self.proc.stdout.readline())
        assert result["id"]==self.i and not result.get("error"),result
        return result["result"],len(line.encode())
    def call(self,tool,bad=False,**args):
        before=set(self.out.iterdir())
        r,wire=self.rpc("tools/call",{"name":"nora_"+tool,"arguments":args})
        assert r["isError"]==bad,r
        if bad:
            assert set(self.out.iterdir())==before
            return r["content"][0]["text"],wire
        return r["structuredContent"],wire
    def render(self,recipe,stems=None):
        args={"recipe":recipe,"format":"pcm24"}
        if stems: args["stems"]=stems
        result,wire=self.call("eval",**args)
        rows=result.get("stems",result.get("takes")) if stems else [result]
        assert len(rows)==(len(stems) if stems else 1)
        out={}
        for name,row in zip(stems or ["master"],rows):
            p=self.out/row["artifact"];out[name]=p.read_bytes();p.unlink()
        return out,wire
    def dense(self,recipe):
        text=self.assets/"dense.nora";text.write_text(recipe)
        out=self.out/"dense.wav"
        p=subprocess.run([str(self.exe),"eval",text.name,"--format","pcm24","--out",str(out)],
            cwd=self.assets,capture_output=True,timeout=30)
        assert p.returncode==0,p.stderr
        data=out.read_bytes();out.unlink();text.unlink()
        return data

def pcm(w):
    with wave.open(io.BytesIO(w),"rb") as f:
        assert f.getnchannels()==2 and f.getsampwidth()==3
        b=f.readframes(f.getnframes())
    return [int.from_bytes(b[i:i+3],"little",signed=True) for i in range(0,len(b),3)]
def delta(old,new):
    assert len(old)==len(new)
    return max(abs(a-b) for a,b in zip(pcm(old),pcm(new)))
def receipt(out):
    return {k:sha256(v).hexdigest() for k,v in out.items()}

def generated(a):
    def wave_file(path,phase):
        with wave.open(str(path),"wb") as f:
            rate=44100; n=int(rate*.9)
            f.setparams((1,2,rate,0,"NONE",""))
            y=[round(10500*math.sin(math.tau*phase*i/rate)) for i in range(n)]
            f.writeframes(struct.pack(f"<{len(y)}h",*y))
    wave_file(a/"clip.wav",220)
    wave_file(a/"neighbor.wav",320)
    (a/"Clip.nori").write_text("instrument 1 dynamics=recorded\n"
        "zone 69 69 69 1 127 clip.wav release=1920\n"
        "zone 72 72 72 1 127 neighbor.wav release=1920\n")

def synthetic(s,old):
    a=s.assets
    head="mix 48000 58001\nbus Lead master\nbus Neighbor master\ninstrument Tone Clip.nori\n"
    p="pattern 1 4800\nnote 0 69 90 1440 bend=0:0,65:20,100:0"
    q="0:1000,25:1000,60:370,100:710"
    (a/"Dry.norn").write_text(p+"\n")
    (a/"Focus.norn").write_text(p+" amp="+q+"\n")
    (a/"Unity.norn").write_text(p+" amp=0:1000,100:1000\n")
    measured=[]
    for start in (1911,12914):
        note=f"note Tone 3501 72 94 duration=21000 bus=Neighbor\n"
        place=f"pattern Tone Dry.norn {start} 60 bus=Lead\n"
        control=head+note+place
        active=control.replace("Dry.norn","Focus.norn")
        oracle=control+"effect Lead gain 0:1000 "+" ".join(
            f"{start+t}:{g}" for t,g in [(0,1000),(3600,1000),(8640,370),(14400,710)])+"\n"
        taps=["Lead","Neighbor","master"]
        with Server(old,a,s.out) as prev:
            dry,_=prev.render(control,taps)
            want,_=prev.render(oracle,taps)
        got,wire=s.render(active,taps)
        unity,_=s.render(control.replace("Dry.norn","Unity.norn"),taps)
        assert unity==dry and got["Neighbor"]==dry["Neighbor"]
        assert s.dense(active)==got["master"]
        assert delta(got["Lead"],want["Lead"])<=1
        assert delta(got["master"],want["master"])<=1
        direct=pcm(got["Lead"]);before=pcm(dry["Lead"])
        assert direct[:2*(start+3601)]==before[:2*(start+3601)] and direct!=before
        first=next(i//2 for i,(a,b) in enumerate(zip(direct,before)) if a!=b)
        measured.append({"start":start,"first_difference":first,"source_frames":58001,
                      "request_bytes":wire,"outputs":receipt(got)})
    info,_=s.call("library",action="read_events",name="Focus.norn",limit=1)
    assert info["amps"]==[[0,q]] and info["bends"]==[[0,"0:0,65:20,100:0"]],info
    s.call("library",action="patch_events",name="Focus.norn",revision=info["revision"],edits=[{"index":0,"velocity":96}])
    edited,_=s.call("library",action="read_events",name="Focus.norn",limit=1)
    assert edited["events"][0][3]==96 and edited["bends"]==info["bends"] and edited["amps"]==info["amps"]
    for recipe in (
        head+"note Tone 0 69 80 amp=0:1000,100:930\n",
        head+"note Tone 0 69 80 duration=14000 amp=25:1000,100:930\n",
        head+"note Tone 0 69 80 duration=14000 gain=2000 amp=0:2500\n",
    ):
        s.call("preflight",bad=True,recipe=recipe)
        s.call("eval",bad=True,recipe=recipe)
    assert abs((measured[1]["first_difference"]-measured[0]["first_difference"])-11003)<=1
    return measured

def tempo_and_choke(s,old):
    a=s.assets
    q="0:1000,25:1000,60:370,100:710"
    head="mix 48000 50000\nbus Lead master\ninstrument Tone Clip.nori\n"
    # First 720 ticks at 60 BPM, then 120 BPM. A note from tick 119
    # to 1559 starts at frame 1190 and lasts 10205 frames.
    pat=head+"clock 4800\ntempo 0 60\ntempo 720 120\npattern Tone Focus.norn tick=119 bus=Lead\n"
    lit=head+"note Tone 1190 69 90 duration=10205 bend=0:0,65:20,100:0 amp="+q+" bus=Lead\n"
    got,_=s.render(pat)
    assert s.render(lit)[0]==got and s.dense(lit)==got["master"]
    # This instrument's loop really owns a separate release. A second
    # performance in the shared choke group cuts the first at 14500.
    (a/"Choke.nori").write_text("instrument 1 dynamics=recorded\n"
         "zone 69 69 69 1 127 clip.wav loop=4800:34500:480 release=1440 choke=1\n"
         "zone 72 72 72 1 127 neighbor.wav release=1440 choke=1\n")
    sustain=("mix 48000 50000\nbus Lead master\nbus Neighbor master\n"
             "instrument Hit Choke.nori\nnote Hit 0 69 90 duration=25000 bus=Lead\n"
             "note Hit 14500 72 90 duration=11000 bus=Neighbor\n")
    active=sustain.replace("duration=25000","duration=25000 amp=0:1000,50:300,100:800")
    oracle=sustain+"effect Lead gain 0:1000 12500:300 14500:380\n"
    wrong=sustain+"effect Lead gain 0:1000 12500:300 25000:800\n"
    taps=["Lead","Neighbor","master"]
    with Server(old,a,s.out) as prev:
        expected,_=prev.render(oracle,taps)
        stale,_=prev.render(wrong,taps)
    now,_=s.render(active,taps)
    assert expected["Neighbor"]==now["Neighbor"] and now["Lead"]!=stale["Lead"]
    assert max(delta(now[k],expected[k]) for k in ("Lead","master"))<=1
    assert s.dense(active)==now["master"]
    return {"tempo_clock_pcm_exact":True,"physical_choke_kept_release":True,
            "choke_held_milli":380,"choke_control_max_delta":delta(now["Lead"],expected["Lead"])}

def main():
    current=Path(os.environ["NORA"]).resolve()
    prior=os.environ.get("NORA_BASELINE")
    reference=Path(prior).resolve() if prior else current
    active_sha=sha256(current.read_bytes()).hexdigest()
    reference_sha=sha256(reference.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="nora-note-amp-") as temporary:
        a,o=Path(temporary)/"assets",Path(temporary)/"out"
        a.mkdir()
        o.mkdir()
        generated(a)
        with Server(current,a,o) as native:
            checks={"synthetic":synthetic(native,reference),
                    "tempo_and_choke":tempo_and_choke(native,reference)}
    # Without a separate prior executable, the comparison uses only the
    # pre-existing dry note and absolute bus-gain reference operations.
    checks["candidate_sha256"]=active_sha
    checks["reference_sha256"]=reference_sha
    checks["prior_executable_comparison_requested"]=bool(prior)
    checks["distinct_prior_executable_compared"]=bool(prior and active_sha!=reference_sha)
    checks["reference_kind"]="dedicated_bus_and_absolute_gain_without_amp"
    print(json.dumps(checks,indent=2))

if __name__=="__main__":
    main()
