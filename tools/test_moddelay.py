#!/usr/bin/env python3
"""Full-state modulated delay contract; NORA=/abs/path python3 tools/test_moddelay.py."""
import io
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import wave
import struct

ROOT=Path(__file__).resolve().parents[1]
NORA=str(Path(os.environ["NORA"]).resolve())
RATE=48000
FRAME=146113
RECIPE=f"mix {RATE} {FRAME}\nlayer wave.wav 0 1000 0 0\n"
CHORUS=[18000,2200,430,0,360,90]
FLANGER=[2400,2100,180,620,520,0]
MCP_FIELDS=["center_us","depth_us","rate_mhz","feedback_milli","wet_milli","spread_deg"]

def spec(values):
    return RECIPE+"effect master moddelay "+" ".join(map(str,values))+"\n"

def independently_modulate(source, params):
    center, depth, rate, fb, wet, spread=params
    history=[[],[]]
    for i,(x0,x1) in enumerate(source):
        row=[]
        for ch,x in enumerate((x0,x1)):
            pos=(center+depth*math.sin(2*math.pi*(i*rate/48000000+spread*ch/360)))*0.048
            whole=int(pos)
            mix=pos-whole
            tap=i-whole
            recent=history[ch][tap] if tap>=0 else 0.0
            older=history[ch][tap-1] if tap>0 else 0.0
            delayed=recent*(1-mix)+older*mix
            gain=fb/1000
            weight=wet/1000
            history[ch].append(x+gain*delayed)
            row.append(x*(1-weight)+delayed*weight*(1-abs(gain)))
        yield row

def assert_audio(blob, source, params):
    with wave.open(io.BytesIO(blob),"rb") as wav:
        assert wav.getframerate()==RATE and wav.getsampwidth()==2 and wav.getnchannels()==2
        assert wav.getnframes()==len(source)
        actual=list(struct.iter_unpack("<hh",wav.readframes(FRAME)))
    for i,(seen,ref) in enumerate(zip(actual,independently_modulate(source,params))):
        assert max(abs(a-b) for a,b in zip(seen,ref)) <= .5001,(i,seen,ref)

def main():
    with tempfile.TemporaryDirectory(prefix="nora-moddelay-") as d:
        a,o=Path(d)/"assets",Path(d)/"out"
        a.mkdir();o.mkdir()
        source=[(int(5700*math.sin(i*2*math.pi*739/RATE)),int(4600*math.sin(i*2*math.pi*887/RATE))) for i in range(FRAME)]
        with wave.open(str(a/"wave.wav"),"wb") as w:
            w.setparams((2,2,RATE,0,"NONE",""))
            w.writeframes(b"".join(struct.pack("<hh",*t) for t in source))
        with subprocess.Popen([NORA,"mcp","--assets",str(a),"--outputs",str(o),"--writable-assets"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as p:
            n=0
            def rpc(m,args):
                nonlocal n
                n+=1
                p.stdin.write(json.dumps(dict(jsonrpc="2.0",id=n,method=m,params=args))+"\n")
                p.stdin.flush()
                r=json.loads(p.stdout.readline())
                assert r["id"]==n and "error" not in r,r
                return r["result"]
            def call(t,bad=False,**kw):
                current=set(o.iterdir()) if bad else None
                ans=rpc("tools/call",dict(name="nora_"+t,arguments=kw))
                assert ans["isError"]==bad,(t,ans)
                if bad:assert set(o.iterdir())==current
                return ans.get("structuredContent")
            def read(out):
                path=o/out["artifact"]
                bytes_=path.read_bytes()
                path.unlink()
                return bytes_
            def render(recipe,fmt="pcm16"):
                return read(call("eval",recipe=recipe,format=fmt))

            rpc("initialize",dict(protocolVersion="2025-11-25"))
            schema=next(x for x in rpc("tools/list",{})["tools"] if x["name"]=="nora_sweep")
            assert all(f in json.dumps(schema) for f in MCP_FIELDS)
            for params,label in [(CHORUS,"Chorus"),(FLANGER,"Flanger")]:
                file=label+".nore"
                read_spec=(ROOT/"examples"/file).read_text()
                call("library",action="create",name=file,text=read_spec)
                assert call("inspect",asset=file)["stages"] == ["moddelay"]
                rack=RECIPE+f"effect master preset {file}\n"
                for fmt in ("pcm16","pcm24","float32"):
                    standard=render(spec(params),fmt)
                    assert standard==render(rack,fmt)
                    if fmt=="pcm16": assert_audio(standard,source,params)
                    result=call("batch",recipes=[rack,spec(params)],format=fmt)
                    assert all(read(i)==standard for i in result["takes"])
                    target=o/"dense.wav"
                    (a/"Case.nora").write_text(rack)
                    subprocess.run([NORA,"eval","Case.nora","--format",fmt,"--out",str(target)],
                                   cwd=a,check=True,capture_output=True)
                    assert target.read_bytes()==standard
                    target.unlink()
                    (a/"Case.nora").unlink()

            bypass=CHORUS.copy()
            bypass[4]=0
            for fmt in ("pcm16","pcm24","float32"): assert render(RECIPE,fmt)==render(spec(bypass),fmt)
            assert render(spec([3125,0,1,0,1000,359]))==render(RECIPE+"effect master delay 150 150\n")
            params=[dict(bus="master",effect=0,field=f) for f in MCP_FIELDS]
            choices=[CHORUS,FLANGER,bypass,[3700,1300,880,-320,290,160]]
            takes=call("sweep",recipe=spec(CHORUS),vary=params,variants=choices,format="pcm24")["takes"]
            for take,expected in zip(takes,choices): assert read(take)==render(spec(expected),"pcm24")
            for invalid in ([245,121,420,0,600,0],[70000,35000,300,0,200,0],
                            [50000,49000,20000,0,1000,90],[3125,0,0,0,1000,0],
                            [1000,0,1,901,0,0],[1000,0,1,-901,0,0],
                            [1000,0,1,0,1001,0],[1000,0,1,0,0,360]):
                assert not call("preflight",True,recipe=spec(invalid))["ok"]
                call("eval",True,recipe=spec(invalid))
                call("sweep",True,recipe=spec(CHORUS),vary=params,variants=[CHORUS,invalid])
            p.stdin.close()
            assert p.wait(10)==0
    print("moddelay: static and dry null, exact native block/format parity, independently derived chorus/flanger, coupled sweep rejection")

if __name__=="__main__":
    main()

