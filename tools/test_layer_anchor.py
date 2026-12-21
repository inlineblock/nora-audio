#!/usr/bin/env python3
"""Source-only arithmetic oracle, plus generated native test when NORA is allotted."""
import argparse, hashlib, json, math, os, shutil, struct, subprocess, tempfile, wave
from fractions import Fraction
from pathlib import Path

SAMPLE="Recorded.wav"
MIX=7900
SOURCE_RATE=44100
NEG="protected anchor span crosses a crop, fade or crossfade"

def nearest(value):
    return math.floor(value+Fraction(1,2))

def lead(marker,begin,input_rate,output_rate):
    assert marker>=begin
    first=math.ceil(Fraction((marker-begin)*output_rate,input_rate))
    assert Fraction(first*input_rate,output_rate)>=marker-begin
    assert first==0 or Fraction((first-1)*input_rate,output_rate)<marker-begin
    return first

def source_splice(length,input_rate,output_rate):
    # Largest source extent that doesn't overrun the desired output.
    extent=math.floor(Fraction(length*input_rate,output_rate))
    return extent if extent>0 and math.ceil(Fraction(extent*output_rate,input_rate))==length else None

def authored(rate):
    a=nearest(Fraction(rate,20))
    b=nearest(Fraction(rate,10))
    start_a=a-lead(100,0,SOURCE_RATE,rate)
    start_b=b-lead(3000,2600,SOURCE_RATE,rate)
    extent=source_splice(start_b+64-start_a,SOURCE_RATE,rate)
    assert extent is not None and 100+96<extent<2600
    b_len=math.ceil(Fraction((3500-2600)*rate,SOURCE_RATE))
    assert start_a+16+32<=a and a+96<=start_b
    assert start_b+64+32<=b and b+96<=start_b+b_len-16
    return (a,b,start_a,start_b,extent)

def math_check():
    a=nearest(Fraction(44100*535714*480,480*1_000_000))
    b=nearest(Fraction(44100*535714*720,480*1_000_000))
    sa=a-lead(234212,230116,44100,44100)
    sb=b-lead(247412,242804,44100,44100)
    assert (a,b,sa,sb)==(23625,35437,19529,30829)
    assert (a-256,a+1408,b-256,b+1408)==(23369,25033,35181,36845)
    assert source_splice(sb+384-sa,44100,44100)==241800-230116
    assert a+1408<sb and sb+384<b-256
    assert authored(44100)==(2205,4410,2105,4010,1969)
    assert authored(48000)==(2400,4800,2291,4364,1963)
    assert source_splice(2,8000,48000) is None
    assert lead(107,100,44100,8000)==lead(108,100,44100,8000)==2
    checked=0
    for ri in (8000,32000,44100,48000,96000):
        for ro in (8000,32000,44100,48000,96000):
            for n in range(1,130):
                first=lead(100+n,100,ri,ro)
                assert lead(101+n,101,ri,ro)==first
                duration=source_splice(n,ri,ro)
                if duration is None:
                    upper=math.floor(Fraction(n*ri,ro))
                    assert not upper or lead(upper,0,ri,ro)<n
                else:
                    assert lead(duration,0,ri,ro)==n and lead(duration+1,0,ri,ro)>n
                checked+=1
    return {"scope":"arithmetic oracle only, no implementation/runtime invocation",
            "clock_pairs":25,"integer_cases":checked,
            "previous_measured_geometry":dict(target_frames=[a,b],physical_starts=[sa,sb],splice=[sb,sb+384])}

def source_rows(rate):
    a,b,sa,sb,extent=authored(rate)
    header=(f"mix {rate} {MIX}\nclock 480\ntempo 0 120\n"
            "cue First tick=48\ncue Second tick=96\nbus Hits master\n")
    flag="" if rate==SOURCE_RATE else " resample"
    rate_arg="" if rate==SOURCE_RATE else f":{SOURCE_RATE}"
    row=lambda start,tail,first,last: (
        f"layer {SAMPLE} {start} 1000 0 {tail} in={first} out={last} bus=Hits"+flag)
    manual=header+row(sa,"16:0",0,extent)+"\n"+row(sb,"0:16",2600,3500)+" xfade=64\n"
    aligned=(header+row("@First","16:0",0,extent)+f" anchor=100{rate_arg} protect=32:96\n"+
             row("@Second","0:16",2600,3500)+f" xfade=64 anchor=3000{rate_arg} protect=32:96\n")
    assert (a,b)==(sa+lead(100,0,SOURCE_RATE,rate),sb+lead(3000,2600,SOURCE_RATE,rate))
    return manual,aligned

def sample(i):
    # Deliberately unequal stereo channels and one physical onset at each marked source frame.
    extra=6800 if i in (100,3000) else 0
    return ((i*173)%7823-3911+extra,(i*237)%9157-4578-extra)

def write_source(path):
    with wave.open(str(path),"wb") as sink:
        sink.setparams((2,2,SOURCE_RATE,0,"NONE",""))
        sink.writeframes(b"".join(struct.pack("<hh",*sample(i)) for i in range(4000)))

