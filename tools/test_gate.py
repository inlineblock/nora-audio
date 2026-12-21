#!/usr/bin/env python3
"""Generated scope gate, no external assets: NORA=/path/to/nora python3 -B tools/test_gate.py."""
from pathlib import Path
import hashlib,json,math,os,struct,subprocess,tempfile,wave

RATE=48000
STEMS=["master","Key","Return","Guard"]
FLOOR=.2
OPEN=-18.0
CLOSE=-24.0
ATTACK,HOLD,RELEASE=32,90,170

def sha(b):
    return hashlib.sha256(b).hexdigest()

def pcm(w):
    assert w[:4]==b"RIFF" and w[8:12]==b"WAVE"
    p=12
    while p+8<=len(w):
        n=int.from_bytes(w[p+4:p+8],"little")
        if w[p:p+4]==b"data":
            return w[p+8:p+8+n]
        p+=8+n+(n&1)
    raise ValueError("missing WAV data")

def frames(w,fmt):
    return pcm_rows(pcm(w),fmt)

def pcm_rows(blob,fmt):
    if fmt=="float32": return list(struct.iter_unpack("<ff",blob))
    return [(int.from_bytes(blob[i:i+3],"little",signed=True)/(1<<23),
             int.from_bytes(blob[i+3:i+6],"little",signed=True)/(1<<23))
            for i in range(0,len(blob),6)]

class Rig:
    def __init__(self,d):
        self.assets=d/"assets"
        self.out=d/"out"
        self.assets.mkdir()
        self.out.mkdir()

    def rpc(self,exe,name,args,error=None):
        before=set(self.out.iterdir())
        wires=[dict(jsonrpc="2.0",id=1,method="initialize",params={"protocolVersion":"2025-11-25"}),
               dict(jsonrpc="2.0",id=2,method="tools/call",params={"name":"nora_"+name,"arguments":args})]
        run=subprocess.run([str(exe),"mcp","--assets",str(self.assets),"--outputs",str(self.out)],
            text=True,input="\n".join(map(json.dumps,wires))+"\n",capture_output=True,check=True,timeout=25)
        rows=[p["result"] for p in map(json.loads,run.stdout.splitlines()) if p["id"]==2 and "result" in p]
        assert len(rows)==1,run.stdout
        row=rows[0]
        if error:
            assert row["isError"] and error in row["content"][0]["text"],(error,row)
            assert set(self.out.iterdir())==before
            return None
        assert not row["isError"],row
        return row["structuredContent"]

    def consume(self,stems):
        out={}
        for stem in stems:
            p=self.out/stem["artifact"]
            out[stem.get("bus","master")]=p.read_bytes()
            p.unlink()
        return out

    def eval(self,exe,body,fmt="pcm24"):
        return self.consume(self.rpc(exe,"eval",{"recipe":body,"format":fmt,"stems":STEMS})["stems"])

    def cli(self,exe,body):
        src=self.assets/"Recipe.nora"
        out=self.out/"CLI.wav"
        src.write_text(body,encoding="utf-8")
        subprocess.run([str(exe),"eval",src.name,"--out",str(out),"--format","pcm24"],cwd=self.assets,
                       capture_output=True,text=True,check=True,timeout=25)
        b=out.read_bytes()
        src.unlink()
        out.unlink()
        return b

def prefix(n):
    return f"mix {RATE} {n}\nbus Key master\nbus Return master\nbus Guard master\n"

def direct(o=OPEN,c=CLOSE,attack=ATTACK,hold=HOLD,release=RELEASE,floor=200,key=True):
    return f"effect Return gate {o:g} {c:g} {attack} {hold} {release} {floor}"+(" key=Key" if key else "")+"\n"

def independent_envelope(detector,op,cl,attack,hold,release,floor):
    """Derive desired threshold events then analytically sample piecewise ramps."""
    is_open=False
    newer_keep=-1
    events=[]
    for i,(l,r) in enumerate(detector):
        v=max(abs(l),abs(r))
        if v >= (cl if is_open else op):
            newer_keep=i
            if not is_open:
                events.append((i,1.,attack))
                is_open=True
        elif is_open and i-newer_keep>hold:
            events.append((i,floor,release))
            is_open=False
    seq=iter(events)
    event=next(seq,None)
    now=previous=target=floor
    start=-1
    count=0
    gains=[]
    for i in range(len(detector)):
        if event and event[0]==i:
            start,target,count=event
            previous=now
            event=next(seq,None)
        elapsed=i+1-start
        now=target if elapsed>=count else (previous+(target-previous)*elapsed/count)
        gains.append(now)
    return gains,events

def compare(dry_flt,dut_24,key_flt,config):
    op,cl,attack,hold,release,floor=config
    op=10**(op/20)
    cl=10**(cl/20)
    y,g,k=frames(dut_24,"pcm24"),frames(dry_flt,"float32"),frames(key_flt,"float32")
    gains,ev=independent_envelope(k,op,cl,attack,hold,release,floor)
    assert len(y)==len(g)==len(gains)
    err=max(abs(z-a*q) for row,base,q in zip(y,g,gains) for z,a in zip(row,base))*(1<<23)
    assert err<=1.1,err
    return gains,ev,err

