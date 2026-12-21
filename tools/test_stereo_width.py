#!/usr/bin/env python3
"""Generated-only stereo-width oracle, old route witness, and exact native controls."""
import argparse,hashlib,json,math,os,struct,subprocess,tempfile,wave
from pathlib import Path

RATE,FRAMES=48000,115041
POINTS=[(0,420),(16735,420),(41621,1000),(72319,1000),(87569,620),(95839,620),(108887,1000),(115040,1000)]
STEMS=["master","Crowd","Bed"]
# Independent previous native renders of these exact generated controls.
# Verify both even when no old executable is supplied.
GENERATED_GOLDEN={
    "old_workaround_crowd_sha":"a8a350e9f3a8fefa4d6be4ba0eaeef68eedc713ca10a7b5bbefa904a2b96f2b0",
    "old_bed_sha":"aca2f0d47176fd815b3da36171d1a19e9a47f6cfb542f0cba9304051a00cf325",
}

def sha(blob):return hashlib.sha256(blob).hexdigest()

def pcm(wav):
    assert wav[:4]==b"RIFF" and wav[8:12]==b"WAVE"
    i=12
    while i+8<=len(wav):
        n=int.from_bytes(wav[i+4:i+8],"little")
        if wav[i:i+4]==b"data":return wav[i+8:i+8+n]
        i+=8+n+(n&1)
    raise AssertionError("missing WAV data")

def pair(wav,fmt):
    p=pcm(wav)
    if fmt=="float32": vals=[v for (v,)in struct.iter_unpack("<f",p)]
    else:vals=[int.from_bytes(p[i:i+3],"little",signed=True)/(1<<23)for i in range(0,len(p),3)]
    return list(zip(vals[::2],vals[1::2]))

def diff(x,y):
    assert len(x)==len(y)
    return max(max(abs(a-c),abs(b-d))for (a,b),(c,d)in zip(x,y))

def curve(name,points):
    return "curve "+name+" "+" ".join(f"{i}:{v}"for i,v in points)+"\n"

class Rig:
    def __init__(self,root):
        self.assets,self.out=root/"assets",root/"output"
        self.assets.mkdir();self.out.mkdir()

    def put(self, name,text):
        (self.assets/name).write_text(text,encoding="utf-8")

    def rpc(self,binary,name,args,reason=None):
        init=dict(id=1,jsonrpc="2.0",method="initialize",params={"protocolVersion":"2025-11-25"})
        call=dict(id=2,jsonrpc="2.0",method="tools/call",params={"name":"nora_"+name,"arguments":args})
        wire="\n".join(json.dumps(f,separators=(",",":"))for f in (init,call))+"\n"
        stash=set(self.out.iterdir())
        r=subprocess.run([str(binary),"mcp","--assets",str(self.assets),"--outputs",str(self.out)],
                         input=wire,capture_output=True,text=True,check=True,timeout=24)
        replies=[y["result"]for y in map(json.loads,r.stdout.splitlines())if y["id"]==2]
        assert len(replies)==1,replies
        row=replies[0]
        if reason is not None:
            assert row["isError"] and reason in row["content"][0]["text"],(reason,row)
            assert stash==set(self.out.iterdir())
            return row["content"][0]["text"]
        assert not row["isError"],row
        return row["structuredContent"]

    def render(self,bin,body,fmt="pcm24",channels=2,stems=None):
        d=self.rpc(bin,"eval",{"recipe":body,"format":fmt,"channels":channels,"stems":stems or STEMS})
        out={}
        for item in d["stems"]:
            p=self.out/item["artifact"]
            out[item["bus"]]=p.read_bytes()
            p.unlink()
        return out

    def cli(self,bin,body):
        self.put("S.nora",body)
        p=self.out/"S.wav"
        r=subprocess.run([str(bin),"eval","S.nora","--format","pcm24","--out",str(p)],cwd=self.assets,capture_output=True,text=True,timeout=24)
        assert r.returncode==0,r.stderr
        got=p.read_bytes();p.unlink();(self.assets/"S.nora").unlink()
        return got

def generated(r):
    values=[]
    for i in range(FRAMES):
        center=round(4153*math.sin(math.tau*i*417/RATE))
        side=round(2783*math.sin(math.tau*i*2093/RATE))
        values.extend((center+side,center-side))
    with wave.open(str(r.assets/"Crowd.wav"),"wb") as w:
        w.setparams((2,2,RATE,0,"NONE",""))
        w.writeframes(struct.pack(f"<{len(values)}h",*values))
    with wave.open(str(r.assets/"Bed.wav"),"wb")as w:
        w.setparams((1,2,RATE,0,"NONE",""))
        d=[(i*173)%2781-1390 for i in range(13531)]
        w.writeframes(struct.pack(f"<{len(d)}h",*d))
    return "layer Crowd.wav 0 1000 0 0 bus=Crowd\n","layer Bed.wav 2203 780 0 84 bus=Bed\n"

