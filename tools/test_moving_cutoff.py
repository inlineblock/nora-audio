#!/usr/bin/env python3
"""Generated-only native moving lowpass test. The oracle implements the declared cutoff curve independently."""
from pathlib import Path
import hashlib,json,math,os,struct,subprocess,tempfile,wave
RATE,N,LOW,HIGH,Q,GRID=48000,54000,500,4800,.707,128
POINTS=[(0,0),(4501,0),(12431,1000),(20417,1000),(28427,0),(33975,0),(39521,750),(42973,750),(48557,0),(53999,0)]
STEMS=("master","Lead","Bed")
# Pinned independent stationary renders from the previous native filter.
# Every run verifies these generated WAVs without needing the old binary.
GOLDEN={
    "low":"2bfd47fa82869d97a6dca84c540b5a7a0754a047644d22835b0e52983d413b86",
    "high":"c44248e91ba7bb0fcff26edfc939a73d2fefb50096317295b25224d47611bdcb",
    "bed":"f9694d347b5b76018f9002329f243868738e3805ebcfe3c1db0c02e330b7e559",
}

def sha(blob):return hashlib.sha256(blob).hexdigest()

def pcm(wav):
    i=12
    assert wav[:4]==b"RIFF" and wav[8:12]==b"WAVE"
    while i<len(wav):
        n=int.from_bytes(wav[i+4:i+8],"little")
        if wav[i:i+4]==b"data":return wav[i+8:i+8+n]
        i+=8+n+(n%2)
    raise ValueError("missing WAV PCM")

def data(wav,fmt):
    b=pcm(wav)
    if fmt=="float32": sequence=[v for (v,) in struct.iter_unpack("<f",b)]
    else: sequence=[int.from_bytes(b[i:i+3],"little",signed=True)/(1<<23) for i in range(0,len(b),3)]
    return list(zip(sequence[::2],sequence[1::2]))

class Session:
    def __init__(self, root):
        self.assets,self.out=root/"a",root/"o"
        self.assets.mkdir();self.out.mkdir()

    def tool(self, exe,tool,args,bad=None):
        lines=[dict(id=1,jsonrpc="2.0",method="initialize",params={"protocolVersion":"2025-11-25"}),
               dict(id=2,jsonrpc="2.0",method="tools/call",params={"name":"nora_"+tool,"arguments":args})]
        wire="\n".join(json.dumps(r,separators=(",",":")) for r in lines)+"\n"
        before=set(self.out.iterdir())
        run=subprocess.run([str(exe),"mcp","--assets",str(self.assets),"--outputs",str(self.out)],
                           input=wire,timeout=24,check=True,capture_output=True,text=True)
        ret=[r["result"] for r in map(json.loads,run.stdout.splitlines())if r["id"]==2]
        assert len(ret)==1
        r=ret[0]
        if bad is not None:
            assert r["isError"] and bad in r["content"][0]["text"],(bad,r)
            assert set(self.out.iterdir())==before
            return r["content"][0]["text"]
        assert not r["isError"],r
        return r["structuredContent"]

    def render(self, exe,text,fmt="pcm24"):
        reply=self.tool(exe,"eval",{"recipe":text,"format":fmt,"stems":list(STEMS)})
        res={}
        for row in reply["stems"]:
            f=self.out/row["artifact"]
            res[row["bus"]]=f.read_bytes()
            f.unlink()
        assert tuple(res)==STEMS
        return res

    def cli(self,exe,text):
        a=self.assets/"A.nora";a.write_text(text,encoding="utf-8");o=self.out/"A.wav"
        p=subprocess.run([str(exe),"eval",a.name,"--format","pcm24","--out",str(o)],cwd=self.assets,
                         timeout=24,capture_output=True,text=True)
        assert p.returncode==0,p.stderr
        b=o.read_bytes();o.unlink();a.unlink()
        return b

