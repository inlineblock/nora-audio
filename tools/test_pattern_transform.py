#!/usr/bin/env python3
"""Native transaction and rendered pattern check using generated CC0 fixtures."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
import wave

from struct import pack

def tone(root):
    # Original synthetic CC0 vector. Integer A440 triangle, exact at every host.
    rate, frames = 48000, 12800
    values = []
    for index in range(frames):
        phase = (440 * index) % rate
        shape = 2*phase if phase*2 < rate else 2*(rate-phase)
        shape = shape-rate//2
        values.append(shape * min(index,256) * (frames-index) // (4*256*frames))
    with wave.open(str(root/"Tone.wav"),"wb") as pcm:
        pcm.setparams((1,2,rate,0,"NONE",""))
        pcm.writeframes(pack("<"+"h"*frames,*values))
    (root/"Tone.nori").write_text("instrument 1\nzone 57 81 69 1 127 Tone.wav release=500\n")

NORA = str(Path(os.environ["NORA"]).resolve())
INIT = {"jsonrpc":"2.0","id":0,"method":"initialize","params":{
    "protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"transform-fixture","version":"1"}}}
# Independent event and PCM oracle. Intentionally staggered voicing; changing
# comments, newline style, or the bent note's associated envelope fails.
CHORD = (
    b"# airy voicing\r\npattern 1 480\r\nnote 0 67 100 240 bend=0:0,100:200\r\n"
    b"  note 12 60 78 230\r\n# mid voicing\r\nnote 20 64 89 220\r\nnote 205 72 111 48"
)
ARPEGGIATED = (
    b"# airy voicing\r\npattern 1 480\r\n  note 0 60 78 36\r\n"
    b"note 60 64 89 36\r\n# mid voicing\r\nnote 120 67 100 36 bend=0:0,100:200\r\n"
    b"note 180 64 89 25\r\nnote 205 72 111 48"
)
GROOVE = (
    b"# kick, selective snare, hat, hat\npattern 1 480\nnote 103 36 112 120\n"
    b"note 500 38 108 142\nnote 500 42 54 132\nnote 741 42 70 110\n"
)
ARP = {"op":"arp","step_ticks":60,"gate_milli":600,"chord_window_ticks":22,"direction":"up_down"}
def call_req(i, action, file, **opts):
    return {"jsonrpc":"2.0","id":i,"method":"tools/call","params":{
        "name":"nora_library","arguments":{"action":action,"name":file,**opts}}}

def compact(value):
    return json.dumps(value,separators=(",",":"))

class Fixture:
    def __init__(self, root):
        self.root,self.outputs = root/"assets",root/"outputs"
        self.root.mkdir()
        self.outputs.mkdir()
        tone(self.root)
    def send(self,*rows,write=True):
        cmd=[NORA,"mcp","--assets",str(self.root),"--outputs",str(self.outputs)]
        if write: cmd.append("--writable-assets")
        payload="".join(compact(row)+"\n" for row in [INIT,*rows])
        completed=subprocess.run(cmd,input=payload,text=True,capture_output=True,timeout=15,check=True)
        values=list(map(json.loads,completed.stdout.splitlines()))
        assert values[0]["id"]==0 and len(values)==len(rows)+1,completed.stdout
        result={row["id"]:row["result"] for row in values[1:]}
        return [result[row["id"]] for row in rows]
    def one(self, action, file, write=True, **opts):
        return self.send(call_req(1,action,file,**opts),write=write)[0]
    def page(self,file,**opts):
        return okay(self.one("read_events",file,**opts))
    def put(self,name,payload):
        (self.root/name).write_bytes(payload)
        return self.page(name)["revision"]
    def data(self,name):
        return (self.root/name).read_bytes()
    def render(self,pattern,out):
        p=self.root/(out+".nora")
        p.write_text(f"mix 48000 16000\ninstrument Play Tone.nori\npattern Play {pattern} 0 120\n")
        output=self.root/(out+".wav")
        result=subprocess.check_output([NORA,"eval",p.name,"--out",output.name,"--channels","1","--format","pcm24"],
                                       cwd=self.root,timeout=15,text=True)
        assert json.loads(result)["clipped_samples"]==0
        with wave.open(str(output),"rb") as f:
            assert (f.getframerate(),f.getnframes(),f.getnchannels(),f.getsampwidth())==(48000,16000,1,3)
            return f.readframes(f.getnframes())

def okay(reply):
    assert not reply["isError"],reply
    return reply["structuredContent"]

def error(reply,what):
    assert reply["isError"] and what in reply["content"][0]["text"],reply

def test(f):
    # Keep a precisely independent expected .norn and direct layered oracle.
    rev=f.put("Stagger.norn",CHORD)
    f.put("Expected.norn",ARPEGGIATED)
    original=f.render("Stagger.norn","original")
    expected=f.render("Expected.norn","expected")
    assert original!=expected and any(expected)
    error(f.one("transform_events","Stagger.norn",write=False,ops=[ARP],revision=rev),"read-only")
    assert f.data("Stagger.norn")==CHORD
    txn=call_req(1,"transform_events","Stagger.norn",ops=[ARP],revision=rev)
    read=call_req(2,"read_events","Stagger.norn")
    receipt,page=map(okay,f.send(txn,read))
    assert receipt["changed"] and receipt["selected"]==4 and receipt["event_count"]==5
    assert len(compact(receipt))<280 and "events" not in receipt
    assert receipt["revision"]==page["revision"]!=rev
    assert page["events"]==[[0,0,60,78,36],[1,60,64,89,36],[2,120,67,100,36],[3,180,64,89,25],[4,205,72,111,48]]
    assert page["bends"]==[[2,"0:0,100:200"]]
    assert f.data("Stagger.norn")==ARPEGGIATED and f.render("Stagger.norn","actual")==expected
    error(f.one("transform_events","Stagger.norn",ops=[ARP],revision=rev),"revision")
    error(f.one("read_events","Stagger.norn",revision=rev,offset=1),"revision")

    rev=f.put("Groove.norn",GROOVE)
    ops=[{"op":"quantize","grid_ticks":480,"groove_ticks":[0,12]},
         {"op":"shape","velocity_milli":950,"velocity_add":-4}]
    one=okay(f.one("transform_events","Groove.norn",revision=rev,keys=[38],start_tick=500,end_tick=501,ops=ops))
    assert one["selected"]==1 and one["event_count"]==4
    assert f.data("Groove.norn")==GROOVE.replace(b"500 38 108",b"492 38 99")
    unchanged=f.data("Groove.norn")
    nothing=okay(f.one("transform_events","Groove.norn",revision=one["revision"],keys=[39],ops=ops))
    assert not nothing["changed"] and nothing["selected"]==0 and nothing["revision"]==one["revision"]
    assert f.data("Groove.norn")==unchanged
    bads=[
        ([],{},"1..8"),
        ([{"op":"shape","semitones":127}],{},"MIDI"),
        ([{"op":"quantize","grid_ticks":10,"groove_ticks":[0,5]}],{},"half"),
        ([{"op":"humanize","seed":4,"timing_ticks":481}],{},"humanize"),
        ([{"op":"humanize","timing_ticks":12}],{},"seed"),
        ([{"op":"shape","velocity_milli":990,"mystery":1}],{},"unexpected"),
        ([{"op":"shape"}],{"keys":[38,38]},"duplicate"),
        ([{"op":"shape"}],{"start_tick":2,"end_tick":2},"span"),
    ]
    for perm,scope,msg in bads:
        error(f.one("transform_events","Groove.norn",revision=one["revision"],ops=perm,**scope),msg)
        assert f.data("Groove.norn")==unchanged
    f.put("Capacity.norn",b"pattern 1 480\nnote 0 60 78 513\nnote 0 64 89 513\n")
    cap=f.page("Capacity.norn")["revision"]
    error(f.one("transform_events","Capacity.norn",revision=cap,ops=[{"op":"arp","step_ticks":1}]),"event budget")
    assert f.page("Capacity.norn")["revision"]==cap

    seeded={"op":"humanize","seed":8099,"timing_ticks":16,"velocity":12}
    for name in ("TimeA.norn","TimeB.norn"):
        rev=f.put(name,GROOVE)
        okay(f.one("transform_events",name,revision=rev,ops=[seeded]))
    assert f.data("TimeA.norn")==f.data("TimeB.norn")
    now=f.page("TimeA.norn")["events"]
    assert now[1][1]==now[2][1]
    assert all(abs(at-tick)<=16 and abs(v-vel)<=12 for (_,at,_,v,_),(tick,vel) in
               zip(now,[(103,112),(500,108),(500,54),(741,70)]))

    # Real competing clients: a transform and a typed existing edit must
    # share the same per-pattern transaction, not separate write routes.
    ops=[{"op":"shape","velocity_add":4}]
    rid=f.put("Race.norn",GROOVE)
    wait=Barrier(2)
    def writer(a):
        wait.wait(timeout=5)
        return f.one(a,"Race.norn",revision=rid,**({"ops":ops} if a=="transform_events"
                else {"edits":[{"index":0,"velocity":91}]}))
    with ThreadPoolExecutor(max_workers=2) as w:
        votes=list(w.map(writer,["transform_events","patch_events"]))
    assert sum(not v["isError"] for v in votes)==1,votes
    log=votes[0]["isError"]
    assert f.page("Race.norn")["events"][0][3]==(91 if log else 116)
    registry=f.root/".nora-pattern-writers"
    assert registry.is_dir() and not list(registry.iterdir())
    assert not any(p.name.startswith(".nora-") for p in f.root.iterdir() if p!=registry)
    print("PASS: compact authored operations, bend retention and exact PCM, sticky selectors, seeded chord timing, and one mixed-writer winner")

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="nora-transform-fixture-") as scratch:
        test(Fixture(Path(scratch)))
