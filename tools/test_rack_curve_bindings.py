#!/usr/bin/env python3
"""Generated-only check of typed effect-rack controls; needs no external audio."""
from pathlib import Path
import hashlib, json, math, os, struct, subprocess, tempfile, wave

RATE=48000
FRAMES=25033
STEMS=["master","Verse","Reply","Protected"]
TOP=f"mix {RATE} {FRAMES}\nbus Verse master\nbus Reply master\nbus Protected master\n"
CURVES=("clock 480\n"
        "tempo 0 120\n"
        "tempo 144 90\n"
        "curve Opens unit=tick 0:0 40:0 119:780 160:101 211:1000 245:1000 313:0\n"
        "curve Closes 0:0 4350:0 5655:120 8012:800 9750:300 17781:600 24077:0\n"
        "curve Wide 0:1000 4801:1180 13301:1420 22001:1000\n"
        "curve Near 0:1000 6503:420 14737:520 23003:1000\n"
        "curve Hot 0:2001\n"
        "curve 123 0:0 16000:900\n")
HEADER="effect 1\nmacro Wet 700 0 1000\n"
LOW="lowpass 760 0.707 5400 cutoff_curve="
PHASE="phaser 430 1740 713 $Wet 90 wet_curve="
CHORUS="moddelay 18000 2200 713 -150 $Wet 50 wet_curve="
WIDTH="width curve="
TYPE=HEADER+"curve_macro Motion\ncurve_macro Spread\n"+LOW+"$Motion\n"+PHASE+"$Motion\n"+CHORUS+"$Motion\n"+WIDTH+"$Spread\n"
PARAMS=[("Verse","Opening.nore","Opens","Wide","730"),
        ("Reply","Closing.nore","Closes","Near","520")]

def sha(data):
    return hashlib.sha256(data).hexdigest()

class Rig:
    def __init__(self,root):
        self.assets=root/"assets"
        self.out=root/"out"
        for d in (self.assets,self.out):
            d.mkdir()

    def put(self,name,text):
        (self.assets/name).write_bytes(text.encode("utf-8"))

    def rpc(self,exe,method,args,error=None,writable=False,trace=None):
        req={"jsonrpc":"2.0","id":2,"method":"tools/call",
             "params":{"name":"nora_"+method,"arguments":args}}
        startup=({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
                  "protocolVersion":"2025-11-25","capabilities":{},
                  "clientInfo":{"name":"rack-curve-check","version":"1"}}},
                 {"jsonrpc":"2.0","method":"notifications/initialized"})
        b=lambda obj: json.dumps(obj,separators=(",",":"))+"\n"
        cmd=[str(exe),"mcp","--assets",str(self.assets),"--outputs",str(self.out)]
        if writable:
            cmd.append("--writable-assets")
        existing={q.name for q in self.out.iterdir()}
        p=subprocess.run(cmd,input="".join(map(b,(*startup,req))),capture_output=True,text=True,
                         timeout=20,check=True)
        lines=[s for s in p.stdout.splitlines(keepends=True) if s.strip()]
        reply=[(row,json.loads(row)) for row in lines if json.loads(row).get("id")==2]
        assert len(reply)==1,(p.stdout,p.stderr)
        response=reply[0][1]["result"]
        if trace is not None:
            trace.append((len(b(req).encode("utf-8")),len(reply[0][0].encode("utf-8"))))
        if error is not None:
            assert response["isError"],response
            msg=response["content"][0]["text"]
            assert error in msg,(error,msg)
            assert {q.name for q in self.out.iterdir()}==existing
            return msg
        assert not response["isError"],response
        return response["structuredContent"]

    def render(self,exe,recipe,trace=None):
        got=self.rpc(exe,"eval",{"recipe":recipe,"format":"pcm24","stems":STEMS},trace=trace)
        data={}
        for stem in got["stems"]:
            f=self.out/stem["artifact"]
            data[stem["bus"]]=f.read_bytes()
            f.unlink()
        assert list(data)==STEMS
        return data

    def command(self,exe,recipe):
        self.put("Render.nora",recipe)
        out=self.out/"command.wav"
        p=subprocess.run([str(exe),"eval","Render.nora","--out",str(out),"--format","pcm24"],
                         cwd=self.assets,capture_output=True,text=True,timeout=20)
        assert p.returncode==0,p.stderr
        wav=out.read_bytes()
        out.unlink()
        (self.assets/"Render.nora").unlink()
        return wav

