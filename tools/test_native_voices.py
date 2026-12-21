"""Run with a built Nora source-generator candidate, not v0.1.0."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

AST = {
    "Amber.nori": """instrument 1
voice pluck low=40 high=90 attack_ms=2 decay_ms=1120 release_ms=65 brightness=720 variation=210 seed=88191
""",
    "Low.nori": """instrument 1
voice sub low=28 high=60 attack_ms=10 decay_ms=930 release_ms=40 brightness=360 variation=0 seed=8
""",
}
PERFORMANCE = """mix 48000 288000
instrument a Amber.nori
instrument l Low.nori
bus lower master
effect lower lowpass 450 .707
note l 0 36 96 gain=800 duration=31700 bus=lower
note a 0 64 84 gain=660 duration=18000
note a 11000 67 80 gain=700 duration=15500
note a 23800 71 94 gain=780 duration=16000
note a 37700 67 108 gain=820 duration=13600
note l 48000 33 92 gain=850 duration=44000 bus=lower
note a 49800 69 64 gain=670 duration=18700
note a 61700 73 88 gain=740 duration=18400
note a 75200 76 112 gain=800 duration=15000
note a 89900 71 100 gain=760 duration=24500
note l 97500 31 100 gain=850 duration=40800 bus=lower
note a 103200 62 93 gain=780 duration=14000
note a 115800 67 74 gain=680 duration=17300
note a 129200 74 112 gain=770 duration=16500
note a 144000 69 66 pan=-100 gain=660 duration=18100
note l 146000 36 105 gain=880 duration=43100 bus=lower
note a 160500 64 88 pan=85 gain=770 duration=12000
note a 172800 67 92 gain=770 duration=11500
note a 184800 71 106 gain=790 duration=6500
note a 192800 71 68 gain=700 duration=7000
note a 203800 76 116 gain=840 duration=51300
"""
PACK = "pack 1 Amber-low 1.0.0\ninstrument Amber.nori\ninstrument Low.nori\nsong Play.nora\n"


def ask(proc,id,name,args,bad=None):
    q={"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}}
    proc.stdin.write(json.dumps(q,separators=(",",":"))+"\n")
    proc.stdin.flush()
    response=json.loads(proc.stdout.readline())
    assert response.get("id")==id, response
    result=response["result"]
    assert bool(result.get("isError"))==bool(bad), result
    if bad:
        assert bad.lower() in json.dumps(result).lower(),result
    return result.get("structuredContent")


def raw(path):
    with wave.open(str(path), "rb") as w:
        assert (w.getframerate(),w.getnchannels(),w.getsampwidth())==(48000,1,3)
        data=w.readframes(w.getnframes())
    return [int.from_bytes(data[i:i+3],"little",signed=True) for i in range(0,len(data),3)]


def band_rms(pcm,lo,hi):
    data=pcm[lo:hi]
    assert data
    return math.sqrt(sum(v*v for v in data)/len(data))


def render(nora,root,out,score,pathn):
    script=root/(pathn+".nora")
    script.write_text(score)
    dest=out/(pathn+".wav")
    text=subprocess.check_output([str(nora),"eval",str(script),"--out",str(dest),"--channels","1","--format","pcm24"],cwd=root)
    assert json.loads(text)["clipped_samples"]==0
    return dest


def main():
    arg=argparse.ArgumentParser()
    arg.add_argument("nora",type=Path)
    arg.add_argument("--out",type=Path)
    args=arg.parse_args()
    nora=args.nora.resolve()
    dst=args.out.resolve() if args.out else None
    if dst:dst.mkdir()
    with tempfile.TemporaryDirectory(prefix="nora-voice-test-") as d:
        p=Path(d)
        root,out,receiver=(p/k for k in ("assets","outputs","receiver"))
        for q in (root,out,receiver):q.mkdir()
        with subprocess.Popen([str(nora),"mcp","--assets",str(root),"--outputs",str(out),"--writable-assets"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as s:
            s.stdin.write('{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}\n')
            s.stdin.flush()
            assert json.loads(s.stdout.readline()).get("result")
            for i,(name,body) in enumerate(AST.items(),1):
                item=ask(s,i,"nora_library",dict(action="create",name=name,text=body))
                assert item["bytes"]==len(body)
            bank=ask(s,4,"nora_inspect",dict(asset="Amber.nori"))
            assert bank["voice"]=="pluck" and bank["keys"]==[40,90]
            zero=ask(s,5,"nora_preflight",dict(recipe=PERFORMANCE,channels=1,format="pcm24"))
            assert zero["assets"]==zero["input_read_bytes_est"]==zero["decoded_audio_bytes_est"]==zero["resampler_work_units"]==0
            assert zero["voice_work_units"]>0 and zero["voice_bytes_peak_est"]>0
            item=ask(s,6,"nora_eval",dict(recipe=PERFORMANCE,channels=1,format="pcm24"))
            assert item["statistics"]["clipped_samples"]==0
            wav=out/item["artifact"]
            long="mix 96000 2880000\ninstrument a Amber.nori\n"+("note a 0 64 100 duration=106000\n"*48)
            assert ask(s,7,"nora_preflight",dict(recipe=long))["voice_bytes_peak_est"] <= 8192*8
            for i,source in enumerate((
                "instrument 1\nvoice sub low=96 high=40\n",
                "instrument 1\nvoice pluck brightness=2001\n",
                "instrument 1\nvoice pluck low=52 low=54\n",
                "instrument 1 dynamics=recorded\nvoice pluck\n",
                "instrument 1\nvoice sub\nzone 64 64 64 1 127 unknown.wav\n",
            ),11):
                ask(s,i,"nora_library",dict(action="create",name="Reject.nori",text=source),bad="voice")
                assert not (root/"Reject.nori").exists()
            ask(s,17,"nora_library",dict(action="create",name="Play.nora",text=PERFORMANCE))
            ask(s,18,"nora_library",dict(action="create",name="Amber-low.norp",text=PACK))
            ask(s,19,"nora_library",dict(action="export",name="Amber-low.norp"))
            assert not list(root.glob("*.wav")) and not list(root.glob("*.flac"))
        shutil.copyfile(out/"Amber-low.norp",receiver/"Amber-low.norp")
        installed=json.loads(subprocess.check_output([str(nora),"library","--assets",str(receiver),"--outputs",str(out),
            "--writable-assets",json.dumps(dict(action="import",name="Amber-low.norp"))]))
        assert installed["directory"]=="Amber-low-1.0.0"
        fresh=receiver/installed["directory"]
        assert {v.name for v in fresh.iterdir()}=={"Amber.nori","Low.nori","Play.nora","PACK.txt"}
        copy=render(nora,fresh,out,PERFORMANCE,"play-twice")
        assert wav.read_bytes()==copy.read_bytes()
        # Isolate velocity and age without changing pitch or seed.
        sub="mix 48000 57600\ninstrument b Low.nori\nnote b 1600 45 {velocity} duration={duration}\n"
        soft=raw(render(nora,root,out,sub.format(velocity=45,duration=30000),"soft"))
        hard=raw(render(nora,root,out,sub.format(velocity=114,duration=30000),"hard"))
        tiny=raw(render(nora,root,out,sub.format(velocity=114,duration=8000),"short"))
        assert not any(hard[:1600]) and not any(tiny[9600:])
        assert max(map(abs,hard))<8388608
        assert band_rms(hard,2400,5000)>2.2*band_rms(soft,2400,5000)
        # 110 Hz A2; zero crossings checked after attack and before release.
        seg=hard[3000:22200]
        count=sum(1 for a,b in zip(seg,seg[1:]) if a<=0 and b>0)
        assert abs(count/0.4-110)<4
        strike="mix 48000 19200\ninstrument p Amber.nori\nnote p 0 64 99 duration=19200\n"
        one=render(nora,root,out,strike,"pluck")
        (root/"Amber.nori").write_text(AST["Amber.nori"].replace("seed=88191","seed=6"))
        two=render(nora,root,out,strike,"pluck-alternate")
        assert one.read_bytes()!=two.read_bytes()
        pk=(out/"Amber-low.norp").read_bytes()
        audio=wav.read_bytes()
        receipt=dict(success=True,pack_bytes=len(pk),recorded_inputs=0,voices=2,frames=288000,
            sha256=hashlib.sha256(audio).hexdigest(),pack_sha256=hashlib.sha256(pk).hexdigest(),
            rms_ratio=band_rms(hard,2400,5000)/band_rms(soft,2400,5000),
            no_clipping=True,fresh_import_exact=True,static_licensed_song_use=False)
        print(json.dumps(receipt,indent=2))
        if dst:
            (dst/"Amber-low.norp").write_bytes(pk)
            (dst/"Amber-low.wav").write_bytes(audio)
            (dst/"receipt.json").write_text(json.dumps(receipt,indent=2)+"\n")

if __name__=="__main__":
    main()
