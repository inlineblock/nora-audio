#!/usr/bin/env python3
"""A scoped selected closure attaches to an existing project without host copying its members."""
import hashlib
import json
import os
import selectors
import time
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

NORA=Path(os.environ["NORA"]).resolve()
def sha(p):
    total=hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            total.update(block)
    return total.hexdigest()

with tempfile.TemporaryDirectory(prefix="nora-select-") as raw:
    root=Path(raw);source=root/"source";out=root/"out";dest=root/"existing"
    for p in [source,out,dest]:p.mkdir()

    def rpc(assets,action,name=None,writable=True,error=None,**opts):
        params=dict(action=action,**opts)
        if name is not None:params["name"]=name
        wire=[dict(jsonrpc="2.0",id=0,method="initialize",params=dict(protocolVersion="2025-11-25")),
              dict(jsonrpc="2.0",id=2,method="tools/call",params=dict(name="nora_library",arguments=params))]
        argv=[NORA,"mcp","--assets",assets,"--outputs",out]
        if writable:argv+=["--writable-assets"]
        r=subprocess.run(argv,input="".join(json.dumps(z)+"\n" for z in wire),text=True,capture_output=True,check=True,timeout=20)
        reply=next(z["result"] for z in map(json.loads,r.stdout.splitlines()) if z.get("id")==2)
        assert raw not in r.stdout
        if error is not None:
            assert reply["isError"] and error in reply["content"][0]["text"],(params,reply)
            return
        assert not reply["isError"],(params,reply)
        return reply["structuredContent"]

    def signal(path,vol):
        with wave.open(str(path),"wb") as f:
            f.setparams((1,2,48000,0,"NONE","raw"))
            f.writeframes(struct.pack("<800h",*([vol,-vol]*400)))

    signal(source/"Soft.wav",1200);signal(source/"Hard.wav",2900)
    signal(dest/"Piano.wav",630)
    (dest/"Piano.nori").write_text("instrument 1\nzone 60 60 60 1 127 Piano.wav\n")
    (dest/"Project.nora").write_text("mix 48000 4000\ninstrument Piano Piano.nori\nnote Piano 0 60 120\n")
    origin="sample Piano.wav CC0-1.0 generated separately for the existing project\n"
    (dest/"MANIFEST.txt").write_text("project 2 Original 1.0.0 Project.nora\ninstrument Piano.nori\n"+origin+"song Project.nora\n")
    original={p.name:sha(p) for p in dest.iterdir()}
    (source/"Brush.nori").write_text("instrument 1\nzone 42 42 42 1 70 Soft.wav\nzone 42 42 42 71 127 Hard.wav\n")
    (source/"Pocket.norn").write_text("pattern 1 480\nnote 0 42 60 120\nnote 15 42 110 90 amp=0:1000,100:750\n")
    (source/"Other.norn").write_text("pattern 1 480\nnote 0 36 90 120\n")
    entries=["instrument Brush.nori","sample Hard.wav CC0-1.0 Independent fixture | creator=First Author",
        "pattern Other.norn","pattern Pocket.norn","sample Soft.wav CC0-1.0 Independent fixture | creator=Second Author"]
    (source/"Pack.txt").write_text("pack 2 BrushPack 1.0.0\n"+"\n".join(entries)+"\n")
    name="BrushPack.norp"
    rpc(source,"archive_create",name,manifest="Pack.txt")
    shutil.copyfile(source/name,dest/name)
    bundle=sha(dest/name)
    roots=["Brush.nori","Pocket.norn"]
    rev=rpc(dest,"archive_inspect",name)["revision"]
    p=rpc(dest,"archive_inspect",name,members=roots,revision=rev,writable=False,limit=2)
    q=rpc(dest,"archive_inspect",name,members=roots,revision=rev,writable=False,limit=2,offset=p["next_offset"])
    assert p["count"]==4 and q["next_offset"] is None
    assert {a["name"] for a in p["items"]+q["items"]}=={"Brush.nori","Pocket.norn","Soft.wav","Hard.wav"}
    assert all(a["state"]=="copy" for a in p["items"]+q["items"])
    assert not (dest/".nora-source-rights").exists() and not (dest/"Brush.nori").exists()
    rpc(dest,"archive_import",name,members=roots,revision=rev,writable=False,error="read-only")
    rpc(dest,"archive_import",name,members=roots,revision="0"*16,error="stale archive revision")
    assert set(x.name for x in dest.iterdir())==set(original)|{name}

    different=root/"different"
    wrong_claim=root/"wrong-claim"
    wrong_case=root/"wrong-case"
    symlink=root/"symlink"
    for p in [different,wrong_claim,wrong_case,symlink]:
        p.mkdir()
        shutil.copyfile(source/name,p/name)
    signal(different/"Soft.wav",42)
    shutil.copyfile(source/"Soft.wav",wrong_claim/"Soft.wav")
    (wrong_claim/"MANIFEST.txt").write_text("pack 2 Different 2.0.0\nsample Soft.wav LicenseRef-Conflict Fixture only | creator=Conflicting Name\n")
    shutil.copyfile(source/"Soft.wav",wrong_case/"soft.wav")
    (symlink/"Soft.wav").symlink_to(source/"Soft.wav")
    for p,err in [(different,"different existing bytes"),(wrong_claim,"rights metadata"),(wrong_case,"folded basename"),(symlink,"private regular files")]:
        before={q.name:q.read_bytes() for q in p.iterdir() if not q.is_symlink()}
        current=rpc(p,"archive_inspect",name)["revision"]
        rpc(p,"archive_import",name,members=roots,revision=current,error=err)
        assert before=={q.name:q.read_bytes() for q in p.iterdir() if not q.is_symlink()}
        assert not (p/"Brush.nori").exists() and not (p/".nora-source-rights").exists()

    # Verify reuse by inode, not just by output hash. Rights for the prior
    # piano file remain authoritative and its manifest is not rewritten.
    shutil.copyfile(source/"Soft.wav",dest/"Soft.wav")
    inode=(dest/"Soft.wav").stat().st_ino
    earlier=rpc(dest,"archive_inspect",name,members=roots,revision=rev)
    assert next(a for a in earlier["items"] if a["name"]=="Soft.wav")["state"]=="reuse"
    result=rpc(dest,"archive_import",name,members=roots,revision=rev)
    assert (result["copied"],result["reused"])==(3,1)
    assert (dest/"Soft.wav").stat().st_ino==inode
    assert all(sha(dest/k)==before for k,before in original.items())
    assert sha(dest/name)==bundle
    for n in ["Soft.wav","Hard.wav","Pocket.norn","Brush.nori"]:
        assert sha(dest/n)==sha(source/n) and (dest/n).stat().st_nlink==1
        raw_claim=(dest/".nora-source-rights"/n.lower()).read_text()
        assert next(row for row in entries if row.split()[1]==n) in raw_claim
    assert rpc(dest,"read_events","Pocket.norn")["amps"]==[[1,"0:1000,100:750"]]
    assert not (dest/"Other.norn").exists()
    assert (dest/"MANIFEST.txt").read_text().splitlines()[2] == origin.strip()
    second=rpc(dest,"archive_import",name,members=roots,revision=rev)
    assert (second["copied"],second["reused"],second["bytes"])==(0,4,0)

    (dest/"Joined.nora").write_text("mix 48000 4000\ninstrument Piano Piano.nori\ninstrument B Brush.nori\n"
        "note Piano 0 60 120\npattern B Pocket.norn 0 120\n")
    native=subprocess.run([NORA,"eval","Joined.nora","--out",out/"joined.wav"],cwd=dest,capture_output=True,check=True,timeout=20)
    assert (out/"joined.wav").stat().st_size>100
    assert not (dest/".nora-library-lock").exists()
    # A moderately large but valid, generated recording closure keeps the
    # private copy phase visible long enough to exercise real MCP interrupts.
    staging=root/"large-input";cancelled=root/"cancelled"
    staging.mkdir();cancelled.mkdir()
    count=7;frames=4_250_000
    for i in range(count):
        wave_name=f"Leaf{i}.wav"
        header=struct.pack("<4sI4s4sIHHIIHH4sI",b"RIFF",36+frames*4,b"WAVE",b"fmt ",16,1,2,48000,192000,4,16,b"data",frames*4)
        with (staging/wave_name).open("wb") as f:
            f.write(header);f.truncate(len(header)+frames*4)
    zone_rows="".join(f"zone {50+i} {50+i} {50+i} 1 127 Leaf{i}.wav\n" for i in range(count))
    (staging/"Large.nori").write_text("instrument 1\n"+zone_rows)
    rights_rows="".join(f"sample Leaf{i}.wav CC0-1.0 Sparse generated test fixture\n" for i in range(count))
    (staging/"Pack.txt").write_text("pack 2 Large 1.0.0\ninstrument Large.nori\n"+rights_rows)
    rpc(staging,"archive_create","Large.norp",manifest="Pack.txt")
    shutil.copyfile(staging/"Large.norp",cancelled/"Large.norp")
    before=sha(cancelled/"Large.norp")
    info=rpc(cancelled,"archive_inspect","Large.norp")
    def wire(i,method,params):
        msg=dict(jsonrpc="2.0",method=method,params=params)
        if i is not None:msg["id"]=i
        return json.dumps(msg).encode()+b"\n"
    proc=subprocess.Popen([NORA,"mcp","--assets",cancelled,"--outputs",out,"--writable-assets"],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    try:
        proc.stdin.write(wire(1,"initialize",dict(protocolVersion="2025-11-25")))
        with selectors.DefaultSelector() as wait:
            wait.register(proc.stdout,selectors.EVENT_READ)
            assert wait.select(8)
            assert json.loads(proc.stdout.readline())["id"]==1
        proc.stdin.write(wire(2,"tools/call",dict(name="nora_library",
            arguments=dict(action="archive_import",name="Large.norp",members=["Large.nori"],revision=info["revision"]))))
        deadline=time.monotonic()+10
        partial=False
        while time.monotonic()<deadline and not partial:
            for stage in (cancelled/".nora-library-lock"/"members").glob("Leaf*.wav"):
                try:
                    if 0<stage.stat().st_size<frames*4+44:partial=True;break
                except FileNotFoundError:
                    pass
            if not partial:time.sleep(.0005)
        assert partial,"cannot observe private staged audio before cancellation"
        output,logs=proc.communicate(wire(None,"notifications/cancelled",dict(requestId=2))+
            wire(3,"tools/call",dict(name="nora_library",arguments=dict(action="archive_inspect",name="Large.norp"))),timeout=30)
    except BaseException:
        proc.kill();proc.communicate();raise
    assert not proc.returncode,logs
    replies={m["id"]:m["result"] for m in map(json.loads,output.splitlines())}
    assert set(replies)=={3} and not replies[3]["isError"],replies
    assert [p.name for p in cancelled.iterdir()]==["Large.norp"] and sha(cancelled/"Large.norp")==before
    # The old binary refused a >16MiB selected WAV even when the codec
    # supports it. This sparse complete valid sample exercises the exact
    # same bound and streaming validator used by loose archive material.
    selected=rpc(cancelled,"archive_import","Large.norp",members=["Leaf0.wav"],revision=info["revision"])
    assert (selected["copied"],selected["reused"],selected["bytes"])==(1,0,17_000_044)
    assert sha(cancelled/"Leaf0.wav")==sha(staging/"Leaf0.wav")
    assert not (cancelled/"Large.nori").exists() and not (cancelled/"Leaf1.wav").exists()

    # The immutable container format intentionally records original bytes;
    # it does not decode recordings when archiving. Selected publication
    # is an editable asset handoff and must pass the full native codec.
    damaged=root/"damaged";unpacked=root/"damaged-target"
    damaged.mkdir();unpacked.mkdir()
    signal(damaged/"Good.wav",1000)
    invalid=struct.pack("<4sI4s4sIHHIIHH4sI",b"RIFF",40,b"WAVE",b"fmt ",16,3,1,48000,192000,4,32,b"data",4)+struct.pack("<I",0x7fc00000)
    (damaged/"ZBad.wav").write_bytes(invalid)
    (damaged/"Unsafe.nori").write_text("instrument 1\nzone 36 36 36 1 127 Good.wav\nzone 42 42 42 1 127 ZBad.wav\n")
    (damaged/"Pack.txt").write_text("pack 2 Damaged 1.0.0\nsample Good.wav CC0-1.0 Generated fixture\ninstrument Unsafe.nori\nsample ZBad.wav CC0-1.0 Generated negative fixture\n")
    rpc(damaged,"archive_create","Damaged.norp",manifest="Pack.txt")
    shutil.copyfile(damaged/"Damaged.norp",unpacked/"Damaged.norp")
    di=rpc(unpacked,"archive_inspect","Damaged.norp",members=["Unsafe.nori"])
    assert di["count"]==3
    rpc(unpacked,"archive_import","Damaged.norp",members=["Unsafe.nori"],revision=di["revision"],error="NaN or infinity")
    assert set(x.name for x in unpacked.iterdir())=={"Damaged.norp"}

print("PASS: selection/attach, byte and rights conflicts, previous-project preservation, native playback, large codec-sized WAV, corrupted float refusal and staged cancellation")
