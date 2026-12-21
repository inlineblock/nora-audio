#!/usr/bin/env python3
"""A large opened atlas revision is actionable without a file export."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

native=Path(os.environ["NORA"]).resolve()
def rpc(root,out,tool,opts,expect=None):
    rows=(
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
        {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"nora_"+tool,"arguments":opts}},
    )
    req="".join(json.dumps(row,separators=(",",":"))+"\n" for row in rows)
    run=subprocess.run([native,"mcp","--assets",root,"--outputs",out,"--writable-assets"],
                     input=req,text=True,capture_output=True,check=True,timeout=20)
    line=run.stdout.splitlines()[-1]
    assert json.loads(line)["id"]==2
    q=json.loads(line)["result"]
    if expect is not None:
        assert q["isError"] and expect in q["content"][0]["text"],q
        return None
    assert not q["isError"],q
    return q["structuredContent"]

def cli(root,opts,expect=None):
    run=subprocess.run([native,*opts],cwd=root,capture_output=True,text=True,timeout=20)
    if expect:
        assert run.returncode==1 and expect in run.stderr and not run.stdout,run
        return
    assert run.returncode==0 and not run.stderr,run
    assert len(run.stdout.encode())<17*1024
    return json.loads(run.stdout)

with tempfile.TemporaryDirectory(prefix="nora-atlas-revision-") as td:
    root=Path(td); assets=root/"assets"; out=root/"out";assets.mkdir();out.mkdir()
    recording="Sample-Take.wav"
    with wave.open(str(assets/recording),"wb") as w:
        w.setparams((1,2,48000,0,"NONE","not compressed"))
        w.writeframes(struct.pack("<hh",500,-500)*300)
    raw="instrument 1 dynamics=recorded\r\n# comment-A\r\n"+"\r\n".join(
        f"zone {key} {key} {key} {lo} {min(lo+31,127)} {recording}"
        for key in range(21,109) for lo in (1,33,65,97) for _ in range(4))
    assert 32768<len(raw.encode())<65536 and not raw.endswith("\n")
    name="Session-Atlas.nori"
    def library(action,expect=None,**kw):
        return rpc(assets,out,"library",{"action":action,"name":name,**kw},expect)
    def inspect(expect=None,**kw):
        return rpc(assets,out,"inspect",{"asset":name,**kw},expect)
    path=assets/name
    created=library("create",text=raw)
    assert path.read_bytes()==raw.encode()
    library("get","zone pages")
    library("inspect","zone pages")
    start=inspect(limit=8)
    revision=start["revision"]
    assert cli(assets,["inspect",name])==inspect()
    assert cli(assets,["inspect",name,"--limit","8"])==start
    cli(assets,["inspect",str(path),"--limit","8"],"invalid invocation")
    cli(assets,["inspect",str(path)],"expected native FLAC or WAV")
    cli(assets,["inspect","../assets/"+name,"--limit","8"],"invalid invocation")
    alias=assets/"Alias.nori"
    alias.symlink_to(name)
    cli(assets,["inspect",alias.name],"not a link")
    alias.unlink()
    os.link(path,alias)
    cli(assets,["inspect",alias.name],"not a link")
    alias.unlink()
    cli(assets,["inspect",name,"--offset","8"],"restart at offset 0")
    cli(assets,["inspect",name,"--revision","0000000000000000"],"restart at offset 0")
    cli(assets,["inspect",name,"--limit","65"],"instrument page limit")
    cli(assets,["inspect",name,"--limit","8","--limit","16"],"expected inspect FILE.nori")
    cli(assets,["inspect",name,"--offset"],"expected inspect FILE.nori")
    off=0; seen=[]
    while off is not None:
        p=cli(assets,["inspect",name,"--limit","64","--offset",str(off),"--revision",revision])
        assert p==inspect(limit=64,offset=off,revision=revision)
        seen.extend(p["zones"]); off=p["next_offset"]
        assert len(seen)<=352
    assert len(seen)==352
    assert revision==created["revision"] and start["bytes"]==len(raw.encode())
    assert start["zone_count"]==352 and start["next_offset"]==8 and len(start["zones"])==8
    assert inspect(revision=revision,limit=8)==start
    inspect("restart at offset 0",offset=8)
    inspect("restart at offset 0",revision="0000000000000000",offset=8)
    inspect("restart at offset 0",revision=0)
    page=inspect(revision=revision,offset=8,limit=64)
    assert page["revision"]==revision and page["next_offset"]==72
    assert page["zones"][0]["keys"]==[23,23]
    end=inspect(revision=revision,offset=320,limit=64)
    assert len(end["zones"])==32 and end["next_offset"] is None
    assert inspect(revision=revision,offset=352)["zones"]==[]
    # Same byte count and no parse-tree change; stale metadata still
    # detects the authored source edit rather than hashing summaries.
    new=raw.replace("comment-A","comment-B")
    assert len(new)==len(raw)
    changed=library("replace",text=new,revision=revision)
    assert new.encode()==path.read_bytes() and changed["revision"]!=revision
    inspect("restart at offset 0",revision=revision,offset=8)
    inspect("restart at offset 0",revision=revision,offset=0)
    library("replace","missing or stale revision",text=raw,revision=revision)
    newer=inspect(limit=8)
    assert newer["revision"]==changed["revision"] and newer["zones"]==start["zones"] and not any(out.iterdir())
    cli(assets,["inspect",name,"--offset","8","--revision",revision],"restart at offset 0")
    assert cli(assets,["inspect",name,"--limit","8"])==newer
    # A CLI-only editor can obtain both guards and replace from a staged file.
    staged="Staged-Atlas.nori"
    (assets/staged).write_bytes(raw.encode())
    source=cli(assets,["inspect",staged,"--limit","1"])
    old_cli=cli(assets,["inspect",name,"--limit","1"])
    def replace(rev,expect=None):
        args={"action":"replace","name":name,"from":staged,"revision":rev,
              "from_revision":source["revision"]}
        return cli(assets,["library","--assets",assets,"--outputs",out,
                          "--writable-assets",json.dumps(args)],expect)
    saved=replace(old_cli["revision"])
    assert saved["revision"]==source["revision"] and path.read_bytes()==raw.encode()
    assert cli(assets,["inspect",name,"--limit","1"])==inspect(limit=1)
    replace(old_cli["revision"],"stale revision")
    cli(assets,["inspect",name,"--offset","8","--revision",old_cli["revision"]],"restart at offset 0")
    assert (assets/staged).read_bytes()==raw.encode() and path.read_bytes()==raw.encode() and not any(out.iterdir())
    # Existing non-instrument CLI behavior and MCP restrictions stay unchanged.
    assert cli(assets,["inspect",recording])["frames"]==600
    cli(assets,["inspect",recording,"--limit","1"],"invalid invocation")
    # Regular audio and output handles do not silently accept .nori-only fields.
    rpc(assets,out,"inspect",{"asset":recording,"revision":newer["revision"]},"only instrument")
    rpc(assets,out,"inspect",{"artifact":"nora-output:"+"0"*32,"revision":newer["revision"]},"only instrument")
print("PASS: bounded large atlas revision, strict stale pagination, CRLF/EOF source bytes, guarded edit with no exported copy")