def coeff(rate,hz,q):
    omega=math.tau*hz/rate
    c,alpha=math.cos(omega), math.sin(omega)/(2*q)
    b0=(1-c)/(2*(1+alpha))
    return (b0,2*b0,b0),(-2*c/(1+alpha),(1-alpha)/(1+alpha))

def lattice_params(hz):
    (b0,b1,b2),(a1,a2)=coeff(RATE,hz,Q)
    h1=b1-a1*b0; h2=b2-a1*h1-a2*b0
    k2=a2; k1=a1/(1+k2)
    s1=math.sqrt(1-k1*k1);s2=math.sqrt(1-k2*k2)
    q1=h1/s2;q2=(h2+k1*k2*h1)/(s1*s2)
    return k1,s1,k2,s2,q1*s1-q2*k1,q1*k1+q2*s1,b0

def oracle(raw):
    table=[lattice_params(LOW*(HIGH/LOW)**(i/GRID))for i in range(GRID+1)]
    h=0;k=[(0.0,0.0),(0.0,0.0)];out=[]
    for i,row in enumerate(raw):
        while h+1<len(POINTS) and i>=POINTS[h+1][0]:h+=1
        t0,p0=POINTS[h]
        p=p0 if h+1==len(POINTS) else p0+(POINTS[h+1][1]-p0)*(i-t0)/(POINTS[h+1][0]-t0)
        n=GRID*p/1000
        a=min(GRID-1,int(n)); z=n-a
        k1,s1,k2,s2,c1,c2,b0=[x+(y-x)*z for x,y in zip(table[a],table[a+1])]
        result=[]
        for ch,x in enumerate(row):
            u,v=k[ch]
            result.append(c1*u+c2*v+b0*x)
            f=s2*x-k2*v
            k[ch]=(s1*f-k1*u,k1*f+s1*u)
        out.append(result)
    return out

def lead_body(layer,bed):
    defs="curve Motion "+" ".join(f"{i}:{n}"for i,n in POINTS)+"\n"
    defs+="curve Shut 0:0\ncurve Open 0:1000\ncurve Bad 0:2000\n"
    return f"mix {RATE} {N}\nbus Lead master\nbus Bed master\n"+defs+layer+bed

def generated(session):
    for f,amp in [("Lead.wav",1.0),("Bed.wav",.55)]:
        d=[round(amp*(5421*math.sin(math.tau*i*470/RATE)+3999*math.sin(math.tau*i*3170/RATE)))
           for i in range(N)]
        with wave.open(str(session.assets/f),"wb") as wav:
            wav.setparams((1,2,RATE,0,"NONE",""))
            wav.writeframes(struct.pack(f"<{N}h",*d))
    return lead_body("layer Lead.wav 0 1000 0 0 bus=Lead\n","layer Bed.wav 17 625 -150 2 in=51 out=17741 bus=Bed\n")

def peak_diff(a,b):
    assert len(a)==len(b)
    return max(max(abs(x-y)for x,y in zip(r,s))for r,s in zip(a,b))