def make_literal(curve,width):
    return HEADER+LOW+curve+"\n"+PHASE+curve+"\n"+CHORUS+curve+"\n"+WIDTH+width+"\n"

def setup_racks(r):
    for _bus,name,curve,width,_wet in PARAMS:
        r.put(name,make_literal(curve,width))
    r.put("OpeningSwapped.nore",make_literal("Closes","Wide"))
    r.put("ClosingSwapped.nore",make_literal("Opens","Near"))
    r.put("Gain.nore","effect 1\ncurve_macro Shape\ngain_curve $Shape\n")

def use(mode):
    s=""
    for i,(bus,name,curve,width,wet) in enumerate(PARAMS):
        if mode in ("typed_swapped","literal_swapped"):
            curve=PARAMS[1-i][2]
        if mode=="literal_swapped":
            name=name.replace(".nore","Swapped.nore")
        if mode.startswith("typed"):
            s+="effect "+bus+" preset Motion.nore Motion="+curve+" Spread="+width+" Wet="+wet+"\n"
        elif mode.startswith("literal"):
            s+="effect "+bus+" preset "+name+" Wet="+wet+"\n"
        else:
            for opcode in (LOW+curve,PHASE+curve,CHORUS+curve,WIDTH+width):
                s+="effect "+bus+" "+opcode.replace("$Wet",wet)+"\n"
    return s

def gen_audio(r):
    for name,base in (("Take.wav",330),("Guard.wav",510)):
        blob=bytearray()
        for i in range(22051):
            a=math.tau*i/RATE
            l=round(3100*math.sin(a*base)+2150*math.sin(a*2750)+1100*math.sin(a*4170))
            rr=round(2900*math.sin(a*(base+31))+1700*math.sin(a*3100)-1300*math.sin(a*5050))
            blob+=struct.pack("<hh",l,rr)
        with wave.open(str(r.assets/name),"wb") as f:
            f.setparams((2,2,RATE,0,"NONE",""))
            f.writeframes(blob)
    return (TOP+CURVES+
        "layer Take.wav 601 800 0 30 in=500 out=21800 bus=Verse\n"
        "layer Take.wav 2264 740 0 40 in=290 out=21991 bus=Reply\n"
        "layer Guard.wav 2001 420 50 50 in=0 out=19200 bus=Protected\n")

def positive(r,exe,old,body):
    setup_racks(r)
    book={}
    lit=use("literal")
    typed=use("typed")
    def take(label,bin,lines):
        counters=[]
        wave=r.render(bin,body+lines,trace=counters)
        book[label]=counters[0]
        return wave
    truth=take("literal",old,lit)
    inline=take("inline",old,use("inline"))
    dry=take("dry",old,"")
    assert truth==inline
    assert truth["Verse"]!=dry["Verse"] and truth["Reply"]!=dry["Reply"]
    assert truth["Protected"]==dry["Protected"]
    if old!=exe:
        r.rpc(old,"preflight",{"recipe":body+lit.replace("Wet=730","Wet=730 Motion=Opens",1)},
              "unknown effect macro override")
        assert r.render(exe,body+lit)==truth
    wr=r.rpc(exe,"library",{"action":"create","name":"Motion.nore","text":TYPE},writable=True)
    assert (r.assets/"Motion.nore").read_bytes()==TYPE.encode("utf-8")
    assert wr.get("name")=="Motion.nore",wr
    got=take("shared",exe,typed)
    assert got==truth
    assert r.command(exe,body+typed)==got["master"]
    swap=take("shared_swapped",exe,use("typed_swapped"))
    assert swap==take("literal_swapped",old,use("literal_swapped"))
    assert swap["Verse"]!=got["Verse"] and swap["Reply"]!=got["Reply"] and swap["Protected"]==got["Protected"]
    one=typed.replace("Motion=Closes","Motion=Opens")
    changed=take("one_scope_change",exe,one)
    assert changed["Verse"]==got["Verse"] and changed["Reply"]==swap["Reply"] and changed["Protected"]==got["Protected"]
    gain="effect Verse preset Gain.nore Shape=123\n"
    assert r.render(exe,body+gain)==r.render(old,body+"effect Verse gain_curve 123\n")
    inspect=r.rpc(exe,"inspect",{"asset":"Motion.nore"})
    assert inspect["curve_macros"]==["Motion","Spread"]
    assert inspect["macros"]==[{"name":"Wet","default":700,"min":0,"max":1000}]
    assert inspect["sources"]==[] and not any(k in inspect for k in ("wet_curves","cutoff_curves","width_curves"))
    literal_inspect=r.rpc(exe,"inspect",{"asset":"Opening.nore"})
    assert literal_inspect==r.rpc(old,"inspect",{"asset":"Opening.nore"})
    assert literal_inspect["wet_curves"]==["Opens"] and literal_inspect["cutoff_curves"]==["Opens"]
    assert literal_inspect["width_curves"]==["Wide"] and "curve_macros" not in literal_inspect
    return {"prior_native_distinct":old!=exe,"literal_inline_shared_PCM24_identical":True,
            "sha256":{name:sha(wav) for name,wav in got.items()},
            "only_reply_changes_when_only_reply_curve_changes":True,"protected_stem_exact":True,
            "literal_rack_count":2,"shared_rack_count":1,
            "old_descriptor_plus_use_bytes":sum(len(make_literal(c,w).encode("utf-8")) for _,_,c,w,_ in PARAMS)+len(lit.encode("utf-8")),
            "typed_descriptor_plus_use_bytes":len(TYPE.encode("utf-8"))+len(typed.encode("utf-8")),
            "mcp_request_reply_bytes":book,"consistent_CLI_and_MCP":True,"library_create_and_typed_inspect":True}

