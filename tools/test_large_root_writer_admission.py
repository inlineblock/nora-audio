#!/usr/bin/env python3
"""Same native API on an oversized harmless root; no render or private fixture required."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from threading import Barrier
import time

p=argparse.ArgumentParser()
p.add_argument("--nora", type=Path, default=os.environ.get("NORA"))
p.add_argument("--archive", type=Path, help="Optional pre-approved immutable indexed pack/project")
p.add_argument("--archive-sha256")
p.add_argument("--native-sha256")
p.add_argument("--stock",action="store_true")
p.add_argument("--receipt",type=Path)
a=p.parse_args()
assert a.nora is not None
nora=a.nora.resolve(strict=True)
PATTERN=b"pattern 1 480\nnote 0 62 90 20\n"
NOTE="# Root gate\n\nSmall note"
REGISTRY=".nora-pattern-writers"
GLOBAL=".nora-library-lock"
DISTRACTORS=16385
REQ=lambda d:(json.dumps(d,separators=(",",":"))+"\n").encode()
INIT=REQ({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}})
def sha(f):
    h=hashlib.sha256()
    with f.open("rb") as raw:
        for b in iter(lambda:raw.read(128*1024),b""):h.update(b)
    return h.hexdigest()

digest=sha(nora)
if a.native_sha256: assert digest==a.native_sha256
if a.archive:
    assert a.archive_sha256 and sha(a.archive)==a.archive_sha256
assert shutil.disk_usage(tempfile.gettempdir()).free>716800*1024+32*1024*1024
report={"nativeSHA256":digest,"stock":a.stock,"unrelatedEntries":DISTRACTORS,
        "actualRightsClearedArchive":bool(a.archive),"noRender":True,"rows":[]}

with tempfile.TemporaryDirectory(prefix="nora-large-root-writer-gate-") as tmp:
    folder=Path(tmp)
    small,root,output,foreign=(folder/z for z in ("small","large","output","unrelated"))
    for f in (small,root,output,foreign):f.mkdir()
    def call(r,label,action,error=None,retry=(),**args):
        command=[str(nora),"mcp","--assets",str(r),"--outputs",str(output),"--writable-assets"]
        req=REQ({"jsonrpc":"2.0","id":2,"method":"tools/call",
                 "params":{"name":"nora_library","arguments":{"action":action,**args}}})
        t=time.perf_counter()
        response=subprocess.run(command,input=INIT+req,capture_output=True,check=True,timeout=15)
        elapsed=(time.perf_counter()-t)*1000
        lines=response.stdout.splitlines(keepends=True)
        assert len(lines)==2 and str(folder).encode() not in lines[-1] and json.loads(lines[-1])["id"]==2,response
        result=json.loads(lines[-1])["result"]
        failure=result["content"][0]["text"] if result["isError"] else None
        if retry:
            if failure: assert any(v in failure for v in retry),(label,result)
        else:
            assert result["isError"]==(error is not None),(label,result)
            if error: assert error in failure,(label,result)
        report["rows"].append(dict(label=label,action=action,error=failure,requestBytes=len(req),
            responseBytes=len(lines[-1]),wallMsIncludingColdMCPInit=round(elapsed,3)))
        return result.get("structuredContent",{})

    for b in (small,root): (b/"One.norn").write_bytes(PATTERN)
    if a.archive:
        original=a.archive.resolve(strict=True)
    else:
        name="Library-Admission.norp"
        (small/"Extra.norn").write_bytes(PATTERN)
        call(small,"assemble bounded portable fixture","archive_create",name=name,
             text="pack 2 Library-Admission 1.0.0\npattern Extra.norn\npattern One.norn\n")
        original=small/name
    archive=original.name
    actual=sha(original)
    report["archiveSHA256"]=actual
    working=root/archive
    shutil.copyfile(original,working)
    assert sha(working)==actual
    tiny=call(small,"small scoped create control","create",name="Root.md",text=NOTE)
    assert (small/"Root.md").read_text()==NOTE
    for k in range(DISTRACTORS): (root/f"unrelated-{k:05d}.cache").touch()
    sentinel=root/"unrelated-00000.cache"
    sentinel.write_bytes(b"untouched")
    info=call(root,"immutable basename read amid distractors","archive_inspect",name=archive)
    assert info["members"]>=1
    cap="library exceeds 16384 entries"

    def busy_setup():
        book=root/REGISTRY
        assert book.is_dir() and stat.S_IMODE(book.stat().st_mode)==0o700 and not list(book.iterdir())
        mark=book/"one.norn"
        mark.mkdir(mode=0o700)
        signal=mark/"owner";signal.write_text("existing process")
        return book,mark,signal

    blocked=cap if a.stock else None
    result=call(root,"large exact same note create","create",blocked,name="Root.md",text=NOTE)
    assert (root/"Root.md").exists()!=a.stock
    if result: assert result==tiny
    assert call(small,"small safe loose delete control","delete",name="Root.md",
                revision=tiny["revision"])["deleted"]=="Root.md"
    assert not (small/"Root.md").exists()
    installed=call(root,"large immutable known-name archive import","archive_import",blocked,name=archive)
    assert not (root/GLOBAL).exists() and sha(working)==actual
    if installed:
        cold=root/installed["directory"]
        assert (cold/"MANIFEST.txt").is_file() and cold.is_dir()
        if not a.archive: assert (cold/"One.norn").read_bytes()==PATTERN
    members=call(root,"immutable large-root archive member page","archive_members",name=archive,limit=8)
    if a.archive:
        selected=next(m for m in members["items"] if m["role"] in ("sample","loop","stem","oneshot"))
        assert selected["rights"].get("license"),selected
    else:
        selected=next(m for m in members["items"] if m["name"]=="Extra.norn")
    selected_name=selected["name"]
    attached=call(root,"large same-root selected merge","archive_import",blocked,name=archive,
                  members=[selected_name],revision=info["revision"])
    assert (root/selected_name).exists()!=a.stock
    if attached:
        assert attached["copied"]==1 and attached["bytes"]==selected["bytes"] and attached["rights_preserved"]
        hs=hashlib.sha256()
        with working.open("rb") as raw:
            raw.seek(selected["offset"])
            left=selected["bytes"]
            while left:
                buf=raw.read(min(left,128*1024))
                assert buf
                hs.update(buf)
                left-=len(buf)
        assert sha(root/selected_name)==hs.hexdigest()
        alpha=call(root,"repeat same-root merge reuses exact asset","archive_import",name=archive,
                   members=[selected_name],revision=info["revision"])
        assert alpha["copied"]==0 and alpha["reused"]==1 and alpha["bytes"]==0
        if a.archive:
            looked=call(root,"same-root attached authorized recording retains claims",
                        "inspect",name=selected_name)
            assert looked["attached_rights"]=={
                "state":"current","role":selected["role"],"rights":selected["rights"]}
    inode=(working.stat().st_dev,working.stat().st_ino,working.stat().st_blocks)
    retired=call(root,"large exact archive retirement","archive_retire",blocked,
                 name=archive,revision=info["revision"])
    found=call(root,"fresh retired discovery without a remembered basename","list",
               "unexpected list option" if a.stock else None,retired=True,limit=1)
    if retired:
        assert found=={"items":[archive],"next_after":None}
        recovered=found["items"][0]
        there=root/".nora-retired"/recovered
        assert not working.exists() and sha(there)==actual
        assert (there.stat().st_dev,there.stat().st_ino,there.stat().st_blocks)==inode
        at=call(root,"scoped retired revision amid distractors","archive_inspect",name=recovered,retired=True)
        call(root,"old active revision cannot restore","archive_restore","stale archive revision",
             name=archive,revision=info["revision"])
        call(root,"large known archived edition restored without export","archive_restore",
             name=archive,revision=at["revision"])
        assert not there.exists() and sha(working)==actual and cold.is_dir()
        assert (working.stat().st_dev,working.stat().st_ino,working.stat().st_blocks)==inode
        assert call(root,"fresh retirement namespace empty after exact restore","list",
                    retired=True,limit=1)=={"items":[],"next_after":None}
    call(root,"listing budget deliberately independent","list",cap,kind="notes",limit=1)
    # Seed one identical ordinary file even on stock, where the legacy
    # admission wrongly refuses the legitimate tool create above.
    protected=root/"Protect.md"
    protected.write_text(NOTE)
    kept=call(root,"known resource revision remains scoped","get",name=protected.name)
    call(root,"dependency-sensitive loose deletion remains bounded","delete",
         cap if a.stock else "library too large to check dependencies",
         name=protected.name,revision=kept["revision"])
    assert protected.read_text()==NOTE

    rev=call(root,"read current scoped event revision","read_events",name="One.norn")["revision"]
    for k in range(12): (root/f"Split{k:02d}.norn").write_bytes(PATTERN)
    ready=Barrier(12)
    def write(k):
        ready.wait(timeout=10)
        return call(root,f"independent scoped client {k}","patch_events",name=f"Split{k:02d}.norn",revision=rev,
                    edits=[dict(index=0,velocity=50+k)])
    with ThreadPoolExecutor(max_workers=12) as pool: results=list(pool.map(write,range(12)))
    assert all(x["edited"]==1 for x in results)
    assert len({x["revision"] for x in results})==12
    assert all(f"62 {50+k} 20".encode() in (root/f"Split{k:02d}.norn").read_bytes() for k in range(12))

    if not a.stock:
        book,mark,signal=busy_setup()
        for alias in ("One.norn","oNe.norn"):
            call(root,"case-folded same lock "+alias,"patch_events","pattern busy",
                 name=alias,revision=rev,edits=[dict(index=0,key=64)])
        call(root,"held pattern marker blocks an actual archive publication","archive_create",
             "pattern edits in progress",name="Blocked.norp",
             text="pack 2 Blocked 1.0.0\npattern One.norn\n")
        assert not (root/"Blocked.norp").exists() and not (root/GLOBAL).exists()
        (foreign/"One.norn").write_bytes(PATTERN)
        call(foreign,"another root remains independent","patch_events",
             name="One.norn",revision=rev,edits=[dict(index=0,key=64)])
        assert signal.read_text()=="existing process" and (root/"One.norn").read_bytes()==PATTERN
        signal.unlink();mark.rmdir()
        root_gate=root/GLOBAL
        root_gate.mkdir(mode=0o700)
        call(root,"held global marker blocks actual scoped pattern edit","patch_events",
             "library transaction in progress",name="One.norn",revision=rev,edits=[dict(index=0,key=64)])
        assert root_gate.is_dir() and not list(book.iterdir())
        root_gate.rmdir()
        state=(foreign/"protected")
        state.write_text("untouched")
        book.rmdir()
        book.symlink_to(foreign,target_is_directory=True)
        for label,action,args in [
            ("invalid symlink global","create",dict(name="Never.md",text=NOTE)),
            ("invalid symlink local","patch_events",dict(name="One.norn",revision=rev,edits=[dict(index=0,key=64)])),
        ]:
            call(root,label,action,"private real directory",**args)
        assert book.is_symlink() and state.read_text()=="untouched" and not (root/GLOBAL).exists()
        book.unlink();book.mkdir(mode=0o755);book.chmod(0o755)
        call(root,"invalid public coordination directory","create","private real directory",name="Never.md",text=NOTE)
        assert not (root/"Never.md").exists() and not (root/GLOBAL).exists()
        book.chmod(0o700)
        retry=call(root,"normal operation after host fixture restoration","patch_events",name="One.norn",revision=rev,
                   edits=[dict(index=0,key=64)])
        assert retry["revision"]!=rev and not list(book.iterdir())
        call(root,"stale same-file mutation still guarded","patch_events","stale",
             name="One.norn",revision=rev,edits=[dict(index=0,key=65)])
        assert b"64 90 20" in (root/"One.norn").read_bytes()
        # Real independent clients publishing to the same large trusted
        # root. Forward progress is not assumed for a crossing admission;
        # every accepted archive must contain a whole before/after version.
        for k in range(4):
            current=root/"One.norn"
            before=current.read_bytes()
            old=call(root,"real archive/pattern contention read "+str(k),"read_events",name=current.name)
            key=65+k
            after=f"pattern 1 480\nnote 0 {key} 90 20\n".encode()
            identity=f"RaceGate{k}"
            crossing=Barrier(2)
            def fast():
                crossing.wait(timeout=10)
                return call(root,"real reciprocal pattern "+str(k),"patch_events",name=current.name,
                            revision=old["revision"],edits=[dict(index=0,key=key)],
                            retry=("library transaction in progress",))
            def whole():
                crossing.wait(timeout=10)
                return call(root,"real reciprocal archive "+str(k),"archive_create",name=identity+".norp",
                            text=f"pack 2 {identity} 1.0.0\npattern One.norn\n",
                            retry=("pattern edits in progress",))
            with ThreadPoolExecutor(max_workers=2) as pool:
                f,g=pool.submit(fast),pool.submit(whole)
                edited,packed=f.result(),g.result()
            expected=after if edited else before
            observed=current.read_bytes()
            # Pattern edit preserves unchanged source spacing and comments.
            assert observed==expected,(edited,observed,expected)
            assert (root/(identity+".norp")).exists()==bool(packed)
            if packed:
                receipt=call(root,"real reciprocal archive cold content "+str(k),"archive_import",
                             name=identity+".norp")
                assert (root/receipt["directory"]/current.name).read_bytes() in (before,observed)
            assert not list(book.iterdir()) and not (root/GLOBAL).exists()
        report["mixedWriterRaces"]=4

    assert sha(original)==actual and sha(working)==actual and sentinel.read_bytes()==b"untouched"
    assert not list(output.iterdir()) and not (root/GLOBAL).exists()
    report["totalCalls"]=len(report["rows"])
    report["parallelDisjointEditors"]=12

raw=json.dumps(report,indent=2,sort_keys=True)+"\n"
if a.receipt:
    with a.receipt.open("x") as f:f.write(raw)
print(f"PASS {'old refusal' if a.stock else 'large-root admission and both lock directions'}: "
      f"{report['totalCalls']} MCP calls, {DISTRACTORS} unrelated names, 12 independent editors")