def proof(new,baseline,s,body):
    stock=baseline or new
    flat=f"effect Lead lowpass {LOW} {Q}"
    high=f"effect Lead lowpass {HIGH} {Q}\n"
    moving=flat+f" {HIGH} cutoff_curve=Motion\n"
    read=s.render(stock,body,"float32")
    closed=s.render(stock,body+flat+"\n")
    opened=s.render(stock,body+high)
    assert closed["Bed"]==opened["Bed"] and closed["Lead"]!=opened["Lead"]
    measured={"low":sha(closed["Lead"]),"high":sha(opened["Lead"]),"bed":sha(closed["Bed"])}
    assert GOLDEN==measured,(GOLDEN,measured)
    expected=oracle(data(read["Lead"],"float32"))
    smooth_expected_metrics={"relative_stationary_initial_max":peak_diff(expected[:4500],data(closed["Lead"],"pcm24")[:4500]),
                             "relative_stationary_rest_max":peak_diff(expected[51700:],data(closed["Lead"],"pcm24")[51700:]),
                             "relative_stationary_open_max":peak_diff(expected[15500:20300],data(opened["Lead"],"pcm24")[15500:20300])}
    assert max(smooth_expected_metrics.values())<1.1/(1<<23)
    if baseline:
        s.tool(baseline,"preflight",{"recipe":body+moving},"expected lowpass")
    result={"legacy_golden_verified":True,"distinct_legacy_binary_exercised":bool(baseline),
            "stationary_native_endpoints_old":{ "low":sha(closed["Lead"]),"high":sha(opened["Lead"])},
            "analytic_continuous_model_stationary_windows":smooth_expected_metrics,"recorded_or_generated_protected_bed":sha(closed["Bed"])}
    actual=s.render(new,body+moving)
    assert actual["Bed"]==closed["Bed"]
    assert actual["master"]==s.cli(new,body+moving)
    assert s.render(new,body+flat+"\n")==closed
    assert s.render(new,body+moving.replace("=Motion","=Shut"))==closed
    assert s.render(new,body+moving.replace("=Motion","=Open"))==opened
    assert s.render(new,body+moving.replace("4800 cutoff","500 cutoff"))==closed
    other=data(actual["Lead"],"pcm24")
    err=peak_diff(other,expected)*(1<<23)
    assert err<=1.1,err
    assert peak_diff(other,data(closed["Lead"],"pcm24"))>.015
    for i in (4501,20417,33975,42973):
        a=[other[i+1][ch]-other[i][ch]for ch in range(2)]
        b=[expected[i+1][ch]-expected[i][ch]for ch in range(2)]
        assert max(abs(x-y)for x,y in zip(a,b))<=2.2/(1<<23)
    p=s.assets/"Motion.nore"
    p.write_text("effect 1\nmacro high 4800 3500 5000\n"+moving.replace("effect Lead ","").replace("4800","$high"),encoding="utf-8")
    spec=s.tool(new,"inspect",{"asset":"Motion.nore"})
    assert spec["cutoff_curves"]==["Motion"] and spec["sources"]==[],spec
    assert s.render(new,body+"effect Lead preset Motion.nore high=4800\n")==actual
    assert s.render(new,body+moving)==actual
    for expr,reason in [
         (moving.replace("4800 cutoff","400 cutoff"),"must be ordered"),
         (moving.replace("4800 cutoff","24000 cutoff"),"below Nyquist"),
         (moving.replace("0.707","21"),"EQ Q"),
         (moving.replace("=Motion","=Missing"),"unknown lowpass cutoff curve"),
         (moving.replace("=Motion","=Bad"),"0..1000"),
    ]:
        for tool in ("preflight","eval"):
            s.tool(new,tool,{"recipe":body+expr},reason)
    assert not list(s.out.iterdir())
    result.update(candidate=sha(new.read_bytes()),analytic_max_PCM24_counts=err,protected_bed_exact=True,
                  static_legacy_PCM24_exact=True,cli_stream_preset_exact=True,
                  tested_continuous_knot_samples_exact_within_quantization=True,negative_cases_no_artifact=True)
    return result


CONTRACT_FRAMES = 10240
# B crosses the breakpoint at tick64. Old absolute-frame B is an independent oracle.
TICK_CURVE = "curve C unit=tick 0:0 32:0 96:1000 128:1000 170:0\n"
ABS_A = "curve C 0:0 1600:0 4800:1000 6400:1000 8500:0\n"
ABS_B = "curve C 0:0 1600:0 5200:1000 7200:1000 9825:0\n"
SOURCE = (
    "layer Lead.wav 0 1000 0 0 bus=Lead\n"
    "layer Guard.wav 37 700 0 0 bus=Bed\n"
)
ROOT = f"mix {RATE} {CONTRACT_FRAMES}\nbus Lead master\nbus Bed master\nclock 480\ntempo 0 500000us\n"
MOVE = "effect Lead lowpass 500 .707 4800 cutoff_curve=C\n"



