#!/usr/bin/env python3
"""Generated native controls for one explicitly placed recorded pair."""
import hashlib, json, os, shutil, struct, subprocess, tempfile, wave
from pathlib import Path

STEMS=["master","Lead","Protected"]
LEGACY=("instrument 1\nzone 53 53 53 1 127 HitA.wav\n"
        "zone 53 53 53 1 127 HitB.wav\n")
GENERATED_DECL="transition 53 54 Turn.wav 44100 240 901 2450\n"
TURN_ASSETS=["Ordered.nori","HitA.wav","HitB.wav","Turn.wav"]
FORMAT="pcm24"

def sha(data):
    return hashlib.sha256(data).hexdigest()

def pcm(wav):
    assert wav[:4]==b"RIFF" and wav[8:12]==b"WAVE"
    p=12
    while p+8<=len(wav):
        size=int.from_bytes(wav[p+4:p+8],"little")
        if wav[p:p+4]==b"data": return wav[p+8:p+8+size]
        p+=8+size+(size%2)
    raise AssertionError("missing WAV PCM")

def signal(path,rate,seed,n=3000):
    blob=bytearray()
    for i in range(n):
        # Deterministic integer waveform: both sides, both endpoints,
        # different velocities/alternate values without trig variance.
        l=((i*(173+seed*41))%8173)-4086
        r=((i*(123+seed*67))%7933)-3966
        blob+=struct.pack("<hh",l,r)
    with wave.open(str(path),"wb") as f:
        f.setparams((2,2,rate,0,"NONE",""))
        f.writeframes(blob)

