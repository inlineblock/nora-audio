#!/usr/bin/env python3
"""Scoped large instrument create/replace from original generated fixtures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import tempfile
from threading import Barrier
import time
import wave

p=argparse.ArgumentParser()
p.add_argument("--nora",type=Path,default=os.environ.get("NORA"))
p.add_argument("--exact-native-sha256")
p.add_argument("--receipt",type=Path)
p.add_argument("--stock",action="store_true")
a=p.parse_args()
assert a.nora is not None
nora=a.nora.resolve(strict=True)
TARGET="Band.nori"; SOURCE="Staged-Band.nori"; ALT1="Staged-AlternateA.nori"; ALT2="Staged-AlternateB.nori"
def sha(f):
    h=hashlib.sha256()
    with f.open("rb") as x:
        for page in iter(lambda:x.read(128*1024),b""):h.update(page)
    return h.hexdigest()
native=sha(nora)
if a.exact_native_sha256:assert native==a.exact_native_sha256
rows=[]
def wire(row):return (json.dumps(row,separators=(",",":"))+"\n").encode()
class MCP:
    def __init__(self,where,out,edit=True):
        argv=[nora,"mcp","--assets",where,"--outputs",out]
        if edit:argv+=["--writable-assets"]
        self.p=subprocess.Popen(list(map(str,argv)),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE,bufsize=0)
        self.s=selectors.DefaultSelector()
        self.s.register(self.p.stdout,selectors.EVENT_READ)
        self.n=0
        self.call("initialize","initialize",{"protocolVersion":"2025-11-25"},record=False)
    def call(self,label,method,params,fail=None,retry=(),record=True):
        self.n+=1
        req=wire(dict(jsonrpc="2.0",method=method,id=self.n,params=params))
        start=time.perf_counter()
        self.p.stdin.write(req)
        assert self.s.select(25),label
        raw=self.p.stdout.readline()
        data=json.loads(raw)
        assert data["id"]==self.n and "result" in data,(label,data)
        result=data["result"]
        error=result["content"][0]["text"] if result.get("isError") else None
        if retry:
            assert error is None or any(x in error for x in retry),(label,error)
        else:
            assert bool(error)==bool(fail) and (not fail or fail in error),(label,fail,error)
        if record:rows.append(dict(label=label,requestBytes=len(req),responseBytes=len(raw),
                                   error=error,wallMs=round((time.perf_counter()-start)*1000,3)))
        return result.get("structuredContent") if error is None else None
    def tool(self,label,tool,fail=None,retry=(),**args):
        return self.call(label,"tools/call",dict(name=tool,arguments=args),fail,retry)
    def lib(self,label,action,fail=None,retry=(),**args):
        return self.tool(label,"nora_library",fail,retry,action=action,**args)
    def inspect(self,label,name):
        return self.tool(label,"nora_inspect",asset=name,limit=2)
    def __enter__(self):return self
    def __exit__(self,e,v,t):
        if not self.p.stdin.closed:self.p.stdin.close()
        if e is not None and self.p.poll() is None:self.p.kill()
        rc=self.p.wait(10)
        if e is None:assert rc==0,self.p.stderr.read()
        self.s.close();self.p.stdout.close();self.p.stderr.close()

def stage_map(names):
    parts=["instrument 1 dynamics=recorded\n"]
    events=["mix 48000 135648\n","instrument P Band.nori\n"]
    offset=0
    for key in range(21,109):
        for band,lo in enumerate((1,33,65,97)):
            hi=min(lo+31,127)
            for take in range(4):
                name=names[(key+band*4+take)%len(names)]
                parts.append(f"zone {key} {key} {key} {lo} {hi} {name} gain=861 release=201\n")
                events.append(f"note P {offset} {key} {hi} duration=64\n")
                offset+=96
    assert len(parts)==1409 and offset==135168
    return "".join(parts).encode(),"".join(events)

with tempfile.TemporaryDirectory(prefix="nora-large-instrument-source-") as temp:
    work=Path(temp);root=work/"assets";out=work/"outputs";fresh=work/"cold";coldout=work/"cold-out"
    for q in (root,out,fresh,coldout):q.mkdir()
    names=[f"Generated-Take-{k:02d}.wav" for k in range(18)]
    for k,name in enumerate(names):
        with wave.open(str(root/name),"wb") as w:
            w.setparams((1,2,48000,0,"NONE","raw"))
            w.writeframes((1000+k).to_bytes(2,"little",signed=True)*1600)
    protected={n:sha(root/n) for n in names}
    raw,score=stage_map(names)
    assert len(raw)>65536 and len(raw)<96*1024-3000
    variant1=raw.replace(b"gain=861",b"gain=862",1)
    variant2=raw.replace(b"gain=861",b"gain=863",1)
    for n,body in [(SOURCE,raw),(ALT1,variant1),(ALT2,variant2)]:
        with (root/n).open("xb") as f:f.write(body)
    protected.update({n:sha(root/n) for n in (SOURCE,ALT1,ALT2)})
    with MCP(root,out) as c:
        c.lib("existing inline request limit is unchanged","create","empty or oversized source",
              name=TARGET,text=raw.decode())
        assert not (root/TARGET).exists()
        if a.stock:
            source=c.inspect("stock can inspect the already staged full map",SOURCE)
            assert source["bytes"]==len(raw) and source["zone_count"]==352
            c.lib("stock outside client cannot import the file","create","use text, not from",
                  name=TARGET,**{"from":SOURCE})
            assert not (root/TARGET).exists()
        else:
            source=c.inspect("source can be inspected without its body",SOURCE)
            assert source["bytes"]==len(raw) and source["zone_count"]==352
            for label,opts,error in (
                ("same folded basename",dict(name=SOURCE.lower(),from_value=SOURCE),"distinct basenames"),
                ("path outside root",dict(name=TARGET,from_value="../"+SOURCE),"scoped .nori"),
                ("wrong source type",dict(name=TARGET,from_value=names[0]),"scoped .nori"),
                ("stale source pin",dict(name=TARGET,from_value=SOURCE,from_revision="0"*16),"stale instrument source revision"),
                ("mixed text and staged source",dict(name=TARGET,from_value=SOURCE,text=raw[:40].decode()),"requires from alone"),
            ):
                opts["from"]=opts.pop("from_value")
                c.lib(label,"create",error,**opts)
                assert not (root/TARGET).exists()
            with MCP(root,out,False) as ro:
                ro.lib("non-writable assets reject staged creation","create","read-only",name=TARGET,**{"from":SOURCE})
            created=c.lib("create entire staged map","create",name=TARGET,
                          from_revision=source["revision"],**{"from":SOURCE})
            assert created["bytes"]==len(raw) and created["revision"]==source["revision"] and (root/TARGET).read_bytes()==raw
            assert rows[-1]["responseBytes"]<512 and rows[-1]["requestBytes"]<350
            c.lib("create never overwrites the target","create","resource must not exist",name=TARGET,**{"from":ALT1})
            c.lib("replace does not accept old destination revision","replace","stale revision",
                  name=TARGET,revision="0"*16,**{"from":ALT1})
            bad=root/"Bad.nori"
            bad.write_bytes(raw+b"not-a-zone\n")
            c.lib("late malformed source leaves old destination intact","replace","expected zone",
                  name=TARGET,revision=created["revision"],**{"from":bad.name})
            missing=root/"Missing.nori"
            missing.write_bytes(raw.replace(names[0].encode(),b"Missing-Recording.wav",1))
            c.lib("missing dependency leaves old destination intact","replace","missing library resource",
                  name=TARGET,revision=created["revision"],**{"from":missing.name})
            link=root/"Linked.nori";link.symlink_to(root/SOURCE)
            c.lib("staged symlink is never a source","replace","not a link",
                  name=TARGET,revision=created["revision"],**{"from":link.name})
            link.unlink()
            os.link(root/SOURCE,link)
            c.lib("staged hard link is never a source","replace","not a link",
                  name=TARGET,revision=created["revision"],**{"from":link.name})
            link.unlink()
            assert (root/TARGET).read_bytes()==raw and not (root/".nora-library-lock").exists()
            c.lib("author exact playable score", "create",name="Use.nora",text=score)
            preflight=c.tool("full 1408-take targeted program preflight","nora_preflight",recipe_file="Use.nora")
            assert preflight["frames"]==135648 and preflight["assets"]==18
            old_source=c.inspect("pinned replacement source before a host edit",ALT1)
            alt=root/ALT1
            mtime=alt.stat().st_mtime_ns
            alt.write_bytes(variant2);os.utime(alt,ns=(alt.stat().st_atime_ns,mtime))
            c.lib("same-length host source edit invalidates its old content pin","replace",
                  "stale instrument source revision",name=TARGET,revision=created["revision"],
                  from_revision=old_source["revision"],**{"from":ALT1})
            assert (root/TARGET).read_bytes()==raw and not (root/".nora-library-lock").exists()
            alt.write_bytes(variant1)
            other=c.inspect("replacement source revision",ALT1)
            changed=c.lib("replace atomically from another staged map","replace",name=TARGET,
                          revision=created["revision"],from_revision=other["revision"],**{"from":ALT1})
            assert changed["revision"]==other["revision"] and changed["revision"]!=created["revision"]
            assert (root/TARGET).read_bytes()==variant1 and rows[-1]["responseBytes"]<512 and rows[-1]["requestBytes"]<350
            ready=Barrier(2)
            def replace(which):
                with MCP(root,out) as peer:
                    ready.wait(timeout=10)
                    # The same target revision may admit one writer only.
                    old=peer.lib("competing independent writer "+which,"replace",name=TARGET,revision=changed["revision"],
                                 retry=("library busy", "stale revision"),**{"from":which})
                    return old,which
            with ThreadPoolExecutor(max_workers=2) as pool: got=list(pool.map(replace,[SOURCE,ALT2]))
            winners=[(x,k) for x,k in got if x]
            assert len(winners)==1 and (root/TARGET).read_bytes()==(root/winners[0][1]).read_bytes()
            assert not (root/".nora-library-lock").exists()
            observed=c.inspect("reopen exact winner without returning map text",TARGET)
            assert observed["revision"]==winners[0][0]["revision"] and observed["zone_count"]==352
            preflight=c.tool("winner sees same complete playable bank","nora_preflight",recipe_file="Use.nora")
            assert preflight["frames"]==135648 and preflight["assets"]==18
            # Only the explicit target and generated sources are packaged.
            manifest={TARGET:f"instrument {TARGET}","Use.nora":"song Use.nora"}
            for sample in names:manifest[sample]=f"sample {sample} CC0-1.0 Generated in the test"
            packtext="project 2 Imported-Band 1.0.0 Use.nora\n"+ "\n".join(manifest[k] for k in sorted(manifest,key=str.lower))+"\n"
            c.lib("portable package includes exact winning map, samples and claims","archive_create",
                  name="Imported-Band.norie",text=packtext)
            c.lib("cold package no less than 80 KiB .nori","archive_inspect",name="Imported-Band.norie",member=TARGET)
            claims=c.lib("archive rights exact","archive_members",name="Imported-Band.norie",limit=64)["items"]
            assert {m["name"]:m["rights"] for m in claims if m["name"] in names}=={
                name:{"license":"CC0-1.0","origin":"Generated in the test"} for name in names}
    if not a.stock:
        copied=fresh/"Imported-Band.norie"
        shutil.copyfile(root/copied.name,copied)
        with MCP(fresh,coldout) as c:
            package=c.lib("cold native import includes exact staged instrument","archive_import",name=copied.name)
            installed=fresh/package["directory"]
        assert sha(installed/TARGET)==sha(root/TARGET)
        assert all(sha(installed/n)==h for n,h in protected.items() if n in names)
        with MCP(installed,coldout,False) as c:
            c.tool("cold load verifies instrument dependencies","nora_preflight",recipe_file="Use.nora")
    assert all(sha(root/n)==h for n,h in protected.items())
    assert not (root/".nora-library-lock").exists()
    details={"nativeSHA256":native,"stock":a.stock,"exactAuthoredFileBytes":len(raw),"takeRows":1408,"groups":352,
             "fixture":"original synthetic WAVs and generated zones","rows":rows}
    if a.receipt:
        with a.receipt.open("x") as f:json.dump(details,f,indent=2,sort_keys=True);f.write("\n")
print(f"PASS: {'stock limitation' if a.stock else 'scoped create/replace and cold pack'}; {len(rows)} MCP calls; {len(raw)} staged bytes")
