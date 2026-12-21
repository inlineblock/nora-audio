#!/usr/bin/env python3
"""Generated exact native section checks; no original recordings or licenses."""
import argparse
import hashlib
import os
import shutil
import struct
import tempfile
from pathlib import Path
import wave

from test_agent_quickstart import session, result, failure

HEADER=("mix 48000 90000\nclock 480\ntempo 0 120\ntempo 720 96\n"
        "bus lead master\ninstrument lead Lead.nori\n"
        "pattern lead Before.norn tick=0 bus=lead\n")
TAIL="pattern lead After.norn tick=1220 bus=lead\n"
DECLS=("section Reply ppq=960 tick=0 end_tick=960\n"
       "take Reply Straight Straight.norn\n"
       "take Reply Answer Answer.norn\n")
PLACE="pattern lead take=Reply tick=480 bus=lead\n"
A=HEADER+DECLS+"select Reply Straight\n"+PLACE+TAIL
B=A.replace("select Reply Straight","select Reply Answer")
ORDINARY_A=HEADER+"pattern lead Straight.norn tick=480 bus=lead\n"+TAIL
ORDINARY_B=HEADER+"pattern lead Answer.norn tick=480 bus=lead\n"+TAIL
# Keep the stock frame/BPM calculation, including 104 BPM's fractional frame.
def literal(source):
    return (source.replace("clock 480\ntempo 0 120\ntempo 720 96\n","")
          .replace("tick=0 bus=lead","0 104 bus=lead")
          .replace("tick=480 bus=lead","24000 104 bus=lead")
          .replace("tick=1220 bus=lead","67250 104 bus=lead"))
PATTERNS={
    "Before.norn":"pattern 1 480\nnote 30 60 86 52\n",
    "After.norn":"pattern 1 480\nnote 12 60 78 105\n",
    "Straight.norn":"pattern 1 960\nnote 180 60 82 120 amp=0:850,100:1000\n",
    "Answer.norn":("pattern 1 960\nnote 230 60 82 72 bend=0:0,100:40 amp=0:850,100:1000\n"
                   "note 450 60 72 90\nnote 670 60 81 120\n"),
}
SAMPLES=("Take-A.wav","Take-B.wav")
LICENSE="CC0-1.0 Original generated test material"
ARCHIVE="Section-Proof.norie"

def recording(path, step):
    with wave.open(str(path), "wb") as f:
        f.setparams((1,2,48000,0,"NONE","not compressed"))
        pcm=[int(((i*step)%257-128)*(1200-i)/20) for i in range(1200)]
        f.writeframes(struct.pack("<"+"h"*len(pcm),*pcm))

def fixture(assets):
    for name,pattern in PATTERNS.items(): (assets/name).write_text(pattern)
    for name,step in zip(SAMPLES,(7,17)): recording(assets/name,step)
    (assets/"Lead.nori").write_text("instrument 1 dynamics=recorded\n"+
        "".join(f"zone 60 60 60 1 127 {name}\n" for name in SAMPLES))
    (assets/"Past.norn").write_text("pattern 1 960\nnote 940 60 80 96\n")
    (assets/"At-End.norn").write_text("pattern 1 960\nnote 900 60 80 60\n")
    (assets/"Wrong-PPQ.norn").write_text("pattern 1 480\nnote 60 60 80 60\n")

def render(c, out, label, **kwargs):
    value=result(c.call("eval", label,format="pcm24",**kwargs))
    data=(out/value["artifact"]).read_bytes()
    return value, data

def pcm(wav):
    at=12
    while at+8<=len(wav):
        name,length=struct.unpack("<4sI",wav[at:at+8]);at+=8
        if name==b"data":
            assert length==90000*6
            return wav[at:at+length]
        at+=length+(length&1)
    raise AssertionError("missing PCM block")

def preflight(c,source):
    reply=c.call("preflight","preflight",recipe=source,format="pcm24")
    assert "error" not in reply,reply
    values=reply["result"]["structuredContent"]
    assert values["ok"] is (not reply["result"]["isError"]),reply
    return values

