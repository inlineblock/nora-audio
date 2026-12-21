#!/usr/bin/env python3
"""Large file-backed instrument declarations, paged inspection, exact indexed pack reuse."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave

exe=Path(os.environ["NORA"]).resolve()

def sha(p):
    digest = hashlib.sha256()
    with p.open("rb") as stream:
        for block in iter(lambda: stream.read(128 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def write_wave(path,amp):
    with wave.open(str(path),"wb") as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(48000)
        w.writeframes(struct.pack("<hhhh",amp,-amp,amp,-amp)*256)

def rpc(assets,out,tool,args,bad=None):
    init={"method":"initialize","params":{"protocolVersion":"2025-11-25"}}
    req={"method":"tools/call","params":{"name":"nora_"+tool,"arguments":args}}
    stdin="".join(json.dumps(dict(jsonrpc="2.0",id=i,**x),separators=(",",":"))+"\n" for i,x in enumerate((init,req)))
    p=subprocess.run([exe,"mcp","--assets",assets,"--outputs",out,"--writable-assets"],
        input=stdin,capture_output=True,text=True,timeout=22)
    assert not p.returncode,(p.stderr,p.stdout)
    reply=p.stdout.splitlines()[-1]
    raw=json.loads(reply);r=raw["result"]
    if bad is not None:
        assert r["isError"] and bad in r["content"][0]["text"],r
        return
    assert not r["isError"],r
    return r["structuredContent"],len(reply.encode())

with tempfile.TemporaryDirectory(prefix="nora-instrument-capacity-") as td:
    root=Path(td);assets=root/"assets";out=root/"out";outside=root/"cold"
    for d in [assets,out,outside]:d.mkdir()
    files=[f"Generated-Nora-Layering-Alternate-Take-{i:02}.wav" for i in range(4)]
    amps=[780,1560,3120,6240]
    for name,amp in zip(files,amps):write_wave(assets/name,amp)
    header="instrument 1 dynamics=recorded\n"
    for i in range(18):
        (assets/f"Lane-{i:02}.nori").write_text(header+f"zone 68 68 68 1 127 {files[i%4]}\n")
    def ensemble(n):
        return "mix 48000 40000\n"+"".join(f"instrument lane{i} Lane-{i:02}.nori\n" for i in range(n))+\
            "".join(f"note lane{i} {i*2000} 68 84 duration=500\n" for i in range(n))
    for n in (16,17,18):
        e,_=rpc(assets,out,"eval",dict(recipe=ensemble(n),output=f"Ensemble-{n}.wav",format="pcm24"))
        assert (out/e["artifact"]).stat().st_size>200000
    with wave.open(str(out/"Ensemble-16.wav"),"rb") as w: old=w.readframes(32000)
    with wave.open(str(out/"Ensemble-18.wav"),"rb") as w:
        assert old==w.readframes(32000) and any(w.readframes(8000))

    suffixes=[
        f"zone {key} {key} {key} {lo} {min(lo+31,127)} {filename}\n"
        for key in range(21,109) for lo in (1,33,65,97) for filename in files
    ]
    assert len(suffixes)==1408
    full=header+"".join(suffixes)
    assert len(full)>65536
    (assets/"Piano.nori").write_text(full)
    (assets/"Zones257.nori").write_text(header+"".join(suffixes[::4][:257]))
    pg,_=rpc(assets,out,"inspect",dict(asset="Zones257.nori",limit=8))
    assert pg["zone_count"]==257 and len(pg["zones"])==8 and pg["next_offset"]==8
    full_count=0
    fetched=[]
    revision=None
    while full_count<352:
        opts=dict(asset="Piano.nori",offset=full_count,limit=64)
        if revision is not None:opts["revision"]=revision
        page,nbytes=rpc(assets,out,"inspect",opts)
        if revision is None:revision=page["revision"]
        assert page["revision"]==revision and page["bytes"]==len(full.encode())
        assert page["zone_count"]==352 and nbytes<17*1024
        fetched+=page["zones"]
        full_count+=len(page["zones"])
        assert page["next_offset"]==(full_count if full_count<352 else None)
    assert len(fetched)==352 and all(z["takes"]==4 for z in fetched)
    assert fetched[0]["keys"]==[21,21] and fetched[-1]["keys"]==[108,108]
    rpc(assets,out,"inspect",dict(asset="Piano.nori",limit=65),"page limit")
    rpc(assets,out,"inspect",dict(asset="Piano.nori",offset="2"),"page offset")
    rpc(assets,out,"inspect",dict(asset=files[0],offset=1),"only instrument")
    (assets/"Overlap.nori").write_text(full+f"zone 21 21 21 10 12 {files[0]}\n")
    rpc(assets,out,"inspect",dict(asset="Overlap.nori"),"overlapping instrument zones")
    (assets/"OversizedLine.nori").write_text(header+"#"+("x"*4097)+"\n")
    rpc(assets,out,"inspect",dict(asset="OversizedLine.nori"),"4096")
    # Every valid velocity may independently select a sample at one MIDI
    # key; no 'dense velocity coverage' rule excludes adjacent sparse keys.
    sparse_name="SparseBounds.nori"
    sparse=(header+f"zone 0 24 12 1 1 {files[0]}\n"+
        "".join(f"zone 64 64 64 {v} {v} {files[v%4]}\n" for v in range(127,0,-1))+
        f"zone 127 127 127 127 127 {files[3]}\n")
    (assets/sparse_name).write_text(sparse)
    head,_=rpc(assets,out,"inspect",dict(asset=sparse_name,limit=1))
    pgs,sz=rpc(assets,out,"inspect",dict(asset=sparse_name,offset=127,limit=64,revision=head["revision"]))
    assert pgs["zone_count"]==129 and len(pgs["zones"])==2 and pgs["next_offset"] is None
    assert pgs["zones"][-1]["keys"]==[127,127] and sz<2048
    parts="mix 48000 10000\ninstrument S SparseBounds.nori\n"
    for key,velocity in ((0,1),(24,1),(64,1),(64,127),(127,127)):
        rpc(assets,out,"preflight",dict(recipe=parts+f"note S 0 {key} {velocity} duration=100\n"))
    for key,velocity in ((0,2),(25,1),(63,64),(65,64),(127,126)):
        rpc(assets,out,"preflight",dict(recipe=parts+f"note S 0 {key} {velocity} duration=100\n"),"no instrument zone")
    (assets/"MalformedOverlap.nori").write_text(sparse+f"zone 63 65 64 64 64 {files[0]}\n")
    rpc(assets,out,"inspect",dict(asset="MalformedOverlap.nori"),"overlapping instrument zones")

    one=header+f"zone 64 64 64 1 127 {files[0]}\n"
    boundary=one+"#"+"x"*4094+"\n"
    edge_names=["ExactLine.nori","TerminatorFree.nori","OverLine.nori","BadControl.nori","BadUTF.nori"]
    (assets/edge_names[0]).write_text(boundary)
    (assets/edge_names[1]).write_text(one+"#"+"x"*4095)
    (assets/edge_names[2]).write_text(boundary[:-1]+"x\n")
    (assets/edge_names[3]).write_bytes((one+"#").encode()+bytes([0])+b"\n")
    (assets/edge_names[4]).write_bytes((one+"#").encode()+bytes([255])+b"\n")
    for name in edge_names[:2]:
        a0,_=rpc(assets,out,"inspect",dict(asset=name))
        assert a0["zone_count"]==1
    rpc(assets,out,"library",dict(action="create",name="InlineExact.nori",text=boundary))
    rpc(assets,out,"library",dict(action="create",name="InlineLong.nori",text=boundary[:-1]+"x\n"),"4096")
    assert not (assets/"InlineLong.nori").exists()
    for name,direct,boxed in zip(edge_names[2:],["4096","control in source","UTF-8"],
                                 ["supported bound","control in source","UTF-8"]):
        rpc(assets,out,"inspect",dict(asset=name),direct)
        members2=sorted((name,files[0]),key=str.lower)
        rows2={name:f"instrument {name}",files[0]:f"sample {files[0]} CC0-1.0 Nora test wave"}
        txt="pack 2 Malformed 1.0.0\n"+"\n".join(rows2[n] for n in members2)+"\n"
        rpc(assets,out,"library",dict(action="archive_create",name="Malformed.norp",text=txt),boxed)
        assert not (assets/"Malformed.norp").exists()
    recipe="mix 48000 10000\ninstrument T Piano.nori\n"+"".join(
        f"note T {i*1600} 108 112 duration=500\n" for i in range(4))
    (assets/"Piano-Try.nora").write_text(recipe)
    e,_=rpc(assets,out,"eval",dict(recipe=recipe,output="Before.wav",channels=1))
    with wave.open(str(out/e["artifact"]),"rb") as w:
        ys=struct.unpack("<"+"h"*w.getnframes(),w.readframes(w.getnframes()))
    assert [max(abs(x) for x in ys[i*1600:i*1600+256]) for i in range(4)]==amps
    rows={n:f"sample {n} CC0-1.0 Generated test wave" for n in files}
    rows["Piano-Try.nora"]="song Piano-Try.nora";rows["Piano.nori"]="instrument Piano.nori"
    content="project 2 PortablePiano 1.0.0 Piano-Try.nora\n"+"\n".join(rows[x] for x in sorted(rows,key=str.lower))+"\n"
    (assets/"Prepare.txt").write_text(content)
    rpc(assets,out,"library",dict(action="archive_create",name="PortablePiano.norie",manifest="Prepare.txt"))
    (outside/"PortablePiano.norie").write_bytes((assets/"PortablePiano.norie").read_bytes())
    cold,_=rpc(outside,out,"library",dict(action="archive_import",name="PortablePiano.norie"))
    imported=outside/cold["directory"]
    assert (imported/"Piano.nori").read_text()==full
    re,_=rpc(imported,out,"eval",dict(recipe=recipe,output="After.wav",channels=1))
    assert sha(out/re["artifact"])==sha(out/e["artifact"])
    # The same large map and its four unique dependencies route through
    # selected archive install without loading its full body as JSON/text.
    plan,_=rpc(outside,out,"library",dict(action="archive_inspect",name="PortablePiano.norie",members=["Piano.nori"]))
    assert plan["count"]==5 and plan["roots"]==["Piano.nori"]
    copy,_=rpc(outside,out,"library",dict(action="archive_import",name="PortablePiano.norie",members=["Piano.nori"],revision=plan["revision"]))
    assert copy["copied"]==5 and copy["rights_preserved"]
    assert (outside/"Piano.nori").read_text()==full
    selected,_=rpc(outside,out,"eval",dict(recipe=recipe,output="After-Partial.wav",channels=1))
    assert sha(out/selected["artifact"])==sha(out/e["artifact"])

print("PASS: 17/18 instrument lanes, 257 zones, 1408 takes, bounded paged inspection, overlap rejection and byte-exact cold pack render")
