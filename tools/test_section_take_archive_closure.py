#!/usr/bin/env python3
"""Selected/inactive note dependencies and an explicit native portable master."""
import hashlib,json,os,struct,subprocess,tempfile,wave
from pathlib import Path
EX=Path(os.environ["NORA"]).resolve()
def sha(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for bit in iter(lambda:f.read(128*1024),b""):h.update(bit)
    return h.hexdigest()
def rpc(assets,out,tool,args,expect=None):
    init=dict(id=1,jsonrpc="2.0",method="initialize",params={"protocolVersion":"2025-11-25"})
    req=dict(id=2,jsonrpc="2.0",method="tools/call",params={"name":"nora_"+tool,"arguments":args})
    raw=subprocess.run([EX,"mcp","--assets",assets,"--outputs",out,"--writable-assets"],
        input=json.dumps(init,separators=(",",":"))+"\n"+json.dumps(req,separators=(",",":"))+"\n",
        capture_output=True,text=True,check=True,timeout=20)
    x=json.loads(raw.stdout.splitlines()[-1]);assert x["id"]==2
    r=x["result"]
    if expect:
        assert r["isError"] and expect in r["content"][0]["text"],(tool,args,r)
        return None
    assert not r["isError"],(tool,args,r)
    return r["structuredContent"]
with tempfile.TemporaryDirectory(prefix="nora-section-archive-") as d:
    base=Path(d); assets=base/"assets"; out=base/"out"; hold=base/"held"
    for folder in (assets,out,hold):folder.mkdir()
    def lib(root,action,name,expect=None,**args):
        return rpc(root,out,"library",dict(action=action,name=name,**args),expect)
    def render(root,recipe="Session.nora",alias="Demo.wav"):
        return rpc(root,out,"eval",dict(recipe_file=recipe,format="pcm24",channels=1,output=alias))
    def wav(name,amp,period):
        with wave.open(str(assets/name),"wb") as w:
            w.setparams((1,2,48000,0,"NONE","uncompressed"))
            w.writeframes(struct.pack("<4000h",*[(amp if i%period<period//2 else -amp) for i in range(4000)]))
    wav("Active.wav",410,100);wav("Inactive.wav",730,90)
    (assets/"Lead.nori").write_text("instrument 1\nzone 60 60 60 1 127 Active.wav\nzone 61 61 61 1 127 Inactive.wav\n")
    (assets/"Straight.norn").write_text("pattern 1 480\nnote 0 60 90 240\n")
    fender=assets/"Fender.norn"; fender.write_text("pattern 1 240\nnote 0 61 90 120\n")
    score=("mix 48000 24000\ninstrument Lead Lead.nori\nsection Reply ppq=480 tick=0 end_tick=480\n"
           "take Reply Plain Straight.norn\ntake Reply Fender Fender.norn\nselect Reply Plain\n"
           "pattern Lead take=Reply 0 120\n")
    # Normal audition checks only the selected active note plan; authoring
    # will not certify a declarative alternative with mismatched metadata.
    assert rpc(assets,out,"preflight",dict(recipe=score))["ok"]
    lib(assets,"create","Session.nora","section ppq",text=score)
    assert not (assets/"Session.nora").exists()
    fender.write_text("pattern 1 480\nnote 350 61 90 160\n")
    lib(assets,"create","Session.nora","section bounds",text=score)
    (assets/"Boundary.nora").write_text(score)
    rows={"Active.wav":"sample Active.wav CC0-1.0 generated first tone | creator=Nora generated fixture",
          "Inactive.wav":"sample Inactive.wav CC0-1.0 generated alternate tone | creator=Nora generated fixture",
          "Lead.nori":"instrument Lead.nori","Fender.norn":"pattern Fender.norn","Straight.norn":"pattern Straight.norn"}
    ledger=lambda r:"\n".join(r[n] for n in sorted(r,key=str.lower))+"\n"
    bad=dict(rows,**{"Boundary.nora":"song Boundary.nora"})
    lib(assets,"archive_create","Boundary.norie","section bounds",text="project 2 Boundary 1.0.0 Boundary.nora\n"+ledger(bad))
    assert not (assets/"Session.nora").exists() and not (assets/"Boundary.norie").exists()
    fender.write_text("pattern 1 480\nnote 0 61 90 240\n")
    lib(assets,"create","Session.nora",text=score)
    info=lib(assets,"inspect","Session.nora")
    assert info["references"]==["Fender.norn","Lead.nori","Straight.norn"],info
    held_pattern=lib(assets,"inspect","Fender.norn")["revision"]
    lib(assets,"delete","Fender.norn","another resource uses this file",revision=held_pattern)
    assert (assets/"Fender.norn").is_file()
    # A deliberately supplied master is an ordinary named member. Here
    # explicitly bind the actual native output produced from the selection.
    plain=render(assets,alias="Print-Plain.wav")
    lib(assets,"create","Master.wav",artifact=plain["handle"])
    master_a=sha(assets/"Master.wav")
    assert master_a==sha(out/plain["artifact"])
    rows.update({"Session.nora":"song Session.nora","Master.wav":"master Master.wav CC0-1.0 native first selected tone"})
    header="project 2 Frozen 1.0.0 Session.nora master=Master.wav\n"
    omissions={n:r for n,r in rows.items() if n!="Fender.norn"}
    lib(assets,"archive_create","Frozen.norie","missing archive member",text=header+ledger(omissions))
    assert not (assets/"Frozen.norie").exists()
    lib(assets,"archive_create","Frozen.norie",text=header+ledger(rows))
    original_sha=sha(assets/"Frozen.norie")
    archived=lib(assets,"archive_members","Frozen.norie",limit=16)
    declared={item["name"]:item for item in archived["items"]}
    assert set(declared)==set(rows),declared
    for name in ("Active.wav","Inactive.wav"):
        rights=declared[name]["rights"]
        assert rights["license"]=="CC0-1.0" and rights["creator"]=="Nora generated fixture"
    old=assets/lib(assets,"archive_import","Frozen.norie")["directory"]
    body=lib(old,"get","Session.nora")
    assert body["text"]==score
    assert sha(old/"Master.wav")==master_a==sha(out/render(old,alias="Cold-Plain.wav")["artifact"])
    switch=score.replace("select Reply Plain","select Reply Fender",1)
    lib(old,"replace","Session.nora",revision=body["revision"],text=switch)
    f=render(old,alias="Print-Fender.wav")
    native_master=lib(old,"inspect","Master.wav")["revision"]
    lib(old,"replace","Master.wav",artifact=f["handle"],revision=native_master)
    master_b=sha(old/"Master.wav")
    assert master_b==sha(out/f["artifact"]) and master_b!=master_a
    manifest_before=(old/"MANIFEST.txt").read_bytes()
    edition="Frozen-1.0.1.norie"
    lib(old,"archive_create",edition,manifest="MANIFEST.txt",version="1.0.1")
    later=old/lib(old,"archive_import",edition)["directory"]
    assert (old/"MANIFEST.txt").read_bytes()==manifest_before and sha(assets/"Frozen.norie")==original_sha
    assert (later/"Session.nora").read_text()==switch and sha(later/"Master.wav")==master_b
    assert sha(out/render(later,alias="Cold-Fender.wav")["artifact"])==master_b
    for n in ("Active.wav","Inactive.wav","Lead.nori","Straight.norn","Fender.norn"):
        assert sha(later/n)==sha(assets/n)
    # This is strictly a playback admission check, not an archived import:
    # briefly hide the other take and its sample from this disposable root.
    # Its exact body was transported and validated above; evaluation must
    # run the selected Fender without opening either inactive dependency.
    for n in ("Straight.norn","Active.wav"):(later/n).rename(hold/n)
    assert sha(out/render(later,alias="Only-Fender.wav")["artifact"])==master_b
    for n in ("Straight.norn","Active.wav"):(hold/n).rename(later/n)
    # Retain the existing archival stream rule for source larger than
    # runtime admission: ordinary comments are not collected by TakeMetadata.
    large=score+("#"+("a"*1000)+"\n")*72
    (assets/"Large.nora").write_text(large)
    assert len(large.encode())>65536
    longrows={n:v for n,v in rows.items() if n not in ("Session.nora","Master.wav")}
    longrows["Large.nora"]="song Large.nora"
    lib(assets,"archive_create","Large.norie",text="project 2 Large 1.0.0 Large.nora\n"+ledger(longrows))
    cold_large=assets/lib(assets,"archive_import","Large.norie")["directory"]
    assert (cold_large/"Large.nora").read_text()==large
print("PASS: active/inactive scoped reference closure, invalid inactive metadata refused only when authoring/archiving, exact native-master cold take editions, renderer does not need inactive audio, large recipe stream retained")