def reference(rows,points):
    at=0
    result=[]
    for i,(l,r)in enumerate(rows):
        while at+1<len(points)and i>=points[at+1][0]:at+=1
        t0,p0=points[at]
        if at+1==len(points):w=p0/1000
        else:
            t1,p1=points[at+1]
            w=(p0+(p1-p0)*(i-t0)/(t1-t0))/1000
        mid=(l+r)*.5
        side=.5*(l-r)*w
        result.append((mid+side,mid-side))
    return result

def measure(r,new,old,front,bed,stock_only=False):
    old_root=f"mix {RATE} {FRAMES}\nbus Crowd master\nbus Bed master\n"
    defs=curve("Approach",POINTS)
    orig=old_root+defs+front+bed
    match=r.render(old,orig)
    in_flt=r.render(old,orig,"float32")["Crowd"]
    mono=r.render(old,orig,"float32",1,["Crowd"])["Crowd"]
    mono16=r.render(old,orig,"pcm24",1,["Crowd"])["Crowd"]
    spatial=r.render(old,orig+"effect Crowd spatial 0 1\n")
    assert match["Bed"]==spatial["Bed"]
    assert all(l==rr for l,rr in pair(spatial["Crowd"],"pcm24"))
    assert any(l!=rr for l,rr in pair(match["Crowd"],"pcm24"))
    # Independent, existing native workaround:
    # W*stereo + (1-W)*the native mono derivative, preserving the center.
    (r.assets/"RenderedCenter.wav").write_bytes(mono)
    old_folders=(old_root+"bus StereoPart Crowd\nbus MidPart Crowd\n"+defs+
                 curve("CenterShare",[(i,1000-v)for i,v in POINTS]))
    old_route=(old_folders+front.replace("bus=Crowd","bus=StereoPart")+bed+
               "layer RenderedCenter.wav 0 1000 0 0 bus=MidPart\n"
               "effect StereoPart gain_curve Approach\neffect MidPart gain_curve CenterShare\n")
    # Stereo, phase-safe positive weights for the 0.42-to-1.0 example.
    old_mix=r.render(old,old_route)
    assert old_mix["Bed"]==match["Bed"]
    math_reference=reference(pair(in_flt,"float32"),POINTS)
    delta_old=diff(pair(old_mix["Crowd"],"pcm24"),math_reference)*(1<<23)
    assert delta_old<=1.1,(delta_old,sha(old_mix["Crowd"]))
    (r.assets/"RenderedCenter.wav").unlink()
    expr=orig+"effect Crowd width curve=Approach\n"
    report={"old_elf":sha(old.read_bytes()),"native_existing_spatial_folds_the_stereo_side_to_zero":True,
            "old_explicit_two_stage_workaround_PCM24_max_counts":delta_old,
            "old_workaround_crowd_sha":sha(old_mix["Crowd"]),
            "old_independent_mono_print_bytes":len(mono),"old_bed_sha":sha(match["Bed"]),
            "existing_native_workaround_uses_two_audio_renders":True,
            "stock_controls_only":stock_only}
    if stock_only or sha(new.read_bytes())!=sha(old.read_bytes()):
        report["old_nora_rejects_width"]=r.rpc(old,"preflight",{"recipe":expr},"expected lowpass")
    if stock_only:return report

    got=r.render(new,expr)
    assert r.cli(new,expr)==got["master"]
    assert r.render(new,expr)==got
    err=diff(pair(got["Crowd"],"pcm24"),math_reference)*(1<<23)
    ref_err=diff(pair(got["Crowd"],"pcm24"),pair(old_mix["Crowd"],"pcm24"))*(1<<23)
    assert err<=1.1 and ref_err<=1.1,(err,ref_err)
    assert got["Bed"]==match["Bed"]
    assert r.render(new,expr,"pcm24",1,["Crowd"])["Crowd"]==mono16
    assert r.render(new,orig+"effect Crowd width 1000\n")==match
    assert all(l==rr for l,rr in pair(r.render(new,orig+"effect Crowd width 0\n")["Crowd"],"pcm24"))
    widened=r.render(new,orig+"effect Crowd width 1300\n")["Crowd"]
    assert diff(pair(widened,"pcm24"),reference(pair(in_flt,"float32"),[(0,1300)]))*(1<<23)<=1.1
    assert pcm(got["Crowd"])[108887*6:]==pcm(match["Crowd"])[108887*6:]
    old_stereo=pair(match["Crowd"],"pcm24")
    current_stereo=pair(got["Crowd"],"pcm24")
    wider_stereo=pair(widened,"pcm24")
    def side_energy(rows,first,end):
        return sum((l-rr)**2 for l,rr in rows[first:end])
    exact_side_db=[]
    for first,end,scale,rows in (
        (4096,16000,.42,current_stereo), (90000,94000,.62,current_stereo),
        (4096,16000,1.3,wider_stereo)):
        before,after=side_energy(old_stereo,first,end),side_energy(rows,first,end)
        assert before>1e-12 and after>1e-12,(before,after)
        measured=10*math.log10(after/before)
        assert abs(measured-20*math.log10(scale))<.0005,(measured,scale)
        exact_side_db.append(dict(first=first,end=end,scale=scale,measured_db=measured))
    report["native_side_gain_db"]=exact_side_db
    r.put("Stereo.nore","effect 1\nwidth curve=Approach\n")
    assert r.rpc(new,"inspect",{"asset":"Stereo.nore"})["width_curves"]==["Approach"]
    assert r.render(new,orig+"effect Crowd preset Stereo.nore\n")==got
    r.put("Width.nore","effect 1\nmacro amount 1300 0 2000\nwidth $amount\n")
    assert r.render(new,orig+"effect Crowd preset Width.nore amount=1300\n")["Crowd"]==widened
    for statement,reason in [
         ("width 4001","must be 0..4000"),("width -1","must be 0..4000"),
         ("width curve=Missing","unknown stereo width curve"),
         ("width 0.6","must be 0..4000"),("width 1000 extra","expected lowpass")]:
        for cmd in ("preflight","eval"):r.rpc(new,cmd,{"recipe":orig+"effect Crowd "+statement+"\n"},reason)
    assert not list(r.out.iterdir())
    report.update(cand_elf=sha(new.read_bytes()),candidate_one_audio_render=True,native_candidate_pcm24_oracle_max_counts=err,
                  candidate_old_explicit_reference_max_counts=ref_err,candidate_actual_mono_pcm24_exact=True,
                  protected_other_tap_unchanged=True,native_preset_cli_mcp_exact=True,untouched_tail_exact=True)
    return report

