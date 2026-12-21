#!/usr/bin/env python3
"""Native pattern pages, atomic edits and process-wide lock isolation."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier

NORA = str(Path(os.environ["NORA"]).resolve())
INIT = {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"event-check","version":"1"}}}
PATTERN = b"# keep this exactly\r\npattern 1 480\r\n\tnote\t000 42 090 22  \r\n# chord?\n  note 240 60 86 120\r\n  note 240 63 87 120\r\nnote 480 42 100 10"

def req(i, **args):
    return {"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":"nora_library","arguments":args}}

def series(root, outputs, *rows, write=True):
    cmd=[NORA,"mcp","--assets",str(root),"--outputs",str(outputs)]
    if write: cmd+=["--writable-assets"]
    input=''.join(json.dumps(row,separators=(',',':'))+'\n' for row in [INIT,*rows])
    p=subprocess.run(cmd,input=input,text=True,capture_output=True,timeout=15,check=True)
    answers=list(map(json.loads,p.stdout.splitlines()))
    assert answers[0]["id"]==0 and len(answers)==len(rows)+1
    found={v["id"]:v["result"] for v in answers[1:]}
    assert set(found)=={v["id"] for v in rows}
    return [found[v["id"]] for v in rows]

def call(root,outputs,write=True,**args):
    return series(root,outputs,req(1,**args),write=write)[0]

def success(result):
    assert not result["isError"],result
    return result["structuredContent"]

def bad(result,expect):
    assert result["isError"] and expect in result["content"][0]["text"],result

def no_lock(root):
    registry=root/".nora-pattern-writers"
    assert registry.is_dir() and not list(registry.iterdir())
    assert not [p for p in root.iterdir() if p.name.startswith(".nora-") and p!=registry]

with tempfile.TemporaryDirectory(prefix="nora-event-check-") as tmp:
    root, outputs = Path(tmp)/"assets", Path(tmp)/"outputs"
    root.mkdir();outputs.mkdir()
    for name in ("One.norn","Two.norn"):
        (root/name).write_bytes(PATTERN)
    first=success(call(root,outputs,action="read_events",name="One.norn",limit=1,start_tick=1,end_tick=480))
    assert (first["ppq"],first["event_count"])==(480,4)
    assert first["events"]==[[1,240,60,86,120]] and first["next_offset"]==2
    rev=first["revision"]
    second=success(call(root,outputs,action="read_events",name="One.norn",limit=1,start_tick=1,end_tick=480,offset=2,revision=rev,write=False))
    assert second["events"]==[[2,240,63,87,120]] and second["next_offset"] is None
    bad(call(root,outputs,action="read_events",name="One.norn",offset=1),"revision")
    bad(call(root,outputs,action="read_events",name="One.norn",limit=65),"range")
    edit=dict(action="patch_events",name="One.norn",revision=rev,edits=[dict(index=0,velocity=99)])
    bad(call(root,outputs,write=False,**edit),"read-only")
    changed=success(call(root,outputs,**edit))
    assert changed["edited"]==1 and changed["revision"]!=rev
    exact=PATTERN.replace(b"42 090",b"42 99")
    assert (root/"One.norn").read_bytes()==exact
    bad(call(root,outputs,**edit),"revision")
    bad(call(root,outputs,action="read_events",name="One.norn",offset=2,revision=rev),"revision")
    rev=changed["revision"]
    for rows,err in [([{"index":0}], "needs at least one"),
                     ([{"index":0,"velocity":0}], "range"),
                     ([{"index":4,"duration":5}], "range"),
                     ([{"index":0,"velocity":100},{"index":0,"key":49}], "duplicate"),
                     ([{"index":0,"velocity":100},{"index":1,"tick":800}], "time order"),
                     ([{"index":0,"arbitrary":100}],"unexpected"),
                     ([{"index":0,"velocity":100}]*33,"original event count")]:
        bad(call(root,outputs,action="patch_events",name="One.norn",revision=rev,edits=rows),err)
        assert (root/"One.norn").read_bytes()==exact
    (root/"Link.norn").symlink_to(root/"One.norn")
    os.link(root/"Two.norn",root/"Duplicate.norn")
    bad(call(root,outputs,action="read_events",name="Link.norn"),"not a link")
    bad(call(root,outputs,action="patch_events",name="Duplicate.norn",revision=rev,edits=[{"index":0,"key":10}]),"not a link")
    (root/"Link.norn").unlink();(root/"Duplicate.norn").unlink()

    # Deterministic ownership witness; one held marker can't block another
    # pattern. Root-wide operations still see it and refuse to publish.
    marker=root/".nora-pattern-writers"/"one.norn";marker.mkdir()
    sentinel=marker/"owned-by-other";sentinel.write_text("untouched")
    bad(call(root,outputs,action="patch_events",name="One.norn",revision=rev,edits=[{"index":0,"key":10}]),"pattern busy")
    bad(call(root,outputs,action="delete",name="One.norn",revision=rev),"pattern edits in progress")
    bad(call(root,outputs,action="export",name="One.norn"),"pattern edits in progress")
    bad(call(root,outputs,action="import",name="Other.norp"),"pattern edits in progress")
    assert not list(outputs.iterdir())
    two=success(call(root,outputs,action="read_events",name="Two.norn",limit=1))
    success(call(root,outputs,action="patch_events",name="Two.norn",revision=two["revision"],edits=[{"index":0,"key":10}]))
    assert sentinel.read_text()=="untouched"
    sentinel.unlink();marker.rmdir()
    gate=root/".nora-library-lock";gate.mkdir()
    bad(call(root,outputs,action="patch_events",name="One.norn",revision=rev,edits=[{"index":0,"key":10}]),"library transaction")
    gate.rmdir();no_lock(root)

    # A pipelined read from this connection is ordered after earlier edits.
    works=series(root,outputs,
        req(1,action="patch_events",name="One.norn",revision=rev,edits=[{"index":0,"key":55}]),
        req(2,action="read_events",name="One.norn",limit=1))
    assert success(works[0])["revision"]==success(works[1])["revision"]
    assert success(works[1])["events"][0][2]==55
    no_lock(root)

    # Real independent clients, including revision races on the same inode.
    def race(n, independent):
        names=[f"w{i}.norn" for i in range(n)] if independent else ["shared.norn"]*n
        initial=PATTERN
        for name in set(names):(root/name).write_bytes(initial)
        revision=success(call(root,outputs,action="read_events",name=names[0],limit=1))["revision"]
        ready=Barrier(n)
        def writer(i):
            ready.wait(timeout=10)
            return call(root,outputs,action="patch_events",name=names[i],revision=revision,edits=[{"index":0,"velocity":30+i}])
        with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
            results=list(pool.map(writer,range(n)))
        won=[i for i,row in enumerate(results) if not row["isError"]]
        assert len(won)==(n if independent else 1),results
        for i in won:
            assert (root/names[i]).read_bytes()==PATTERN.replace(b"42 090",f"42 {30+i}".encode())
        no_lock(root)
    race(4,True);race(64,True);race(4,False)
print("PASS: revision-pinned pages, atomic typed edits, no unrelated changes, pack barrier, 64 disjoint pattern writers, exact same-resource conflict")
