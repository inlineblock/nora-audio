#!/usr/bin/env python3
"""Public generated-only acoustic-anchor gate; independent native legacy placement control."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

HEADER = "instrument 1 dynamics=recorded\n"
RATE, FRAMES = 48000, 48001

def sha(data):
    return hashlib.sha256(data).hexdigest()

class Rig:
    def __init__(self, root):
        self.assets, self.out = root/"assets", root/"out"
        self.assets.mkdir()
        self.out.mkdir()

    def save(self,name,text):
        (self.assets/name).write_text(text,encoding="utf-8")

    def rpc(self,exe,tool,args,negative=None):
        init=dict(jsonrpc="2.0",id=1,method="initialize",params={"protocolVersion":"2025-11-25"})
        cmd=dict(jsonrpc="2.0",id=2,method="tools/call",params={"name":"nora_"+tool,"arguments":args})
        inp="\n".join(json.dumps(x,separators=(",",":")) for x in (init,cmd))+"\n"
        before=set(self.out.iterdir())
        p=subprocess.run([str(exe),"mcp","--assets",str(self.assets),"--outputs",str(self.out)],
                         input=inp,text=True,capture_output=True,timeout=24)
        assert p.returncode==0 and p.stdout,(p.stdout,p.stderr)
        replies=[json.loads(x) for x in p.stdout.splitlines()]
        reply=[x["result"] for x in replies if x.get("id")==2]
        assert len(reply)==1,replies
        record=reply[0]
        if negative:
            assert record["isError"] and negative in record["content"][0]["text"], record
            assert set(self.out.iterdir())==before,(tool,list(self.out.iterdir()))
            return None
        assert not record["isError"],record
        return record["structuredContent"]

    def render(self,exe,recipe,stems=None):
        args=dict(recipe=recipe,format="pcm24")
        if stems: args["stems"]=list(stems)
        r=self.rpc(exe,"eval",args)
        if not stems:
            p=self.out/r["artifact"]
            result=p.read_bytes()
            p.unlink()
            return result
        taps={}
        for item in r["stems"]:
            p=self.out/item["artifact"]
            taps[item["bus"]]=p.read_bytes()
            p.unlink()
        assert list(taps)==list(stems),taps.keys()
        return taps

    def dense(self,exe,recipe):
        self.save("trial.nora",recipe)
        p=self.out/"trial.wav"
        r=subprocess.run([str(exe),"eval","trial.nora","--format","pcm24","--out",str(p)],
                         cwd=self.assets,capture_output=True,text=True,timeout=24)
        assert r.returncode==0,r.stderr
        b=p.read_bytes()
        p.unlink()
        (self.assets/"trial.nora").unlink()
        return b

def write_source(path, amp, anchor, frames, rate=RATE):
    # Deliberately nonzero low-energy lead and distinctive larger attack after it.
    x=[]
    for i in range(frames):
        if i<anchor:
            x.append(193+(i*31)%153)
        else:
            x.append(amp+(i*67)%971)
    with wave.open(str(path),"wb") as f:
        f.setparams((1,2,rate,0,"NONE",""))
        f.writeframes(struct.pack(f"<{len(x)}h",*x))

def pcm24(wav):
    # Nora exports WAVE_FORMAT_PCM for native signed PCM24.
    with wave.open(io.BytesIO(wav),"rb") as w:
        assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(2,3,RATE),w.getparams()
        d=w.readframes(w.getnframes())
    return tuple((int.from_bytes(d[i:i+3],"little",signed=True),
                  int.from_bytes(d[i+3:i+6],"little",signed=True)) for i in range(0,len(d),6))

def prep(rig):
    for file,amp,marker in (("Soft.wav",4100,2531),("Bright.wav",6800,4711),("Other.wav",2900,0)):
        write_source(rig.assets/file,amp,marker,18009)
    loop=" loop=5800:9000:47 release=1519"
    marker=[("Soft.wav",2531),("Bright.wav",4711)]
    def two(anchored=False,choke=False):
        return HEADER+"".join("zone 48 72 60 1 127 "+f+loop+(" choke=1" if choke else "")+
                              (f" anchor={at}" if anchored else "")+"\n" for f,at in marker)
    rig.save("Anchored.nori",two(True))
    rig.save("Stock.nori",two())
    rig.save("Choke.nori",two(True,True))
    rig.save("Zero.nori",two().replace("release=1519","release=1519 anchor=0"))
    rig.save("OneShot.nori",HEADER+"zone 60 60 60 1 127 Soft.wav release=47 anchor=2531\n")
    rig.save("Flat.nori",HEADER+"zone 60 60 60 1 127 Soft.wav release=47\n")
    rig.save("ChokeFlat.nori",two(False,True))
    rig.save("Bed.nori",HEADER+"zone 49 49 49 1 127 Other.wav\n")
    rig.save("Time.norn","pattern 1 960\nnote 4 60 87 127\nnote 489 60 93 111\n")

def composed(name):
    return (f"mix {RATE} {FRAMES}\n"
            "bus Leads master\nbus Bed master\ncue Entrance 9000\n"
            f"instrument Lead {name}.nori\ninstrument Other Bed.nori\n"
            "note Other 4505 49 100 duration=5997 bus=Bed\n"
            "note Lead @Entrance 60 87 duration=3175 bus=Leads\n"
            "note Lead 21125 60 93 duration=2775 bus=Leads\n")

def legacy_recipe():
    return composed("Stock").replace("note Lead @Entrance 60 87 duration=3175","note Lead 6469 60 87 duration=5706") \
        .replace("note Lead 21125 60 93 duration=2775","note Lead 16414 60 93 duration=7486")

def verify(exe,stock,rig,stock_only):
    prep(rig)
    stems=("master","Leads","Bed")
    expected=rig.render(stock,legacy_recipe(),stems)
    old=rig.render(stock,composed("Stock"),stems)
    assert old["Bed"]==expected["Bed"] and expected["Leads"]!=old["Leads"]
    ref=pcm24(expected["Leads"])
    assert all(frame==(0,0) for frame in ref[:6469])
    assert ref[6469][0]!=0 and ref[8999][0]!=0
    assert abs(ref[9000][0])>6*abs(ref[8999][0])
    assert abs(ref[21125][0])>6*abs(ref[21124][0])
    assert any(l or r for l,r in ref[12175:13694])
    assert all(x==(0,0) for x in ref[13694:16414])
    assert rig.dense(stock,legacy_recipe())==expected["master"]
    if stock_only:
        return {"stock_controls_only":True,"legacy_Dense_and_MCP_same":True,
                "independent_legacy_placement_sha256":sha(expected["master"])}
    actual=rig.render(exe,composed("Anchored"),stems)
    assert actual==expected,[(k,sha(actual[k]),sha(expected[k])) for k in stems]
    assert actual["master"]==rig.dense(exe,composed("Anchored"))
    assert rig.render(exe,composed("Zero"),stems)==old
    assert rig.render(exe,composed("Stock"),stems)==old

    pattern=composed("Anchored").split("note Lead",1)[0].replace("cue Entrance 9000","cue Entrance 8900")
    pattern+="pattern Lead Time.norn @Entrance 120 bus=Leads\n"
    assert rig.render(exe,pattern,stems)==actual
    at2=pattern.replace("Entrance 8900","Entrance 16171").replace("@Entrance 120","@Entrance 100")
    direct=at2.split("pattern Lead",1)[0]+"note Lead 16291 60 87 duration=3810 bus=Leads\nnote Lead 30841 60 93 duration=3330 bus=Leads\n"
    assert rig.render(exe,at2,stems)==rig.render(exe,direct,stems)

    # Pitched-up run uses source rate 96 kHz into 48 kHz. The odd marker's
    # ideal pre-roll is 1265.5 mix frames; first grid at or after is 1266.
    basic=f"mix {RATE} {FRAMES}\ninstrument Lead Anchored.nori\n"
    pitched=basic+"note Lead 9000 72 87 duration=3175\n"
    pitch_old=pitched.replace("Anchored","Stock").replace("9000 72 87 duration=3175","7734 72 87 duration=4441")
    assert rig.render(exe,pitched)==rig.render(stock,pitch_old)==rig.dense(exe,pitched)

    for key,q24 in ((58,14946800),(62,18831788)):
        from_hz=(RATE*q24+(1<<23))>>24
        leading=(2531*RATE+from_hz-1)//from_hz
        authored=basic+f"note Lead 9000 {key} 87 duration=3175\n"
        old_pitch=basic.replace("Anchored","Stock")+f"note Lead {9000-leading} {key} 87 duration={3175+leading}\n"
        assert rig.render(exe,authored)==rig.render(stock,old_pitch)
    # Before musical onset, a bend uses its initial pitch and not elapsed
    # raw lead time. Constant and moving tests share the same maximum FIR rate.
    # Exact initial clock multiplier is the engine's 200-cent Q24 entry.
    rate_num=(18831788 * RATE * (1<<16) + (1<<23))//(1<<24)
    dynamic_lead=(2531*RATE*(1<<16)+rate_num-1)//rate_num
    # 200 cents is 8 table slots up from unity (18831788).
    bold=basic.replace("Anchored","OneShot")+"note Lead 9000 60 87 duration=7000 bend=0:200,55:-200,100:0\n"
    steady=bold.replace("OneShot","Flat").replace("9000 60 87 duration=7000",f"{9000-dynamic_lead} 60 87 duration={7000+dynamic_lead}") \
        .replace("0:200,55:-200,100:0","0:200,100:200")
    mov,steady_raw=rig.render(exe,bold),rig.render(stock,steady)
    assert mov==rig.dense(exe,bold) and mov!=steady_raw
    mov_c,stead_c=pcm24(mov),pcm24(steady_raw)
    assert mov_c[:9001]==stead_c[:9001]
    assert mov_c[9001:13000]!=stead_c[9001:13000]

    # Pressure stays at its first value through the lead. Finite release
    # freezes the logical gate value rather than racing through that lead.
    pure=basic+"note Lead 9000 60 87 duration=5000\n"
    with_amp=pure.strip()+" amp=0:1000,40:1000,70:0,90:0,100:400\n"
    tmp=rig.render(exe,with_amp)
    s,t=pcm24(rig.render(exe,pure)),pcm24(tmp)
    assert tmp==rig.dense(exe,with_amp)
    assert s[:11001]==t[:11001]
    assert any(x!=(0,0) for x in s[12500:13501]) and all(x==(0,0) for x in t[12500:13501])
    assert any(x!=(0,0) for x in t[14000:15518])
    assert max(abs(5*l-2*sl) for (l,_),(sl,_) in zip(t[14000:15518],s[14000:15518]))<=7

    choke=(f"mix {RATE} {FRAMES}\nbus A master\nbus B master\ninstrument L Choke.nori\n"
           "note L 9000 60 87 duration=12000 bus=A\nnote L 14809 60 99 duration=2400 bus=B\n")
    chipped=rig.render(exe,choke,("master","A","B"))
    assert chipped["master"]==rig.dense(exe,choke)
    a,b=pcm24(chipped["A"]),pcm24(chipped["B"])
    # Both breaths coexist before the second authored onset. Only then
    # does the first note choke, and the conventional ~3 ms fade survives.
    assert a[14808]!=(0,0) and b[14808]!=(0,0)
    assert a[14809]!=(0,0) and any(x!=(0,0) for x in a[14810:14950])
    assert all(x==(0,0) for x in a[14954:])

    # A selected arrangement uses its documented physical lower bound in
    # either existing placement grammar. 120→170 ticks at 120BPM = 2500.
    rig.save("Section.norn","pattern 1 480\nnote 170 60 87 96\n")
    row="zone 60 60 60 1 127 Soft.wav"+ " loop=5800:9000:47 release=1519"
    rig.save("Fits.nori",HEADER+row+" anchor=2500\n")
    rig.save("DoesNotFit.nori",HEADER+row+" anchor=2531\n")
    rig.save("Unmarked.nori",HEADER+row+"\n")
    intro=f"mix {RATE} {FRAMES}\n"
    base_section=(intro+"clock 480\ntempo 0 120\n"
               "instrument Lead Fits.nori\nsection Intro ppq=480 tick=120 end_tick=720\n"
               "take Intro Chosen Section.norn\nselect Intro Chosen\n")
    exact_source_control=intro+"instrument Lead Unmarked.nori\nnote Lead 6000 60 87 duration=7300\n"
    oracle=rig.render(stock,exact_source_control)
    for placement in ("0 120","tick=0"):
        exact=base_section+f"pattern Lead take=Intro {placement}\n"
        assert rig.render(exe,exact)==oracle==rig.dense(exe,exact)
        invalid=exact.replace("Fits.nori","DoesNotFit.nori")
        for op in ("preflight","eval"):
            rig.rpc(exe,op,{"recipe":invalid},"more pre-roll inside the selected section")

    # The true next output sample can skip the final source sample or first
    # seam even when the author's integer marker precedes that boundary.
    write_source(rig.assets/"Even.wav",4100,2531,18008)
    for name,row,reason in (
        ("EndGrid","zone 60 72 60 1 127 Even.wav anchor=18007","no playable frame at note arrival"),
        ("SeamGrid","zone 60 72 60 1 127 Soft.wav loop=5800:9000:48 anchor=8951","precede the first sustain loop seam"),
    ):
        rig.save(name+".nori",HEADER+row+"\n")
        invalid=intro+f"instrument Lead {name}.nori\nnote Lead 18000 72 87 duration=700\n"
        for op in ("preflight","eval"):
            rig.rpc(exe,op,{"recipe":invalid},reason)

    inspect=rig.rpc(exe,"inspect",{"asset":"Anchored.nori"})
    assert inspect["zones"][0]["anchors"]==[[0,2531],[1,4711]]
    assert "anchors" not in rig.rpc(exe,"inspect",{"asset":"Zero.nori"})["zones"][0]
    for name,line,reason in [
          ("TooFar","zone 60 60 60 1 127 Soft.wav anchor=18009","outside the sampled take"),
          ("BadSeam","zone 60 60 60 1 127 Soft.wav loop=5800:9000:47 anchor=8960","precede the first sustain loop seam"),
          ("Duplicate","zone 60 60 60 1 127 Soft.wav anchor=2531 anchor=2500","duplicate zone option"),
          ("Negative","zone 60 60 60 1 127 Soft.wav anchor=-1","nonnegative source frame")]:
        rig.save(name+".nori",HEADER+line+"\n")
        expr=f"mix {RATE} {FRAMES}\ninstrument L {name}.nori\nnote L 20000 60 100 duration=700\n"
        for op in ("preflight","eval"):
            rig.rpc(exe,op,{"recipe":expr},reason)
    for op in ("preflight","eval"):
        rig.rpc(exe,op,{"recipe":pure.replace("9000","2530")},"more mix pre-roll")

    assert not list(rig.out.iterdir())
    return {"native_sha256":sha(exe.read_bytes()),"explicit_zero_and_no_anchor_exact":True,
            "resource_round_robin_anchors":inspect["zones"][0]["anchors"],
            "legacy_manual_placement_matches_all_PCM24_stems":True,
            "reuse_relocated_and_retempoed":True,"bend_initial_pitch_uses_note_clock":True,
            "pressure_and_choke_stay_at_nominal_onset":True,"both_section_clocks_and_source_grid_edges":True,"no_artifacts_on_rejection":True,
            "master_sha256":sha(actual["master"]),"stock_controls_only":False}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--nora",default=os.environ.get("NORA"),type=Path)
    p.add_argument("--baseline",type=Path)
    p.add_argument("--stock-controls-only",action="store_true")
    a=p.parse_args()
    if not a.nora: p.error("pass --nora or set NORA")
    n=a.nora.resolve()
    with tempfile.TemporaryDirectory(prefix="nora-acoustic-anchor-test-") as d:
        print(json.dumps(verify(n,a.baseline.resolve() if a.baseline else n,Rig(Path(d)),a.stock_controls_only),indent=2))
if __name__=="__main__": main()

