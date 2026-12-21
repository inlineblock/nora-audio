#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_note_bend.py"""
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave
from test_mcp_flac import transact, result, reported_error, stored_bytes

NORA=Path(os.environ["NORA"]).resolve()
BEND="0:-300,28.5:0,60:425,87:-200,100:150"
WAVE_HEADER=44


def wav(path):
    with wave.open(str(path),"rb") as w:
        return w.getnchannels(),w.readframes(w.getnframes())


def sections(blob,at,span,width=4):
    return blob[WAVE_HEADER+at*width:WAVE_HEADER+(at+span)*width]


def exercise(root):
    a,o=root/"a",root/"o";a.mkdir();o.mkdir()
    values=[round(12000*math.sin(2*math.pi*377*i/48000)) for i in range(42000)]
    with wave.open(str(a/"bass.wav"),"wb") as w:
        w.setparams((1,2,48000,0,"NONE","not compressed"))
        w.writeframes(struct.pack("<"+"h"*len(values),*values))
    for name,opts in [("Held","loop=9808:13281:384 release=9600"),
                      ("Oneshot","release=400"),("Choke","loop=9808:13281:384 release=9600 choke=5")]:
        (a/f"{name}.nori").write_text(f"instrument 1 dynamics=recorded\nzone 53 64 57 1 127 bass.wav {opts}\n")
    (a/"Motion.norn").write_text(f"pattern 1 480\nnote 0 57 103 960 bend={BEND}\n")
    (a/"Flat.norn").write_text("pattern 1 480\nnote 0 57 103 960\n")

    intro="mix 48000 81000\ninstrument held Held.nori\n"
    n=f"note held 0 57 103 duration=48000 bend={BEND}\n"
    shifted=n.replace("held 0","held 3341")
    ordinary="note held 0 57 103 duration=48000\n"
    local=intro+"pattern held Motion.norn 0 120\n"
    mapped=intro+"clock 480\ntempo 0 120\npattern held Motion.norn tick=0\n"
    rooted=intro.replace("Held.nori","Oneshot.nori")
    lone=intro.replace("Held.nori","Choke.nori")+n
    choked=lone+"note held 14290 57 103 duration=4000 pan=1000\n"
    queries=[("nora_eval",{"recipe":s}) for s in (intro+n,intro+shifted,local,mapped,intro+ordinary,
                                                 intro+ordinary.rstrip()+" bend=0:0,50:0,100:0\n",
                                                 rooted+"note held 0 57 103 duration=81000 bend=0:-1200\n",
                                                 lone,choked)]
    queries.extend([
        ("nora_batch",{"recipes":[intro+n,mapped],"format":"pcm16"}),
        ("nora_preflight",{"recipe":mapped}),
        ("nora_preflight",{"recipe":intro+n.replace(BEND,"1:0,100:50")}),
        ("nora_preflight",{"recipe":intro+n.replace(BEND,"0:0,0:99")}),
        ("nora_preflight",{"recipe":intro+n.replace(BEND,"0:0,100:1201")}),
        ("nora_preflight",{"recipe":intro+n.replace(BEND,"0:0,101:10")}),
        ("nora_preflight",{"recipe":intro+n.replace("duration=48000 ","")}),
        ("nora_library",{"action":"read_events","name":"Motion.norn"}),
        ("nora_library",{"action":"read_events","name":"Flat.norn"}),
        ("nora_eval",{"recipe":(intro+n).replace("mix 48000 81000","mix 48000 29000")}),
        ("nora_eval",{"recipe":mapped.replace("mix 48000 81000","mix 48000 29000")}),
    ])
    replies=transact(a,o,queries)
    rendered=[stored_bytes(x,o) for x in replies[:9]]
    assert rendered[0]==rendered[2]==rendered[3]
    assert sections(rendered[0],0,57600)==sections(rendered[1],3341,57600)
    assert rendered[0]!=rendered[4] and rendered[4]==rendered[5]
    # +/- octave geometry makes a 42,000-frame recording last 84,000
    # mix frames at half speed, so it is still audible near the mix end.
    assert any(sections(rendered[6],80000,500))
    assert sections(rendered[7],0,14290)==sections(rendered[8],0,14290)
    for i in range(14290+145,23000):
        assert sections(rendered[8],i,1)[:2]==b"\0\0",i
    batch=result(replies[9])
    assert len(batch["takes"])==2
    assert all((o / x["artifact"]).read_bytes()==rendered[0] for x in batch["takes"]),batch
    assert result(replies[10])["ok"] and not result(replies[10])["pcm_checked"]
    for i,error in enumerate(("start at 0 percent","increase in time","within -1200..1200","0..100 percent","explicit note duration"),11):
        reported_error(replies[i],error)
    bends=result(replies[16])
    assert bends["bends"]==[[0,BEND]]
    assert "bends" not in result(replies[17])
    for reply in replies[18:]:
        shortened = stored_bytes(reply,o)
        assert shortened[WAVE_HEADER:] == sections(rendered[0],0,29000)

    # Existing revision-checked numeric edits retain the same pitch contour.
    opts={"action":"patch_events","name":"Motion.norn","revision":bends["revision"],
          "edits":[{"index":0,"velocity":99}]}
    subprocess.run([NORA,"library","--assets",a,"--outputs",o,"--writable-assets",
        __import__("json").dumps(opts)],check=True,capture_output=True)
    assert (a/"Motion.norn").read_text()==f"pattern 1 480\nnote 0 57 99 960 bend={BEND}\n"
    (a/"spec.nora").write_text(intro+n)
    dense=a/"dense.wav"
    subprocess.run([NORA,"eval","spec.nora","--out",dense],cwd=a,check=True,capture_output=True)
    assert dense.read_bytes()==rendered[0]
    assert all(v==0 for v in sections(rendered[0],57600,100))
    print("note bend: exact old audio; shifted phase/sustain/choke; signed controls; pattern clocks and edits; native paths agree")


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="nora-pitch-bend-test-") as root:
        exercise(Path(root))