def unpack(path):
    data=path.read_bytes()
    assert data[:4]==b"RIFF" and data[8:12]==b"WAVE"
    k=12
    while k+8<=len(data):
        n=int.from_bytes(data[k+4:k+8],"little")
        if data[k:k+4]==b"data":
            assert n==MIX*6 and len(data[k+8:k+8+n])==n
            return data[k+8:k+8+n]
        k+=8+n+(n%2)
    raise AssertionError("missing PCM24 data")

class Native:
    def __init__(self,exe,root):
        self.exe=exe
        self.root=root
        self.root.mkdir(exist_ok=True)
        self.assets=root/"assets"
        self.output=root/"out"
        self.assets.mkdir()
        self.output.mkdir()
        write_source(self.assets/SAMPLE)

    def call(self,tool,params,assets=None,write=False,error=None,field=None,line=None,no_output=False):
        args=[str(self.exe),"mcp","--assets",str(assets or self.assets),"--outputs",str(self.output)]
        if write: args.append("--writable-assets")
        rows=[
            {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25",
             "capabilities":{},"clientInfo":{"name":"layer-anchor-generated","version":"1"}}},
            {"jsonrpc":"2.0","method":"notifications/initialized"},
            {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"nora_"+tool,"arguments":params}},
        ]
        before={p.name for p in self.output.iterdir()}
        p=subprocess.run(args,input="".join(json.dumps(row,separators=(",",":"))+"\n" for row in rows),
                         text=True,capture_output=True,timeout=10,check=True)
        responses=[j["result"] for j in map(json.loads,p.stdout.splitlines())
                   if j.get("id")==2]
        assert len(responses)==1,(p.stdout,p.stderr)
        result=responses[0]
        if error is not None or no_output:
            assert before=={p.name for p in self.output.iterdir()},p.stdout
        if error is not None:
            assert result["isError"] and error in result["content"][0]["text"],result
            if field is not None:
                diag=result["structuredContent"]
                assert (diag["ok"],diag["line"],diag["field"],diag["error"])==(False,line,field,error),diag
            return
        assert not result["isError"],result
        return result["structuredContent"]

    def eval(self,code=None,assets=None):
        arg={"recipe":code} if code is not None else {"recipe_file":"Score.nora"}
        result=self.call("eval",dict(arg,format="pcm24",channels=2,stems=["master"]),assets=assets)
        assert result["frames"]==MIX and result["channels"]==2 and len(result["stems"])==1,result
        name=result["stems"][0]["artifact"]
        assert Path(name).name==name
        path=self.output/name
        data=unpack(path)
        path.unlink()
        return data

    def cli(self,code):
        recipe=self.assets/"CLI.nora"
        output=self.output/"command.wav"
        recipe.write_text(code)
        run=subprocess.run([str(self.exe),"eval",recipe.name,"--out",str(output),"--format","pcm24"],
                           cwd=self.assets,capture_output=True,text=True,timeout=10)
        assert run.returncode==0,run.stderr
        data=unpack(output)
        recipe.unlink()
        output.unlink()
        return data

    def cold(self,code):
        name="Slice.norie"
        content=("project 2 Slice 1.0.0 Score.nora\n"
                 f"sample {SAMPLE} CC0-1.0 Generated stereo regression samples\n"
                 "song Score.nora\n")
        (self.assets/"Score.nora").write_text(code)
        self.call("library",{"action":"archive_create","name":name,"text":content},write=True)
        root=self.root/"standalone"
        root.mkdir()
        shutil.copyfile(self.assets/name,root/name)
        result=self.call("library",{"action":"archive_import","name":name},assets=root,write=True)
        folder=root/result["directory"]
        (root/name).unlink()
        assert (folder/"Score.nora").read_text()==code
        assert (folder/SAMPLE).read_bytes()==(self.assets/SAMPLE).read_bytes()
        assert {x.name for x in folder.iterdir() if x.is_file()}=={SAMPLE,"Score.nora","MANIFEST.txt"}
        assert (folder/"MANIFEST.txt").read_bytes()==content.encode("utf-8")
        return self.eval(assets=folder)

