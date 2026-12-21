#!/usr/bin/env python3
"""Use original synthetic audio to isolate missing standalone clip diagnostics."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

NORA=Path(os.environ["NORA"]).resolve(strict=True)
CLIP="Standalone.wav"
THERE="Already-Here.wav"
DEST="Session.nora"
PACK="Scope-Clips.norp"
MANIFEST=("pack 2 Scope-Clips 1.0.0\n"
          "pattern Guide.norn\n"
          "sample Standalone.wav CC0-1.0 Original generated fixture | creator=Nora tests\n")
TEXT="mix 48000 2000\nlayer Standalone.wav 0 1000 0 0\n"

def call(assets,out,tool,params,writable=False):
    req=[{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
         {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"nora_"+tool,"arguments":params}}]
    argv=[NORA,"mcp","--assets",assets,"--outputs",out]
    if writable:argv.append("--writable-assets")
    answer=subprocess.run(argv,input="".join(json.dumps(q)+"\n" for q in req),text=True,
                          capture_output=True,check=True,timeout=10)
    return next(row["result"] for row in map(json.loads,answer.stdout.splitlines()) if row["id"]==2)

def good(r):
    assert not r.get("isError"),r
    return r["structuredContent"]

def write_fixture(target):
    with wave.open(str(target),"wb") as w:
        w.setparams((1,2,48000,0,"NONE","raw"))
        w.writeframes(b"\xb0\x02\x14\x01"*320)

def proof(assets):
    return {p.name:(p.stat().st_ino,hashlib.sha256(p.read_bytes()).hexdigest())
            for p in assets.iterdir() if p.is_file()}

def exact_fail(r,line,reason):
    assert r.get("isError"),r
    assert r["structuredContent"]==dict(ok=False,line=line,field="asset",error=reason,resource=CLIP),r
    assert r["content"][0]["text"].endswith("could not read the scoped clip "+CLIP),r
    assert "/" not in r["content"][0]["text"] and len(json.dumps(r).encode())<450

with tempfile.TemporaryDirectory(prefix="nora-missing-scoped-clip-") as t:
    root=Path(t); assets=root/"assets";out=root/"outputs";donor=root/"donor"
    for p in (assets,out,donor):p.mkdir()
    write_fixture(donor/CLIP)
    (donor/"Guide.norn").write_text("pattern 1 480\nnote 0 60 81 110\n")
    write_fixture(assets/THERE)
    good(call(donor,out,"library",dict(action="archive_create",name=PACK,text=MANIFEST),True))
    shutil.copyfile(donor/PACK,assets/PACK)
    plan=good(call(assets,out,"library",dict(action="archive_inspect",name=PACK,members=["Guide.norn"])))
    good(call(assets,out,"library",dict(action="archive_import",name=PACK,members=["Guide.norn"],
                                        revision=plan["revision"]),True))
    assert (assets/"Guide.norn").is_file() and not (assets/CLIP).exists()
    baseline=good(call(assets,out,"library",dict(action="create",name=DEST,
                        text=TEXT.replace(CLIP,THERE)),True))
    (assets/"Draft.nora").write_text(TEXT)
    names={p.name for p in assets.iterdir()}
    files=proof(assets)
    for source in (dict(recipe=TEXT),dict(recipe_file="Draft.nora")):
        exact_fail(call(assets,out,"preflight",source),2,"cannot read asset")
    exact_fail(call(assets,out,"library",dict(action="create",name="Not-Yet.nora",text=TEXT),True),
               None,"missing library resource")
    exact_fail(call(assets,out,"library",dict(action="replace",name=DEST,text=TEXT,
               revision=baseline["revision"]),True),None,"missing library resource")
    stale=call(assets,out,"library",dict(action="replace",name=DEST,text=TEXT,
               revision="0"*16),True)
    assert stale["isError"] and "stale" in stale["content"][0]["text"] and CLIP not in json.dumps(stale)
    for path in ("../Standalone.wav","/private-location/Not-Scoped.wav"):
        for tool,options in (("preflight",dict(recipe=TEXT.replace(CLIP,path))),
          ("library",dict(action="create",name="Out-Of-Scope.nora",text=TEXT.replace(CLIP,path)))):
            bad=call(assets,out,tool,options,True)
            assert bad["isError"] and path not in json.dumps(bad),bad
            assert (bad.get("structuredContent") or {}).get("resource") is None,bad
    assert {p.name for p in assets.iterdir()}==names and proof(assets)==files and not list(out.iterdir())
    assert not (assets/CLIP).exists()
    explicit=good(call(assets,out,"library",dict(action="archive_inspect",name=PACK,members=[CLIP])))
    good(call(assets,out,"library",dict(action="archive_import",name=PACK,members=[CLIP],
                                        revision=explicit["revision"]),True))
    assert (assets/CLIP).read_bytes()==(donor/CLIP).read_bytes()
    assert good(call(assets,out,"preflight",dict(recipe_file="Draft.nora")))["frames"]==2000
    good(call(assets,out,"library",dict(action="create",name="Ready.nora",text=TEXT),True))
    good(call(assets,out,"library",dict(action="replace",name=DEST,text=TEXT,revision=baseline["revision"]),True))
    assert (assets/DEST).read_text()==TEXT and not list(out.iterdir())
print("PASS: exact scoped missing clip in inline/stored validation; no publication or path leak; explicit attachment clears refusal")
