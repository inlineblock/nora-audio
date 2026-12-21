#!/usr/bin/env python3
"""A cold installed workspace can save an edited edition without its source archive."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

NORA=Path(os.environ["NORA"]).resolve()

def sha(f):
    digest=hashlib.sha256()
    with f.open("rb") as p:
        for block in iter(lambda:p.read(128*1024),b""):
            digest.update(block)
    return digest.hexdigest()

with tempfile.TemporaryDirectory(prefix="nora-portable-edition-") as tmp:
    base=Path(tmp).resolve()
    incoming,out,recipient=map(lambda n:base/n,("archives","outputs","recipient"))
    for p in [incoming,out,recipient]:p.mkdir()

    def rpc(root,action=None,name=None,writable=True,error=None,**options):
        cmd=[NORA,"mcp","--assets",root,"--outputs",out]
        if writable:cmd+=["--writable-assets"]
        initial={"method":"initialize","id":1,"params":{"protocolVersion":"2025-11-25"}}
        if action is None:
            request={"id":2,"method":"tools/list"}
        else:
            args=dict(action=action,name=name,**options)
            request={"id":2,"method":"tools/call","params":{"name":"nora_library","arguments":args}}
        payload="".join(json.dumps(dict(jsonrpc="2.0",**m))+"\n" for m in [initial,request])
        result=subprocess.run(cmd,input=payload,capture_output=True,text=True,check=True,timeout=20)
        r=next(v["result"] for v in map(json.loads,result.stdout.splitlines()) if v.get("id")==2)
        assert tmp not in result.stdout
        if action is None:return r
        if error is not None:
            messages=(error,) if isinstance(error,str) else error
            assert r["isError"] and any(text in r["content"][0]["text"] for text in messages),(args,r)
            return r
        assert not r["isError"],(args,r)
        return r["structuredContent"]

    props=next(t for t in rpc(incoming)["tools"] if t["name"]=="nora_library")["inputSchema"]["properties"]
    assert props["version"]["type"]=="string"
    with wave.open(str(incoming/"Hit.wav"),"wb") as f:
        f.setparams((1,2,48000,0,"NONE","raw"))
        f.writeframes(struct.pack("<960h",*([30,-30]*480)))
    (incoming/"Session.nora").write_text("mix 48000 1000\nlayer Hit.wav 0 1000 0 0\n")
    (incoming/"Notes.md").write_text("# Original notes\n")

    # Legacy v1 behavior remains separate from explicit indexed Save As.
    (incoming/"Beat.norn").write_text("pattern 1 480\nnote 0 60 60 120\n")
    legacy_text="pack 1 Legacy 1.0.0\npattern Beat.norn\n"
    legacy=incoming/"Legacy.norp"
    old_legacy=rpc(incoming,"create",legacy.name,text=legacy_text)
    before_legacy=sha(legacy)
    (incoming/"Legacy.txt").write_text(legacy_text)
    rpc(incoming,"archive_create","Legacy-1.0.1.norp",manifest="Legacy.txt",version="1.0.1",error="expected pack 2")
    assert not (incoming/"Legacy-1.0.1.norp").exists()
    reread=rpc(incoming,"get",legacy.name)
    assert reread["revision"]==old_legacy["revision"] and reread["text"]==legacy_text and sha(legacy)==before_legacy

    for kind,label,ext in [("project","Score","norie"),("pack","Kit","norp")]:
        identity=f"project 2 {label} 1.0.0 Session.nora" if kind=="project" else f"pack 2 {label} 1.0.0"
        raw=identity+" notes=Notes.md\n"+"sample Hit.wav CC0-1.0 Generated solely for this test | creator=Nora test fixture\nnotes Notes.md\nsong Session.nora\n"
        (incoming/"Source.txt").write_text(raw)
        original=f"{label}.{ext}"
        rpc(incoming,"archive_create",original,manifest="Source.txt")
        original_hash=sha(incoming/original)
        previous=rpc(incoming,"archive_inspect",original,member="Hit.wav")
        before=previous["member"]
        previous_revision=previous["revision"]
        working=incoming/rpc(incoming,"archive_import",original)["directory"]
        manifest_hash=sha(working/"MANIFEST.txt")
        assert not (working/original).is_file()
        fresh=rpc(working,"get","Notes.md")
        edited=fresh["text"]+"\n## Editable copy\nRevision for the new edition only.\n"
        rpc(working,"replace","Notes.md",text=edited,revision=fresh["revision"])
        rpc(working,"replace","Notes.md",text=fresh["text"],revision=fresh["revision"],error="stale")
        new=f"{label}-1.0.1.{ext}"
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.0",error="must increase")
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="0.9.0",error="must increase")
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.00.1",error="canonical")
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version=101,error="version string")
        rpc(working,"archive_create",original,manifest="MANIFEST.txt",version="1.0.1",error="exact versioned archive filename")
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.1",writable=False,error="read-only")
        assert not (working/new).exists()
        rpc(working,"archive_create",new,text=raw,version="1.0.1",error="needs manifest, not inline text")
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",text=raw,version="1.0.1",error="needs manifest, not inline text")
        assert not (working/new).exists()
        occupied=working/new
        sentinel=b"unrelated user bytes: do not overwrite"
        occupied.write_bytes(sentinel)
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.1",error="resource must not exist")
        assert occupied.read_bytes()==sentinel and sha(working/"MANIFEST.txt")==manifest_hash
        occupied.unlink()
        edition=rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.1")
        assert edition["archive"]==new and edition["name"]==label and edition["version"]=="1.0.1"
        assert edition["kind"]==kind and edition["notes"]=="Notes.md"
        assert rpc(working,"archive_get_notes",new)["text"]==edited
        assert rpc(working,"archive_inspect",new,member="Hit.wav")["member"]==before
        assert sha(working/"MANIFEST.txt")==manifest_hash and sha(incoming/original)==original_hash
        assert rpc(incoming,"archive_get_notes",original)["text"]==fresh["text"]
        rpc(working,"archive_export",new)
        assert sha(out/new)==sha(working/new)
        (recipient/new).write_bytes((out/new).read_bytes())
        reopened=recipient/rpc(recipient,"archive_import",new)["directory"]
        rows=(reopened/"MANIFEST.txt").read_text().splitlines()
        assert rows[0]==raw.splitlines()[0].replace("1.0.0","1.0.1",1)
        assert rows[1:]==raw.splitlines()[1:]
        assert sha(reopened/"Hit.wav")==sha(working/"Hit.wav") and (reopened/"Notes.md").read_text()==edited
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.1",error="resource must not exist")

        rev=rpc(working,"archive_inspect",new)["revision"]
        assert previous_revision!=rev
        rpc(working,"archive_retire",new,revision=previous_revision,error="stale")
        assert sha(working/new)==sha(out/new)
        rpc(working,"archive_retire",new,revision=rev)
        rpc(working,"archive_create",new,manifest="MANIFEST.txt",version="1.0.1",error="archive edition already exists or is retired")
        rev=rpc(working,"archive_inspect",new,retired=True)["revision"]
        rpc(working,"archive_restore",new,revision=rev)
        assert sha(working/new)==sha(out/new)

        # A same-edition import must not disturb the existing checkout.
        # Do not assert a new early-reject order: checksum-vs-install
        # validation was deliberately not changed in this source patch.
        rpc(recipient,"archive_import",new,error="installation already exists")
        assert sha(reopened/"Hit.wav")==sha(working/"Hit.wav") and (reopened/"Notes.md").read_text()==edited

        next_name=f"{label}-1.0.2.{ext}"
        audio=working/"Hit.wav"
        saved=working/"Unbound.wav"
        audio.rename(saved)
        refusal=rpc(working,"archive_create",next_name,manifest="MANIFEST.txt",version="1.0.2",error="missing archive or member")
        assert refusal["content"][0]["text"]=="missing archive or member"
        assert not (working/next_name).exists() and sha(working/"MANIFEST.txt")==manifest_hash
        saved.rename(audio)
        def attempt(_):
            # A sibling native process may contend for the same directory.
            # Busy is a refusal; after publication the same name is reserved.
            try:
                return rpc(working,"archive_create",next_name,manifest="MANIFEST.txt",version="1.0.2")
            except AssertionError as exc:
                response=exc.args[0]
                assert isinstance(response,tuple) and len(response)==2,response
                got=response[1]
                assert got["isError"] and any(e in got["content"][0]["text"] for e in
                    ("resource must not exist","library busy or not writable")),got
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            writers=list(pool.map(attempt,range(2)))
        assert sum(x is not None for x in writers)==1 and (working/next_name).is_file()
        assert sha(working/"MANIFEST.txt")==manifest_hash and sha(incoming/original)==original_hash
        assert rpc(working,"archive_inspect",next_name,member="Hit.wav")["member"]==before
        safe=base/"occupied-target"
        safe.mkdir(exist_ok=True)
        (safe/new).write_bytes((out/new).read_bytes())
        expected=safe/f"{label}-1.0.1"
        expected.symlink_to(reopened,target_is_directory=True)
        rpc(safe,"archive_import",new,error="installation already exists")
        assert expected.is_symlink() and (reopened/"Notes.md").read_text()==edited
print("PASS: native MCP cold edit/repack promotion, distinct canonical editions, exact rights, stale/retired/duplicate refusal, missing dependency and one winner per edition")