def generated_contract(rig,exe,front,bed):
    graph=f"mix {RATE} {FRAMES}\nbus Crowd master\nbus Bed master\n"
    authored=[(0,420),(128,420),(512,1000),(768,1000),(960,620),(1152,620),(1472,1000),(1800,1000)]
    def tick_map(t): return t*50 if t<384 else 19200+(t-384)*125//2
    anchors=[(tick_map(t),w) for t,w in authored]
    assert anchors[-1][0]<FRAMES
    clock="clock 480\ntempo 0 500000us\ntempo 384 625000us\n"
    moving=graph+clock+curve("T unit=tick",authored)+front+bed+"effect Crowd width curve=T\n"
    manual=graph+clock+curve("T",anchors)+front+bed+"effect Crowd width curve=T\n"
    plain=graph+front+bed
    dry=rig.render(exe,plain)
    got=rig.render(exe,moving)
    assert rig.render(exe,manual)==got and got["Crowd"]!=dry["Crowd"]
    assert got["Bed"]==dry["Bed"] and rig.render(exe,plain+"effect Bed width 4000\n")==dry
    for variant,expected in (("width 1000",dry),("width curve=Identity",dry)):
        assert rig.render(exe,graph+"curve Identity 0:1000 8192:1000\n"+front+bed+
                          "effect Crowd "+variant+"\n")==expected
    mono=rig.render(exe,moving,"pcm24",1,["Crowd"])["Crowd"]
    assert mono==rig.render(exe,plain,"pcm24",1,["Crowd"])["Crowd"]
    cached=rig.rpc(exe,"batch",{"recipes":[moving,manual],"format":"pcm24"})
    takes=cached["takes"]
    assert len(takes)==2 and all("error" not in x for x in takes),takes
    for take in takes:
        p=rig.out/take["artifact"]
        assert p.read_bytes()==got["master"]
        p.unlink()
    assert not list(rig.out.iterdir())
    return dict(beat_anchored_same_as_absolute=True,linked_mono_unchanged=True,
                dual_mono_max_width_unchanged=True,dense_and_stream_same=True,
                both_unity_forms_exact=True,declared_curve_protected_bed_sha=sha(got["Bed"]))


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--nora",type=Path,default=os.environ.get("NORA"))
    p.add_argument("--baseline",type=Path);p.add_argument("--stock-controls-only",action="store_true");a=p.parse_args()
    if not a.nora:p.error("set NORA or pass --nora")
    n=a.nora.resolve()
    old_arg=a.baseline or (Path(os.environ["NORA_WIDTH_BASELINE"]) if os.environ.get("NORA_WIDTH_BASELINE") else None)
    o=old_arg.resolve() if old_arg else n
    if old_arg and not a.stock_controls_only and sha(n.read_bytes()) == sha(o.read_bytes()):
        p.error("candidate and baseline must be distinct native binaries")
    with tempfile.TemporaryDirectory(prefix="nora-stereo-width-generated-")as d:
        r=Rig(Path(d))
        front,bed=generated(r)
        report=measure(r,n,o,front,bed,a.stock_controls_only)
        for k,v in GENERATED_GOLDEN.items():assert report[k]==v,(k,report[k],v)
        report["independent_old_wave_golden_verified"]=True
        report["distinct_old_native_exercised"]=bool(old_arg and sha(o.read_bytes())!=sha(n.read_bytes()))
        if not a.stock_controls_only:report["native_clock_and_dual_mono"]=generated_contract(r,n,front,bed)
        print(json.dumps(report,indent=2))