def native_check(r,old):
    outputs={}
    for rate in (44100,48000):
        old_code,new_code=source_rows(rate)
        before=r.eval(old_code)
        if old is not None:
            assert before==Native(old,r.root/f"control-{rate}").eval(old_code)
        now=r.eval(new_code)
        assert now==before==r.cli(new_code)
        assert r.call("preflight",{"recipe":new_code},no_output=True)["ok"]
        if rate==44100:
            # Check full protected stereo spans against generated *source* PCM, not another renderer.
            for target,marker in ((2205,100),(4410,3000)):
                expected=b"".join(int(x*256).to_bytes(3,"little",signed=True)
                    for i in range(marker-32,marker+96) for x in sample(i))
                assert now[(target-32)*6:(target+96)*6]==expected
            assert r.cold(new_code)==now
        outputs[rate]=hashlib.sha256(now).hexdigest()
    _,code=source_rows(SOURCE_RATE)
    rows=[
        (code.replace("anchor=100","anchor=100:0"),"anchor","invalid anchor source rate",7),
        (code.replace("anchor=100","anchor=100:44100:48000"),"anchor","invalid anchor source rate",7),
        (f"mix 44100 {MIX}\nlayer {SAMPLE} 4410 1000 0 0 in=2600 out=3500 anchor=3000:48000\n",
         "anchor","anchor source rate does not match the opened source",2),
        (code.replace("anchor=100","anchor=28800000"),"anchor","invalid anchor source frame",7),
        (code.replace("anchor=100","anchor=100 anchor=100"),"anchor","duplicate layer anchor",7),
        (code.replace("anchor=100","anchor=100 plays=2"),"anchor","anchor requires one layer play",7),
        (code.replace("anchor=100 ",""),"protect","protect requires a layer anchor",7),
        (code.replace("protect=32:96","protect=32:0",1),"protect","invalid protect span",7),
        (code.replace("protect=32:96","protect=32:96 protect=0:1",1),"protect","duplicate layer protect",7),
        (code.replace("@First","50"),"anchor","anchor places the layer before frame zero",7),
        (code.replace("anchor=3000","anchor=2599"),"anchor","anchor must lie inside the source range",8),
        (code.replace("anchor=3000","anchor=3500"),"anchor","anchor must lie inside the source range",8),
        (f"mix 44100 {MIX}\nlayer {SAMPLE} 4410 1000 0 0 in=2600 anchor=4000\n",
         "anchor","anchor must lie inside the source range",2),
        (code.replace("protect=32:96","protect=85:96",1),"protect",NEG,7), # incoming plain fade
        (code.replace("protect=32:96","protect=32:1806",1),"protect",NEG,7), # outgoing join
        (code.replace("anchor=3000 protect=32:96","anchor=3000 protect=337:96"),"protect",NEG,8), # incoming join
        (code.replace("anchor=3000 protect=32:96","anchor=3000 protect=32:485"),"protect",NEG,8), # outgoing plain fade
        (code.replace("xfade=64","xfade=63"),"xfade","xfade must equal the exact overlap with preceding layer",7),
        (source_rows(48000)[1].replace(" resample","",1),"resample","sample-rate mismatch; add resample to the layer",7),
        (f"mix 8000 {MIX}\nlayer {SAMPLE} 230 1000 0 0 in=100 out=108 anchor=107:44100 resample\n",
         "anchor","anchor has no rendered sample inside the layer",2),
    ]
    for broken,field,error,line in rows:
        assert broken!=code
        r.call("preflight",{"recipe":broken},error=error,field=field,line=line)
        r.call("eval",{"recipe":broken},error=error)

    # Exact numeric target instead of @cue; a post-parse sweep must not detach it
    # or extend a fade into its window. A gain sweep is unchanged and legal.
    single=f"mix 44100 {MIX}\nlayer {SAMPLE} 200 1000 0 16:16 in=0 out=3500 anchor=100 protect=32:96\n"
    assert r.eval(single)==r.eval(single.replace(" 200 1000"," 100 1000").replace(" anchor=100 protect=32:96",""))
    for field,value,error in (
        ("start_frame",199,"layer start and crop no longer align to anchor"),
        ("source_in_frame",1,"layer start and crop no longer align to anchor"),
        ("source_out_frame",100,"anchor must lie inside the source range"),
        ("fade_in_frames",69,NEG),
    ):
        swept=r.call("sweep",{"recipe":single,"vary":[{"layer":0,"field":field}],
                             "variants":[[value]],"format":"pcm24"},no_output=True)
        assert swept["takes"]==[{"index":0,"error":error}],swept
    gain=r.call("sweep",{"recipe":single,"vary":[{"layer":0,"field":"gain_milli"}],
                        "variants":[[1000]],"format":"pcm24"})
    f=r.output/gain["takes"][0]["artifact"]
    assert unpack(f)==r.eval(single)
    f.unlink()
    assert not list(r.output.iterdir())
    return {"pcm24":outputs,"old_distinct":old is not None,
            "native_preflight_and_eval_negatives":len(rows),
            "sweep_no_output_negatives":4,"cold_reopen_without_master":True}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--oracle-only",action="store_true")
    args=p.parse_args()
    if args.oracle_only:
        print(json.dumps(math_check(),sort_keys=True))
        return
    exe=Path(os.environ["NORA"]).resolve()
    old=os.getenv("NORA_LAYER_ANCHOR_BASELINE")
    old=Path(old).resolve() if old else None
    if old is not None: assert hashlib.sha256(exe.read_bytes()).digest()!=hashlib.sha256(old.read_bytes()).digest()
    with tempfile.TemporaryDirectory(prefix="nora-generated-layer-anchor-") as d:
        print(json.dumps(native_check(Native(exe,Path(d)),old),sort_keys=True))

if __name__=="__main__":
    main()