def section_core(binary,assets,out):
    with session(binary,assets,out,False,"core selection",[]) as c:
        _,a=render(c,out,"section A",recipe=A); _,b=render(c,out,"section B",recipe=B)
        assert a==render(c,out,"ordinary A",recipe=ORDINARY_A)[1]
        assert b==render(c,out,"ordinary B",recipe=ORDINARY_B)[1]
        _,la=render(c,out,"section fixed A",recipe=literal(A))
        _,lb=render(c,out,"section fixed B",recipe=literal(B))
        assert la==render(c,out,"ordinary fixed A",recipe=literal(ORDINARY_A))[1]
        assert lb==render(c,out,"ordinary fixed B",recipe=literal(ORDINARY_B))[1]
        # Independent pre-feature ELF 2819c0b5 rendered these same explicit assets.
        assert [hashlib.sha256(body).hexdigest() for body in (a,b,la,lb)]==[
            "745fb3dae32257b2465c06e3401208ef0473ae0cb500f884cc4dff36ec319619",
            "2cee23424314586d0e0d10b2b63a0961f277cd2e5567b2d1f49a86e9b92c7cde",
            "c83828ba34728d2dc8bcbd9a0dc0106d1f0da6b60acf5f719422e698c9d5c776",
            "bd2dfe526e67660b7d79104d02d790cb217b32b3fe6454710bdc8da8e6752b3f",
        ]
        pl,pr=pcm(la),pcm(lb)
        assert pl!=pr and pl[:24000*6]==pr[:24000*6] and pl[51693*6:]==pr[51693*6:]
        pa,pb=pcm(a),pcm(b)
        assert pa!=pb and pa[:24000*6]==pb[:24000*6] and pa[51000*6:]==pb[51000*6:]
        assert preflight(c,A)["ok"] and preflight(c,B)["ok"]
        inactive_missing=A.replace("Answer.norn","Missing-Inactive.norn")
        assert preflight(c,inactive_missing)["ok"]
        assert not preflight(c,inactive_missing.replace("select Reply Straight","select Reply Answer"))["ok"]
        # Exact rational end is legal. Authored gates do not silently spill.
        assert preflight(c,A.replace("Straight.norn","At-End.norn"))["ok"]
        for bad,reason in [
            (A.replace("select Reply Straight\n",""),"select a declared take"),
            (A.replace("select Reply Straight","select Reply Unlisted"),"not declared"),
            (A.replace("select Reply Straight","select Reply Straight\nselect Reply Answer"),"exactly one"),
            (A.replace("take Reply Answer Answer.norn","take Reply Straight Answer.norn"),"duplicate take"),
            (A.replace("Straight.norn","../Straight.norn"),"FILE.norn"),
            (A.replace("tick=0 end_tick=960","tick=480 end_tick=480"),"after its start"),
            (A.replace("end_tick=960","end_tick=999999"),"inside the mix"),
            (A.replace("Straight.norn","Past.norn"),"crosses its section bounds"),
            (A.replace("Straight.norn","Wrong-PPQ.norn"),"match the section ppq"),
            (A.replace("tick=0 end_tick=960","tick=300 end_tick=960"),"crosses its section bounds"),
            (A.replace("take=Reply tick=480 bus=lead","take=Reply tick=480 tick=480 bus=lead"),"expected pattern"),
            (A.replace(PLACE,PLACE+PLACE),"exactly once"),
            (A.replace(PLACE,""),"needs one placement"),
        ]:
            v=preflight(c,bad)
            assert not v["ok"] and reason in str(v),v
    print("PASS: selected A/B match ordinary fixed and musical placements exactly; bounded notes and invalid choices refused")
    return a,b

def portable(binary, root,assets,out,a,b):
    with session(binary,assets,out,True,"save active selection",[]) as c:
        invalid=A.replace("select Reply Straight","take Reply Invalid Wrong-PPQ.norn\nselect Reply Straight")
        failure(c.library("invalid inactive metadata",action="create",name="Bad-Take.nora",text=invalid),"section ppq")
        assert not (assets/"Bad-Take.nora").exists()
        created=result(c.library("create A",action="create",name="Song.nora",text=A))
        # Same current-existing CAS path. No take override in the render request.
        edited=result(c.library("activate B",action="replace",name="Song.nora",revision=created["revision"],text=B))
        assert edited["revision"]!=created["revision"] and (assets/"Song.nora").read_text()==B
        failure(c.library("stale revert",action="replace",name="Song.nora",revision=created["revision"],text=A),"stale")
        h,actual=render(c,out,"render named B",recipe_file="Song.nora"); assert actual==b
        result(c.library("materialize B",action="create",name="Master.wav",artifact=h["handle"]))
        rows=[f"instrument Lead.nori {LICENSE}\n",f"song Song.nora {LICENSE}\n",f"master Master.wav {LICENSE}\n"]
        rows.extend(f"sample {name} {LICENSE}\n" for name in SAMPLES)
        rows.extend(f"pattern {name} {LICENSE}\n" for name in PATTERNS)
        rows.sort(key=lambda row:row.split()[1].lower())
        head="project 2 Section-Proof 1.0.0 Song.nora master=Master.wav\n"
        missing=head+"".join(row for row in rows if "Straight.norn" not in row)
        failure(c.library("inactive dependency is real",action="archive_create",name=ARCHIVE,text=missing),"missing archive member")
        assert not (assets/ARCHIVE).exists()
        result(c.library("export active B plus A",action="archive_create",name=ARCHIVE,text=head+"".join(rows)))
    source=(assets/ARCHIVE).read_bytes(); pin=hashlib.sha256(source).hexdigest()
    cold=root/"cold"; cold.mkdir(); output=root/"new-output"; output.mkdir(); shutil.copyfile(assets/ARCHIVE,cold/ARCHIVE)
    with session(binary,cold,output,True,"cold restore",[]) as c:
        thaw=result(c.library("cold install",action="archive_import",name=ARCHIVE))
    installed=cold/thaw["directory"]
    assert (installed/"Song.nora").read_text()==B and (installed/"Master.wav").read_bytes()==b
    assert (installed/"Straight.norn").read_text()==PATTERNS["Straight.norn"]
    with session(binary,installed,output,True,"cold choices",[]) as c:
        assert render(c,output,"saved active B",recipe_file="Song.nora")[1]==b
        head=result(c.library("current selection",action="get",name="Song.nora"))
        result(c.library("explicit revert A",action="replace",name="Song.nora",revision=head["revision"],text=A))
        assert render(c,output,"reverted A",recipe_file="Song.nora")[1]==a
    assert hashlib.sha256((cold/ARCHIVE).read_bytes()).hexdigest()==pin
    assert (installed/"Master.wav").read_bytes()==b and (assets/"Song.nora").read_text()==B
    print("PASS: guarded saved selection, required inactive dependency, embedded selected master, cold render/revert, immutable prior")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",type=Path,default=Path(os.environ.get("NORA","./nora")))
    p.add_argument("--core-only",action="store_true",help="for source staging before archive dependency adapter")
    a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-section-take-") as td:
        d=Path(td); assets=d/"assets";out=d/"out"; assets.mkdir();out.mkdir()
        fixture(assets)
        arms=section_core(str(a.nora.resolve()),assets,out)
        if not a.core_only: portable(str(a.nora.resolve()),d,assets,out,*arms)