def contents(rig, result):
    takes = result["takes"]
    assert len(takes) == 4 and all("artifact" in t and "error" not in t for t in takes), takes
    out = []
    for t in takes:
        file = rig.out / t["artifact"]
        out.append(file.read_bytes())
        file.unlink()
    return out


def render_contract(exe):
    with tempfile.TemporaryDirectory(prefix="nora-cutoff-render-contract-") as temp:
        rig = Session(Path(temp))
        for file, low, high in (("Lead.wav", 470, 3170), ("Guard.wav", 713, 4880)):
            body = [round(2500 * math.sin(math.tau * low * i / RATE)
                          + 2000 * math.sin(math.tau * high * i / RATE)) for i in range(CONTRACT_FRAMES - 37)]
            with wave.open(str(rig.assets / file), "wb") as out:
                out.setparams((1, 2, RATE, 0, "NONE", ""))
                out.writeframes(struct.pack(f"<{len(body)}h", *body))
        base_a, base_b = ROOT, ROOT + "tempo 64 625000us\n"
        recipes = [base_a + TICK_CURVE + SOURCE + MOVE, base_a + ABS_A + SOURCE + MOVE,
                   base_b + TICK_CURVE + SOURCE + MOVE, base_b + ABS_B + SOURCE + MOVE]
        def streamed(script):
            return rig.tool(exe, "eval", {"recipe": script, "format": "pcm16", "stems": list(STEMS)})
        def data(entry):
            return (rig.out / entry["artifact"]).read_bytes()
        replies = [streamed(script) for script in recipes]
        mid = [{r["bus"]: r for r in reply["stems"]} for reply in replies]
        batches = contents(rig, rig.tool(exe, "batch", {"recipes": recipes, "format": "pcm16"}))
        assert [data(x["master"]) for x in mid] == batches
        assert batches[0] == batches[1] and batches[2] == batches[3] and batches[0] != batches[2]
        assert len({sha(data(x["Bed"])) for x in mid}) == 1
        # Crop crosses a real moving section; committing it never resets the
        # existing filter state at the crop's first sample.
        start, count = 3780, 1307
        view = rig.tool(exe, "preview", {"artifact": mid[2]["Lead"]["handle"], "start_frame": start,
             "frame_count": count, "delivery": "artifact"})
        assert view["start_frame"] == start and view["frame_count"] == count
        expected = pcm(data(mid[2]["Lead"]))[4*start:4*(start+count)]
        assert len(expected) == 4*count and pcm(data(view)) == expected
        good_bad = [recipes[0], recipes[2].replace("cutoff_curve=C", "cutoff_curve=Missing")]
        rig.tool(exe, "batch", {"recipes": good_bad, "format": "pcm16"}, "unknown lowpass cutoff curve")
        return {"mcp_single_and_dense_batch_bit_exact_master": True, "absolute_frame_control": True,
              "exact_rendered_crop": True, "protected_neighbor_bit_exact": True,
              "bad_batch_never_publishes_prior_take": True, "wav": [sha(x) for x in batches]}


def main():
    exe=Path(os.environ["NORA"]).resolve()
    old_path=os.environ.get("NORA_CUTOFF_BASELINE")
    baseline=Path(old_path).resolve() if old_path else None
    if baseline and sha(baseline.read_bytes())==sha(exe.read_bytes()):
        raise ValueError("NORA_CUTOFF_BASELINE must be a distinct previous executable")
    with tempfile.TemporaryDirectory(prefix="nora-generated-cutoff-") as d:
        s=Session(Path(d))
        moving=proof(exe,baseline,s,generated(s))
    print(json.dumps({"native_sha256":sha(exe.read_bytes()),"stationary_and_motion":moving,
                      "dense_and_crop":render_contract(exe)},sort_keys=True))


if __name__=="__main__":
    main()