def generated(rig):
    n=20033
    detector=[(0,0)]*n
    for a,b,l,r in ((3801,4050,5200,-230),(4050,4300,0,2750),
                    (4417,4600,-120,-6300),(4600,4800,0,-2850),
                    (8391,9194,6300,0),(9194,9391,2500,0)):
        detector[a:b]=[(l,r)]*(b-a)
    texture=[(round(5000*math.sin(i*.057)),round(3000*math.cos(i*.083))) for i in range(n)]
    guard=[(int((371*i)%3331)-1650,)for i in range(n)]
    def write(name,rows):
        channels=len(rows[0])
        with wave.open(str(rig.assets/name),"wb") as w:
            w.setparams((channels,2,RATE,0,"NONE",""))
            values=[v for x in rows for v in x]
            w.writeframes(struct.pack(f"<{len(values)}h",*values))
    write("Key.wav",detector)
    write("Return.wav",texture)
    write("Guard.wav",guard)
    return prefix(n)+("layer Key.wav 0 1000 0 0 bus=Key\n"
                      "layer Return.wav 0 1000 0 0 bus=Return\n"
                      "layer Guard.wav 0 1000 0 0 bus=Guard\n")

def generated_gate(rig,exe,baseline):
    body=generated(rig)
    before=baseline or exe
    raw=rig.eval(before,body)
    raw_flt=rig.eval(before,body,"float32")
    if baseline:
        rig.rpc(baseline,"preflight",{"recipe":body+direct()},"expected lowpass")
        assert raw==rig.eval(exe,body)
    out=rig.eval(exe,body+direct())
    assert out["Guard"]==raw["Guard"] and out["Key"]==raw["Key"]
    assert raw==rig.eval(exe,body+direct(floor=1000))
    conf=(OPEN,CLOSE,ATTACK,HOLD,RELEASE,FLOOR)
    gains,events,err=compare(raw_flt["Return"],out["Return"],raw_flt["Key"],conf)
    assert [i for i,_,_ in events]==[3801,4390,4417,4890,8391,9481],events
    assert gains[3800]==FLOOR and gains[3832]==1.0 and gains[5070]==FLOOR
    assert FRONT_NULL(out["Return"],raw["Return"],3832,4280)
    # Immediate zero floor is pure silence until a real detector crossing.
    instant=rig.eval(exe,body+direct(attack=0,hold=0,release=0,floor=0))
    ib=pcm(instant["Return"])
    assert ib[:3801*6]==b"\0"*(3801*6) and ib[4300*6:4417*6]==b"\0"*(117*6)
    assert FRONT_NULL(instant["Return"],raw["Return"],3801,4300)
    assert instant["Key"]==raw["Key"] and instant["Guard"]==raw["Guard"]
    # Exact fixed-stage equivalence across entry points.
    assert rig.cli(exe,body+direct())==out["master"]
    batch=rig.rpc(exe,"batch",{"recipes":[body+direct()],"format":"pcm24"})
    assert rig.consume(batch["takes"])["master"]==out["master"]
    (rig.assets/"Pulse.nore").write_text(
        "effect 1\nmacro Floor 200 0 1000\ngate -18 -24 32 90 170 $Floor key=Key\n",encoding="utf-8")
    rack=body+"effect Return preset Pulse.nore Floor=200\n"
    assert rig.eval(exe,rack)==out and rig.eval(exe,rack.replace("=200","=1000"))==raw
    # Unkeyed gate detects the current return, not a hidden original key.
    self_gate=rig.eval(exe,body+direct(key=False))
    se,_,self_error=compare(raw_flt["Return"],self_gate["Return"],raw_flt["Return"],conf)
    assert self_gate["Guard"]==raw["Guard"] and self_gate["Key"]==raw["Key"] and self_gate!=out
    assert any(v!=FLOOR for v in se)
    # Closed range, malformed params/key and normal cycle/two-keys guards.
    negatives=[
      (direct(o=-25,c=-24),"close threshold must not exceed open"),
      (direct(o=1),"thresholds must be -90..0"),
      (direct(c=-91),"thresholds must be -90..0"),
      (direct().replace("-18","nan"),"finite effect number"),
      (direct(floor=1001),"gate floor must be 0..1000"),
      (direct().replace(" 32 "," -1 "),"expected nonnegative effect frames"),
      (direct().replace("key=Key","key=Missing"),"unknown key bus"),
      (direct().replace("key=Key","key=Return"),"cycle"),
      ("bus Other master\n"+direct()+"effect Return compressor -18 2 0 0 0 key=Other\n","only one sidechain key bus"),
    ]
    if baseline:
        assert sha(baseline.read_bytes())!=sha(exe.read_bytes())
    for expr,want in negatives:
        for name in ("preflight","eval"):
            rig.rpc(exe,name,{"recipe":body+expr},want)
    assert not list(rig.out.iterdir())
    return {"native":sha(exe.read_bytes()),"independent_old_exercised":bool(baseline),"transition_frames":[i for i,_,_ in events],
            "keyed_pcm24_max_abs_error_counts":err,"unkeyed_pcm24_max_abs_error_counts":self_error,
            "settled_open_bit_exact":True,"bypass_bit_exact":True,"intact_key_guard":True,
            "dense_stream_cli_and_rack_same":True,"negative_cases_no_outputs":len(negatives)*2}

def FRONT_NULL(w,z,lo,hi):
    return pcm(w)[6*lo:6*hi]==pcm(z)[6*lo:6*hi]

if __name__=="__main__":
    exe=Path(os.environ["NORA"]).resolve()
    old=os.environ.get("NORA_GATE_BASELINE")
    baseline=Path(old).resolve() if old else None
    with tempfile.TemporaryDirectory(prefix="nora-gate-generated-") as d:
        print(json.dumps(generated_gate(Rig(Path(d)),exe,baseline),indent=2))
