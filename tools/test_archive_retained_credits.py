#!/usr/bin/env python3
"""Check explicit post-attachment rights reuse without the source pack."""
import concurrent.futures,hashlib,json,os
from pathlib import Path
import struct,subprocess,tempfile,wave
native=Path(os.environ["NORA"]).resolve()
def sha(path):
    digest=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(128*1024),b""):
            digest.update(block)
    return digest.hexdigest()
def wav(path,peak):
    with wave.open(str(path),"wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes(struct.pack("<hh",peak,-peak)*100)
def rpc(assets,output,action,name,expect=None,**kwargs):
    data=[
        dict(id=1,method="initialize",params=dict(protocolVersion="2025-11-25")),
        dict(id=2,method="tools/call",params=dict(name="nora_library",arguments=dict(action=action,name=name,**kwargs))),
    ]
    transport="".join(json.dumps(dict(jsonrpc="2.0",**m))+"\n" for m in data)
    proc=subprocess.run([native,"mcp","--assets",assets,"--outputs",output,"--writable-assets"],input=transport,
        text=True,capture_output=True,check=True,timeout=20)
    r=json.loads(proc.stdout.splitlines()[-1])["result"]
    if expect is not None:
        assert r["isError"] and expect in r["content"][0]["text"],r
        return
    assert not r["isError"],r
    return r["structuredContent"]
with tempfile.TemporaryDirectory(prefix="retained-nora-credits-") as raw:
    base=Path(raw)
    a,w,o,cold=[base/x for x in ["original","working","output","cold"]]
    for d in (a,w,o,cold):d.mkdir()
    raw_rows=[
        "sample Brush.wav CC0-1.0 Original generated brush hit | creator=Fixture Artist",
        "sample Second.wav CC0-1.0 /Users/example/private/record.wav | creator=Example",
    ]
    for name,peak in [("Brush.wav",300),("Second.wav",653)]:wav(a/name,peak)
    base_manifest="pack 2 OriginalCredits 1.0.0\n"+"\n".join(raw_rows)+"\n"
    rpc(a,o,"archive_create","OriginalCredits.norp",text=base_manifest)
    (w/"OriginalCredits.norp").write_bytes((a/"OriginalCredits.norp").read_bytes())
    wanted=["Brush.wav","Second.wav"]
    prior=rpc(w,o,"archive_inspect","OriginalCredits.norp",members=wanted)
    got=rpc(w,o,"archive_import","OriginalCredits.norp",members=wanted,revision=prior["revision"])
    assert got["copied"]==2 and got["rights_preserved"]
    (w/"OriginalCredits.norp").rename(base/"withdrawn.norp")
    claims=rpc(w,o,"inspect","Brush.wav")["attached_rights"]
    assert claims=={"state":"current","role":"sample","rights":{"license":"CC0-1.0","origin":"Original generated brush hit","creator":"Fixture Artist"}}
    assert rpc(w,o,"inspect","Second.wav")["attached_rights"]=={"state":"current","role":"sample","rights":{"license":"CC0-1.0","redacted":True}}
    lines="sample Brush.wav attached-rights\nsample Second.wav attached-rights\n"
    version="pack 2 Repack 1.0.0\n"
    rpc(w,o,"archive_create","Repack.norp",text=version+lines.replace("sample Brush","loop Brush"),expect="declared member role")
    assert not (w/"Repack.norp").exists()
    rpc(w,o,"archive_create","Repack.norp",text=version+lines)
    assert not (w/"MANIFEST.txt").exists()
    (cold/"Repack.norp").write_bytes((w/"Repack.norp").read_bytes())
    reread=rpc(cold,o,"archive_import","Repack.norp")
    place=cold/reread["directory"]
    assert (place/"MANIFEST.txt").read_text().splitlines()[1:]==raw_rows
    assert all(sha(place/x)==sha(a/x) for x in wanted)
    assert rpc(cold,o,"archive_inspect","Repack.norp",member="Second.wav")["member"]["rights"]["redacted"]
    wav(w/"Brush.wav",320)
    assert rpc(w,o,"inspect","Brush.wav")["attached_rights"]=={"state":"stale"}
    rpc(w,o,"archive_create","Repack2.norp",text=version.replace("Repack","Repack2")+lines,expect="stale")
    assert not (w/"Repack2.norp").exists()
    rpc(a,o,"archive_create","Repack.norp",text=version+lines,expect="no retained rights")
    assert not (a/"Repack.norp").exists()
    source_other=base/"second-source"; working_other=base/"second-working"; other_out=base/"second-output"
    for d in (source_other,working_other,other_out):d.mkdir()
    (source_other/"Brush.wav").write_bytes((a/"Brush.wav").read_bytes())
    other_row="sample Brush.wav CC0-1.0 Other recorded context | creator=Fixture Contributor"
    text_other="pack 2 SecondScope 1.0.0\n"+other_row+"\n"
    rpc(source_other,other_out,"archive_create","SecondScope.norp",text=text_other)
    (working_other/"SecondScope.norp").write_bytes((source_other/"SecondScope.norp").read_bytes())
    rev2=rpc(working_other,other_out,"archive_inspect","SecondScope.norp",members=["Brush.wav"])["revision"]
    rpc(working_other,other_out,"archive_import","SecondScope.norp",members=["Brush.wav"],revision=rev2)
    (working_other/"SecondScope.norp").rename(base/"withdrawn2.norp")
    # Restore the same original bytes under the first independently owned
    # claim, then repack/inspect both roots concurrently, with identical
    # current file names and bytes but distinct allowed author declarations.
    (w/"Brush.wav").write_bytes((a/"Brush.wav").read_bytes())
    assert sha(w/"Brush.wav")==sha(working_other/"Brush.wav")
    def authored(case):
        work,out,person,truth=case
        p=rpc(work,out,"inspect","Brush.wav")["attached_rights"]
        assert p["rights"]["creator"]==person and p["state"]=="current"
        body="pack 2 EachScope 1.1.0\nsample Brush.wav attached-rights\n"
        rpc(work,out,"archive_create","EachScope.norp",text=body)
        fresh=work/rpc(work,out,"archive_import","EachScope.norp")["directory"]
        assert (fresh/"MANIFEST.txt").read_text().splitlines()[1]==truth
        return sha(work/"EachScope.norp")
    cases=[(w,o,"Fixture Artist",raw_rows[0]),(working_other,other_out,"Fixture Contributor",other_row)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first,second=pool.map(authored,cases)
    assert first!=second
print("PASS: scoped exact claims, private display redaction, no input pack, native cold archive, wrong-role/stale/absent refusal")
