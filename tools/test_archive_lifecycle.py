#!/usr/bin/env python3
"""Indexed resource and edition lifecycles, generated signal; no network."""
from pathlib import Path
import concurrent.futures, hashlib, json, math, os, struct, subprocess, tempfile, wave
from threading import Barrier

nora=Path(os.environ["NORA"]).resolve()
body="mix 48000 40000\ninstrument Kit Kit.nori\npattern Kit Beat.norn 0 120\neffect master preset Warm.nore\n"
instrument="instrument 1\nzone 36 36 36 1 127 Pulse.wav gain=1000\n"
notes="# Generated pack notes\n\nFixture created from scratch, no licensed recordings.\n"

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

with tempfile.TemporaryDirectory(prefix="nora-editions-") as tmp:
    work=Path(tmp);r=work/"assets";o=work/"out"
    r.mkdir();o.mkdir()
    with wave.open(str(r/"Pulse.wav"),"wb") as f:
        f.setparams((1,2,48000,0,"NONE","raw"))
        f.writeframes(struct.pack("<3000h",*(round(9000*math.sin(i/7)*(1-i/3000)) for i in range(3000))))
    (r/"Beat.norn").write_text("pattern 1 480\nnote 0 36 110 200\nnote 240 36 95 140\n")
    (r/"Warm.nore").write_text("effect 1\ngain 0:920\n")
    (r/"Session.nora").write_text(body)
    (r/"Notes.md").write_text(notes)

    def call(action, name=None, write=False, root=r, expected=True, **options):
        argv=[nora,"library","--assets",root,"--outputs",o]
        if write:argv+=["--writable-assets"]
        args=dict(action=action,**options)
        if name is not None:args["name"]=name
        p=subprocess.run(argv+[json.dumps(args)],text=True,capture_output=True,timeout=12)
        if expected is None:return p
        assert (p.returncode==0)==expected,(action,p.stderr,p.stdout)
        assert tmp not in p.stderr
        return json.loads(p.stdout) if expected else p.stderr

    def show(name,**opts):
        return call("archive_inspect",name,**opts)
    def manifest(filename,id,version,project=False,gap=False):
        title=f"project 2 {id} {version} Session.nora" if project else f"pack 2 {id} {version}"
        rows=["pattern Beat.norn","instrument Kit.nori","notes Notes.md","song Session.nora",
              "rack Warm.nore"]
        if not gap:rows.insert(3,"sample Pulse.wav CC0-1.0 Generated from a sine function for this test")
        text=title+" notes=Notes.md\n"+"\n".join(rows)+"\n"
        (r/filename).write_text(text)
        return text
    def render(root,name):
        p=o/name
        subprocess.run([nora,"eval","Session.nora","--out",str(p)],cwd=root,check=True,capture_output=True,timeout=15)
        return sha(p)

    unused=call("create","Unused.nore",write=True,text="effect 1\ngain 0:1000\n")
    assert call("delete","Unused.nore",write=True,revision=unused["revision"])["deleted"]=="Unused.nore"
    call("get","Unused.nore",expected=False)

    k=call("create","Kit.nori",write=True,text=instrument)
    assert call("get","Kit.nori")["text"]==instrument
    # Pin exact archive version and dependent install on disk.
    original="Edition.norp"
    v1=manifest("V1.txt","Edition","1.0.0")
    call("archive_create",original,write=True,manifest="V1.txt")
    before=sha(r/original)
    o1=show(original); rev=o1["revision"]
    assert rev==call("inspect",original)["revision"]
    first=r/call("archive_import",original,write=True)["directory"]
    assert (first/"MANIFEST.txt").read_text()==v1
    old_mix=render(first,"original.wav")

    # Edit resource, version pack and verify older package remains exact.
    updated=instrument.replace("gain=1000","gain=520")
    def bad(*args,**kw):return call(*args,expected=False,**kw)
    assert "stale" in bad("replace","Kit.nori",write=True,revision="0"*16,text=updated)
    updated_receipt=call("replace","Kit.nori",write=True,revision=k["revision"],text=updated)
    assert updated_receipt["revision"]!=k["revision"]
    assert "another resource" in bad("delete","Kit.nori",write=True,revision=updated_receipt["revision"])

    v2=manifest("V2.txt","Edition","1.1.0")
    manifest("Gap.txt","Edition","1.1.0",gap=True)
    manifest("Wrong.txt","Wrong","1.1.0")
    assert "read-only" in bad("archive_replace",original,revision=rev,manifest="V2.txt")
    assert "stale" in bad("archive_replace",original,write=True,revision="0"*16,manifest="V2.txt")
    assert "increase" in bad("archive_replace",original,write=True,revision=rev,manifest="V1.txt")
    assert "same archive identity" in bad("archive_replace",original,write=True,revision=rev,manifest="Wrong.txt")
    assert "missing archive member" in bad("archive_replace",original,write=True,revision=rev,manifest="Gap.txt")
    assert not (r/"Edition-1.1.0.norp").exists()
    def compete(_):
        return call("archive_replace",original,write=True,revision=rev,manifest="V2.txt",expected=None)
    with concurrent.futures.ThreadPoolExecutor(2) as threads:
        p=list(threads.map(compete,range(2)))
    assert sorted(x.returncode==0 for x in p)==[False,True]
    new=json.loads(next(x.stdout for x in p if x.returncode==0))
    published=new["archive"]
    assert published=="Edition-1.1.0.norp" and sha(r/original)==before
    original_rights=show(original,member="Pulse.wav")["member"]["rights"]
    newer_rights=show(published,member="Pulse.wav")["member"]["rights"]
    assert original_rights==newer_rights and original_rights["license"]=="CC0-1.0"
    assert call("archive_get_notes",published)["text"]==notes
    second=r/call("archive_import",published,write=True)["directory"]
    assert (second/"MANIFEST.txt").read_text()==v2
    assert (first/"Kit.nori").read_text()==instrument and (second/"Kit.nori").read_text()==updated
    assert sha(first/"Pulse.wav")==sha(second/"Pulse.wav")==sha(r/"Pulse.wav")
    new_mix=render(second,"updated.wav")
    assert old_mix!=new_mix
    assert "indexed v2" in bad("delete",published,write=True,revision=show(published)["revision"])
    assert "exists or is retired" in bad("archive_create","Edition-1.0.0.norp",write=True,manifest="V1.txt")
    # An unchanged old version can never fork two bytes into one new edition ID.
    published_hash=sha(r/published)
    retired_new=call("archive_retire",published,write=True,revision=show(published)["revision"])
    assert "exists or is retired" in bad("archive_replace",original,write=True,revision=rev,manifest="V2.txt")
    assert "missing archive" in bad("archive_replace",published,write=True,revision=retired_new["revision"],manifest="V2.txt")
    assert "stale" in bad("archive_replace",original,write=True,revision=retired_new["revision"],manifest="V2.txt")
    assert "exists or is retired" in bad("archive_create",published,write=True,manifest="V2.txt")
    assert not (r/published).exists()
    call("archive_restore",published,write=True,revision=retired_new["revision"])
    assert sha(r/published)==published_hash

    # Competing aliases for a *new* edition cannot both win, even across
    # processes. Retrying the other alias after the winner commits still loses.
    manifest("Duel.txt","Duel","1.0.0")
    aliases=["Duel.norp","Duel-1.0.0.norp"]
    barrier=Barrier(2)
    def attempt(alias):
        barrier.wait(10)
        return call("archive_create",alias,write=True,manifest="Duel.txt",expected=None)
    with concurrent.futures.ThreadPoolExecutor(2) as threads:
        outcomes=list(threads.map(attempt,aliases))
    assert sorted(x.returncode==0 for x in outcomes)==[False,True]
    winner=next(a for a in aliases if (r/a).is_file())
    loser=next(a for a in aliases if a!=winner)
    original_duel=sha(r/winner)
    assert "exists or is retired" in bad("archive_create",loser,write=True,manifest="Duel.txt")
    assert sha(r/winner)==original_duel and not (r/loser).exists()

    # The earlier valid retire/restore left only an empty private folder.
    folder=r/".nora-retired"
    assert not list(folder.iterdir())
    folder.rmdir()
    assert "stale" in bad("archive_retire",original,write=True,revision="0"*16)
    assert not folder.exists()
    gone=call("archive_retire",original,write=True,revision=rev)
    assert gone["retired"] and not (r/original).exists()
    assert original not in call("list")["items"]
    assert render(first,"unchanged-installed.wav")==old_mix
    assert show(original,retired=True)["revision"]==gone["revision"]
    assert "exists or is retired" in bad("archive_create","Edition-1.0.0.norp",write=True,manifest="V1.txt")
    assert "exists or is retired" in bad("archive_create",original,write=True,manifest="V1.txt")
    assert not (o/original).exists()
    assert "stale" in bad("archive_restore",original,write=True,revision="0"*16)
    (r/original).write_bytes(b"collision")
    assert "already exists" in bad("archive_restore",original,write=True,revision=gone["revision"])
    assert (r/original).read_bytes()==b"collision"
    (r/original).unlink()
    assert call("archive_restore",original,write=True,revision=gone["revision"])["retired"] is False
    assert sha(r/original)==before and call("inspect",original)["revision"]==show(original)["revision"]

    # Repeat lifecycle on a real editable project container, with the same
    # generated source and notes, and independent export/import of new edition.
    name="Show.norie"
    manifest("P1.txt","Show","2.0.0",project=True)
    manifest("P2.txt","Show","2.0.1",project=True)
    call("archive_create",name,write=True,manifest="P1.txt")
    project=show(name)
    result=call("archive_replace",name,write=True,revision=project["revision"],manifest="P2.txt")
    new_project=result["archive"]
    assert new_project=="Show-2.0.1.norie"
    assert call("inspect",new_project)["entry"]=="Session.nora"
    call("archive_export",new_project,write=True)
    assert sha(o/new_project)==sha(r/new_project)
    third=r/call("archive_import",new_project,write=True)["directory"]
    assert render(third,"project-reopen.wav")==new_mix
    g=call("archive_retire",new_project,write=True,revision=show(new_project)["revision"])
    assert render(third,"project-retired-reopen.wav")==new_mix
    call("archive_restore",new_project,write=True,revision=g["revision"])
    assert sha(o/new_project)==sha(r/new_project)
    # A linked retirement folder can't redirect any writer outside its root.
    (r/".nora-retired").rmdir()
    (r/".nora-retired").symlink_to(o,target_is_directory=True)
    assert "private real directory" in bad("archive_retire",name,write=True,revision=show(name)["revision"])
    assert not (o/name).exists()
    assert not any(p.name.startswith(".nora-library-lock") for p in r.iterdir())
    # CLI and long-lived MCP must expose the same explicit workflow.
    requests = [
        dict(id=1,method="initialize",params=dict(protocolVersion="2025-11-25")),
        dict(id=2,method="tools/list"),
        dict(id=3,method="tools/call",params=dict(name="nora_library",
            arguments=dict(action="archive_inspect",name=new_project))),
        dict(id=4,method="tools/call",params=dict(name="nora_library",
            arguments=dict(action="archive_retire",name=new_project,revision=show(new_project)["revision"]))),
    ]
    raw = "".join(json.dumps(dict(jsonrpc="2.0",**m))+"\n" for m in requests)
    mcp = subprocess.run([nora,"mcp","--assets",r,"--outputs",o],input=raw,text=True,capture_output=True,check=True,timeout=15)
    responses={x["id"]:x["result"] for x in map(json.loads,mcp.stdout.splitlines())}
    spec=next(r for r in responses[2]["tools"] if r["name"]=="nora_library")
    assert {"archive_replace","archive_retire","archive_restore"}<=set(spec["inputSchema"]["properties"]["action"]["enum"])
    assert responses[3]["structuredContent"]==show(new_project)
    assert responses[4]["isError"] and "read-only" in responses[4]["content"][0]["text"]
    assert (r/new_project).is_file()

print("PASS: synthetic resource CRUD, versioned pack/project replace, concurrent collision, exact rights/notes/dependencies, cold render, scoped retire and restore")