def negatives(r,exe,body):
    lit=use("typed")
    rejects=[
        (lit.replace(" Motion=Opens","",1),"recipe curve for every curve macro"),
        (lit.replace(" Spread=Wide","",1),"recipe curve for every curve macro"),
        (lit.replace("Motion=Opens","Motion=Missing",1),"unknown lowpass cutoff curve"),
        (lit.replace("Motion=Opens","Motion=Hot",1),"lowpass cutoff curve values must be 0..1000"),
        (lit.replace("Motion=Opens","Motion=Opens Motion=Closes",1),"duplicate effect macro override"),
        (lit.replace("Motion=Opens","Motion=../Opens",1),"must name a recipe curve"),
        (lit.replace("Wet=730","Wet=Opens",1),"require finite numbers"),
        (lit.replace("Wet=730","Wet=1001",1),"effect macro override outside declared range"),
    ]
    for recipe,expected in rejects:
        for tool in ("preflight","eval"):
            r.rpc(exe,tool,{"recipe":body+recipe},expected)
    bad_rack=[
        ("curve_macro Motion\nlowpass $Motion .707\n","named curve field"),
        ("curve_macro Motion\ngate -24 -35 32 30 100 80 key=$Motion\n","named curve field"),
        ("macro Motion 1 0 2\nwidth curve=$Motion\n","numeric field"),
        ("macro Motion 1 0 2\ncurve_macro Motion\ngain_curve $Motion\n","duplicate effect macro"),
        ("curve_macro Motion\nwidth 540\n","unused effect macro"),
        ("width 540\ncurve_macro Motion\n","declare macros before effect stages"),
        ("curve_macro ../Motion\nwidth curve=$../Motion\n","effect macro names use"),
    ]
    for i,(text,expected) in enumerate(bad_rack):
        name="Bad"+str(i)+".nore"
        r.rpc(exe,"library",{"action":"create","name":name,"text":"effect 1\n"+text},expected,writable=True)
        assert not (r.assets/name).exists()
    # With 15 literal one-curve stages and 1 required curve, the internal
    # scratch name must find a free slot without colliding with author names.
    names=["nora_inspect_curve"]+["nora_inspect_"+str(i) for i in range(14)]
    r.put("Max.nore","effect 1\ncurve_macro Motion\n"+"".join("width curve="+name+"\n" for name in names)+"width curve=$Motion\n")
    edge=r.rpc(exe,"inspect",{"asset":"Max.nore"})
    assert edge["curve_macros"]==["Motion"] and edge["width_curves"]==names
    assert not list(r.out.iterdir())
    return {"negative_cases_no_artifacts":len(rejects)*2+len(bad_rack),"all_16_original_slots_admitted":True}

if __name__=="__main__":
    exe=Path(os.environ["NORA"]).resolve()
    target=os.environ.get("NORA_RACK_BASELINE")
    old=Path(target).resolve() if target else exe
    if target:
        assert sha(exe.read_bytes())!=sha(old.read_bytes()),"baseline must be distinct"
    with tempfile.TemporaryDirectory(prefix="nora-rack-curves-generated-") as d:
        r=Rig(Path(d))
        body=gen_audio(r)
        print(json.dumps({**positive(r,exe,old,body),**negatives(r,exe,body)},indent=2))