class Rig:
    def __init__(self,root):
        self.root=root
        self.assets=root/"assets"
        self.out=root/"out"
        for folder in (self.assets,self.out): folder.mkdir()

    def put(self,name,text,assets=None): ((assets or self.assets)/name).write_text(text,encoding="utf-8")

    def call(self,exe,tool,params,error=None,assets=None,write=False):
        args=[str(exe),"mcp","--assets",str(assets or self.assets),"--outputs",str(self.out)]
        if write: args.append("--writable-assets")
        requests=[
            {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25",
               "capabilities":{},"clientInfo":{"name":"recorded-transition-check","version":"1"}}},
            {"jsonrpc":"2.0","method":"notifications/initialized"},
            {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"nora_"+tool,"arguments":params}},
        ]
        before={p.name for p in self.out.iterdir()}
        p=subprocess.run(args,input="".join(json.dumps(q,separators=(",",":"))+"\n" for q in requests),
                         text=True,capture_output=True,timeout=25,check=True)
        lines=[json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        replies=[item["result"] for item in lines if item.get("id")==2]
        assert len(replies)==1,(lines,p.stderr)
        reply=replies[0]
        if error is not None:
            assert reply["isError"],reply
            error_text=reply["content"][0]["text"]
            assert error in error_text,(error,error_text)
            assert before=={p.name for p in self.out.iterdir()}
            return error_text
        assert not reply["isError"],reply
        return reply["structuredContent"]

    def lib(self,exe,action,name,assets=None,error=None,write=False,**kwargs):
        return self.call(exe,"library",dict(action=action,name=name,**kwargs),error,assets,write)

    def stems(self,exe,recipe,assets=None):
        x=self.call(exe,"eval",{"recipe":recipe,"format":FORMAT,"stems":STEMS},assets=assets)
        out={}
        for row in x["stems"]:
            f=self.out/row["artifact"]
            out[row["bus"]]=f.read_bytes()
            f.unlink()
        assert list(out)==STEMS
        return out

    def cli(self,exe,recipe):
        self.put("CLI.nora",recipe)
        output=self.out/"command.wav"
        q=subprocess.run([str(exe),"eval","CLI.nora","--out",str(output),"--format",FORMAT],
                         cwd=self.assets,capture_output=True,text=True,timeout=25)
        assert q.returncode==0,q.stderr
        data=output.read_bytes()
        output.unlink()
        (self.assets/"CLI.nora").unlink()
        return data

def intro(rate,frames):
    return f"mix {rate} {frames}\nbus Lead master\nbus Protected master\n"

def geometry(rate,bpm):
    assert bpm in (90,120)
    # At tick 96 with PPQ480, 90 uses the canonical 666667 us quarter;
    # the sub-sample part rounds down at both mix rates below.
    if rate==44100: anchor={90:5880,120:4410}[bpm]
    else: anchor={90:6400,120:4800}[bpm]
    lead=((901-240)*rate+44099)//44100
    return anchor,anchor-lead

def recipes(rate,bpm):
    header=(intro(rate,24533)+f"clock 480\ntempo 0 {bpm}\n"
            "instrument Voice Ordered.nori\nnote Voice 201 53 112 bus=Protected\n")
    footer="note Voice 14381 53 112 bus=Protected\n"
    anchor,begin=geometry(rate,bpm)
    typed=header+"transition Voice 53 54 tick=96 940 37 19:11 bus=Lead\n"+footer
    flag="" if rate==44100 else " resample"
    direct=header.replace("Ordered.nori","Legacy.nori")+f"layer Turn.wav {begin} 940 37 19:11 in=240 out=2450{flag} bus=Lead\n"+footer
    return typed,direct,anchor,begin

def manifest(header,rows):
    return header+"\n"+"".join(row+"\n" for row in sorted(rows.splitlines(),key=lambda row:row.split()[1].lower()))

def archive_gate(r,exe,play,expected):
    source=r.assets
    m=("instrument Ordered.nori\n"
       "sample HitA.wav CC0-1.0 Generated fixture A\n"
       "sample HitB.wav CC0-1.0 Generated fixture B\n"
       "sample Turn.wav CC0-1.0 Generated transition fixture\n")
    miss=m.replace("sample Turn.wav CC0-1.0 Generated transition fixture\n","")
    r.lib(exe,"archive_create","Missing-Transition.norp",write=True,
          text=manifest("pack 2 Missing-Transition 1.0.0",miss),error="missing")
    assert not (source/"Missing-Transition.norp").exists()
    r.put("Score.nora",play)
    p=manifest("pack 2 Transition-Set 1.0.0",m+"sample Spare.wav CC0-1.0 Unselected generated fixture\n")
    project=manifest("project 2 Transition-Score 1.0.0 Score.nora",m+"song Score.nora\n")
    r.lib(exe,"archive_create","Transition-Set.norp",write=True,text=p)
    r.lib(exe,"archive_create","Transition-Score.norie",write=True,text=project)
    selected=r.root/"selected"
    cold=r.root/"cold"
    selected.mkdir();cold.mkdir()
    for name,d in (("Transition-Set.norp",selected),("Transition-Score.norie",cold)):
        shutil.copyfile(source/name,d/name)
    receipt=r.lib(exe,"archive_inspect","Transition-Set.norp",selected)
    kwargs={"members":["Ordered.nori"],"revision":receipt["revision"]}
    want=r.lib(exe,"archive_inspect","Transition-Set.norp",selected,**kwargs)
    assert {row["name"] for row in want["items"]}==set(TURN_ASSETS),want
    installed=r.lib(exe,"archive_import","Transition-Set.norp",selected,write=True,**kwargs)
    assert installed["copied"]==4 and not (selected/"Spare.wav").exists()
    (selected/"Transition-Set.norp").unlink()
    unpack=r.lib(exe,"archive_import","Transition-Score.norie",cold,write=True)
    fresh=cold/unpack["directory"]
    (cold/"Transition-Score.norie").unlink()
    for n in TURN_ASSETS: assert (source/n).read_bytes()==(selected/n).read_bytes()==(fresh/n).read_bytes(),n
    rights=(selected/".nora-source-rights"/"turn.wav").read_text(encoding="utf-8")
    assert "sample Turn.wav CC0-1.0 Generated transition fixture" in rights
    assert r.stems(exe,play,selected)==r.stems(exe,(fresh/"Score.nora").read_text(),fresh)==expected
    return True

def generated(r,exe,old):
    signal(r.assets/"Turn.wav",44100,1)
    signal(r.assets/"HitA.wav",44100,2,372)
    signal(r.assets/"HitB.wav",44100,3,372)
    signal(r.assets/"Spare.wav",44100,4,93)
    r.put("Legacy.nori",LEGACY)
    r.put("Ordered.nori",LEGACY+GENERATED_DECL)
    r.put("Only.nori","instrument 1\n"+GENERATED_DECL)
    info=r.call(exe,"inspect",{"asset":"Only.nori"})
    assert info["zone_count"]==0 and info["transition_count"]==1 and info["next_offset"] is None,info
    results=[]
    for rate,bpm in [(44100,90),(44100,120),(48000,120)]:
        typed,direct,anchor,begin=recipes(rate,bpm)
        before=r.call(old,"preflight",{"recipe":direct,"format":FORMAT})
        after=r.call(exe,"preflight",{"recipe":typed,"format":FORMAT})
        assert before==after,(before,after)
        stems=r.stems(exe,typed)
        assert stems==r.stems(old,direct)
        raw=pcm(stems["Lead"])
        assert not any(raw[:begin*6]) and any(raw[begin*6:(anchor+3)*6])
        if rate==44100:
            cue=typed.replace("transition Voice","cue Marker "+str(anchor)+"\ntransition Voice").replace("tick=96","@Marker")
            assert r.stems(exe,cue)==stems
        results.append({"mix_rate":rate,"tempo_bpm":bpm,"arrival":anchor,"start":begin,
                        "master_sha256":sha(stems["master"]),"same_preflight_cost_as_one_manual_layer":True})
    typed,direct,anchor,begin=recipes(44100,90)
    want=r.stems(old,direct)
    assert r.cli(exe,typed)==want["master"]
    only=typed.replace("instrument Voice Ordered.nori","instrument Voice Only.nori")
    only="\n".join(line for line in only.splitlines() if not line.startswith("note "))+"\n"
    assert r.stems(exe,only)["Lead"]==want["Lead"]
    ordinary=lambda s:"\n".join(line for line in s.splitlines() if not line.startswith(("transition ","layer ")))+"\n"
    stock=r.stems(old,ordinary(direct))
    unmarked=r.stems(exe,ordinary(typed))
    assert stock==unmarked and unmarked["Protected"]==want["Protected"] and not any(pcm(unmarked["Lead"]))
    assert archive_gate(r,exe,typed,want)
    negative=[
        (typed.replace("Voice 53 54","Voice 54 53"),"ordered transition"),
        (typed.replace("Voice 53 54","Voice 53 53"),"two distinct MIDI"),
        (typed.replace("Voice 53 54","Voice 53 55"),"ordered transition"),
        (typed.replace("transition Voice","transition Other"),"instrument alias"),
        (typed.replace("tick=96","1"),"before frame zero"),
        (typed.replace("19:11 bus=Lead","19:11 bus=Unknown"),"layer's bus"),
    ]
    r.put("Rate.nori",LEGACY+GENERATED_DECL.replace("44100","48000"))
    negative.append((typed.replace("Ordered.nori","Rate.nori"),"does not match the opened source"))
    r.put("Range.nori",LEGACY+GENERATED_DECL.replace("2450","9500"))
    negative.append((typed.replace("Ordered.nori","Range.nori"),"outside recording"))
    # Last raw sample maps to the excluded end at 8 kHz. No clip is
    # published because the authored marker would have no rendered sample.
    r.put("Subsample.nori",LEGACY+GENERATED_DECL.replace("901 2450","2449 2450"))
    negative.append((typed.replace("Ordered.nori","Subsample.nori").replace("mix 44100","mix 8000"),
                     "arrival is outside the rendered source span"))
    for recipe,text in negative:
        for tool in ("preflight","eval"): r.call(exe,tool,{"recipe":recipe},error=text)
    for bad,label in [
            (GENERATED_DECL+GENERATED_DECL,"duplicate ordered"),
            (GENERATED_DECL.replace("240 901","901 901"),"IN < ARRIVAL < OUT"),
            (GENERATED_DECL.replace("Turn.wav","../Turn.wav"),"scoped WAV or FLAC"),
            ("voice pluck\n"+GENERATED_DECL,"cannot mix a synth voice"),
            (GENERATED_DECL+"voice pluck\n","cannot mix a synth voice")]:
        p=r.assets/"Invalid.nori";p.write_text("instrument 1\n"+bad)
        r.call(exe,"inspect",{"asset":p.name},error=label)
        p.unlink()
    for field,val in (("start_frame",5112),("source_in_frame",500),("source_out_frame",2000)):
        r.call(exe,"sweep",{"recipe":typed,"format":FORMAT,"vary":[{"layer":1,"field":field}],
                           "variants":[[val]]},error="cannot sweep")
    sweep=r.call(exe,"sweep",{"recipe":typed,"format":FORMAT,"vary":[{"layer":1,"field":"gain_milli"}],
                      "variants":[[940]]})
    f=r.out/sweep["takes"][0]["artifact"]
    assert f.read_bytes()==want["master"]
    f.unlink()
    assert not list(r.out.iterdir())
    return {"renders":results,"ordinary_takes_and_other_stem_exact":True,
            "selected_pack_and_cold_project_exact":True,"whole_recorded_pair_not_auto_legato":True,
            "bounded_sweep_still_controls_gain":True,"no_publish_negative_checks":2*len(negative)+8}

if __name__=="__main__":
    exe=Path(os.environ["NORA"]).resolve()
    prior=os.environ.get("NORA_TRANSITION_BASELINE")
    old=Path(prior).resolve() if prior else exe
    if prior: assert sha(old.read_bytes())!=sha(exe.read_bytes())
    with tempfile.TemporaryDirectory(prefix="nora-recorded-transition-generated-") as d:
        print(json.dumps({"distinct_prior":bool(prior),**generated(Rig(Path(d)),exe,old)},indent=2))
