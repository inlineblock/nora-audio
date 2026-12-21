#!/usr/bin/env python3
"""Native gate: original-index structural patch + same-pattern multi-writer."""
import argparse
import os
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Barrier
from test_agent_quickstart import session, result, failure

def wire(trace,*labels):
    return {key:sum(len(row[key].encode()) for row in trace if row['label'] in labels)
            for key in ('request','response')}

def test(binary,root):
    assets=root/'assets'; assets.mkdir()
    output=root/'output'; output.mkdir()
    trace=[]
    count=307
    lines=["pattern 1 480\n"]+[f"note {i*120} {52+i%13} {76+i%31} {58+i%137}\n" for i in range(count)]
    score="".join(lines)
    edit=dict(index=10,velocity=109)
    added=dict(tick=47*120-18,key=71,velocity=101,duration=93)
    deleted=292
    desired=[]
    for i,line in enumerate(lines):
        if i==47+1: desired.append(f"note {added['tick']} 71 101 93\n")
        if i==deleted+1: continue
        if i==edit["index"]+1:
            parts=line.split()
            parts[3]="109";line=" ".join(parts)+"\n"
        desired.append(line)
    expected="".join(desired)
    with session(binary,assets,output,True,"patch",trace) as c:
        for name,value in (
           ("Verse.norn",score),("Control.norn",score),
           ("Small.norn","pattern 1 480\r\n# comment\r\n note 0 57 72 10 bend=0:0,100:100 amp=0:1000,100:750\r\nnote 0 59 72 10\r\nnote 120 65 72 10"),
           ("Solo.norn","pattern 1 480\nnote 0 50 70 10\n"),
           ("Conflict.norn",score),
        ):
            result(c.library("fixture",action="create",name=name,text=value))
        before=result(c.library("page-typed",action="read_events",name="Verse.norn",limit=3))
        rev=before["revision"]
        plain=result(c.library("get-control",action="get",name="Control.norn"))
        assert plain["revision"]==rev
        all_text=result(c.library("whole-replace",action="replace",name="Control.norn",revision=rev,text=expected))
        typed=result(c.library("typed-patch",action="patch_events",name="Verse.norn",revision=rev,
                               edits=[edit],delete_indices=[deleted],inserts=[added]))
        assert typed['revision']==all_text['revision']!=rev
        assert (typed['edited'],typed['inserted'],typed['deleted'])==(1,1,1)
        assert (assets/"Verse.norn").read_bytes()==(assets/"Control.norn").read_bytes()==expected.encode()
        interval=result(c.library("check-insert",action="read_events",name="Verse.norn",
                          start_tick=added["tick"],end_tick=added["tick"]+1,limit=3))
        assert interval["event_count"]==307 and interval["events"][0][1:]==[added[k] for k in ("tick","key","velocity","duration")]
        absent=result(c.library("check-delete",action="read_events",name="Verse.norn",
                              start_tick=deleted*120,end_tick=deleted*120+1,limit=1))
        assert not absent["events"]
        before=(assets/"Verse.norn").read_bytes()
        rev=typed["revision"]
        for label,values,why in (
            ("duplicate-delete",{"delete_indices":[1,1]},"duplicate delete"),
            ("duplicate-update",{"edits":[edit,edit]},"duplicate event edit"),
            ("conflicting",{"edits":[edit],"delete_indices":[edit["index"]]},"edit and delete"),
            ("range",{"delete_indices":[count]},"original event index"),
            ("reorder-old",{"edits":[{"index":0,"tick":21500}],"inserts":[added]},"time order"),
            ("bad-result-capacity",{"delete_indices":list(range(33)),"inserts":[]}, "inserts exceed the pattern event limit"),
            ("invalid-amp",{"inserts":[dict(added,amp="0:1000,100:9000")]},"amplitude"),
            ("invalid-contour",{"inserts":[dict(added,bend="50:0")]},"start at 0"),
            ("no-ops",{},"at least one note"),
        ):
            failure(c.library(label,action="patch_events",name="Verse.norn",revision=rev,**values),why)
            assert (assets/"Verse.norn").read_bytes()==before
        small=result(c.library("small-start",action="read_events",name="Small.norn",limit=3))
        e=result(c.library("equal-time",action="patch_events",name="Small.norn",revision=small["revision"],
            edits=[dict(index=0,velocity=90)],delete_indices=[1],
            inserts=[dict(tick=0,key=63,velocity=91,duration=13,bend="0:0,100:-75",amp="0:750,100:1000"),
                     dict(tick=0,key=57,velocity=91,duration=13)]))
        assert (assets/"Small.norn").read_bytes()==(
           "pattern 1 480\r\n# comment\r\n note 0 57 90 10 bend=0:0,100:100 amp=0:1000,100:750\r\n"
           "note 0 63 91 13 bend=0:0,100:-75 amp=0:750,100:1000\r\nnote 0 57 91 13\r\nnote 120 65 72 10").encode()
        result(c.library("append-duplicate",action="patch_events",name="Small.norn",revision=e["revision"],
            inserts=[dict(tick=240,key=50,velocity=76,duration=12)]*2))
        assert (assets/"Small.norn").read_bytes().endswith(
           b"note 120 65 72 10\r\nnote 240 50 76 12\r\nnote 240 50 76 12\r\n")
        solo=result(c.library("solo",action="read_events",name="Solo.norn",limit=1))
        failure(c.library("delete-only-note",action="patch_events",name="Solo.norn",revision=solo["revision"],
                          delete_indices=[0]),"empty")
        race=result(c.library("conflict-pre",action="read_events",name="Conflict.norn",limit=1))
    booth=Barrier(4)
    def race_one(i):
        outputs=root/f"out-{i}"; outputs.mkdir()
        with session(binary,assets,outputs,True,f"contender-{i}",[]) as c:
            booth.wait(timeout=8)
            return c.library("try",action="patch_events",name="Conflict.norn",revision=race["revision"],
                delete_indices=[0],inserts=[dict(tick=0,key=70+i,velocity=92,duration=31)])
    with ThreadPoolExecutor(max_workers=4) as pool:
        candidates=list(pool.map(race_one, range(4)))
    accepted=[(i,result(p)) for i,p in enumerate(candidates) if p.get('result') and not p['result'].get('isError')]
    assert len(accepted)==1, candidates
    for i,packet in enumerate(candidates):
        if i!=accepted[0][0]:
            msg=packet["result"]["content"][0]["text"]
            assert "busy" in msg or "stale" in msg,msg
    winner,info=accepted[0]
    with session(binary,assets,output,False,"readback",[]) as c:
        final=result(c.library("read",action="read_events",name="Conflict.norn",limit=1))
        assert final["revision"]==info["revision"] and final["events"][0]==[0,0,70+winner,92,31]
        assert final["event_count"]==307
    return {"one_winner":True,"four_native_contenders":True,"full_text_and_patch_identical":True,
            "failure_is_atomic":True,"expression_comments_eol_preserved":True,
            "typed_round_trip":wire(trace,"page-typed","typed-patch"),
            "legacy_round_trip":wire(trace,"get-control","whole-replace")}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",type=Path,default=Path(os.environ.get("NORA","./nora")))
    a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-structural-patch-") as where:
        print(json.dumps(test(str(a.nora.resolve()),Path(where)),indent=2))
if __name__=="__main__":
    main()
