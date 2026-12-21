#!/usr/bin/env python3
"""Native shared pack/project indexed archive acceptance (large fixture opt-in)."""
import hashlib,json,os,struct,subprocess,tempfile
from pathlib import Path

NORA=str(Path(os.environ["NORA"]).resolve())
LARGE=os.environ.get("NORA_TEST_ARCHIVE_LARGE")=="1"
INIT={"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"archive-check","version":"1"}}}

def request(i,**args):
    return {"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":"nora_library","arguments":args}}

def call(root,out,expected=True,writable=True,env=None,**args):
    command=[NORA,"mcp","--assets",str(root),"--outputs",str(out)]
    if writable:command.append("--writable-assets")
    result=subprocess.run(command,input="".join(json.dumps(x)+"\n" for x in (INIT,request(1,**args))),
                          text=True,capture_output=True,timeout=90,check=True,env=env)
    val=json.loads(result.stdout.splitlines()[1])["result"]
    assert (not val["isError"])==expected,val
    return val["structuredContent"] if expected else val["content"][0]["text"]

def build(root,out,manifest,name,expected=True,env=None):
    return call(root,out,action="archive_create",name=name,manifest=manifest,expected=expected,env=env)

def wav(path,sample_bytes):
    assert 0<sample_bytes<=0xffffffff-36
    with path.open("wb") as f:
        f.write(struct.pack("<4sI8sIHHIIHH4sI",b"RIFF",sample_bytes+36,b"WAVEfmt ",16,1,1,48000,96000,2,16,b"data",sample_bytes))
        f.truncate(sample_bytes+44)

def filehash(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()

def footer(path):
    with path.open("rb") as f:
        assert f.read(8)==b"NORAIDX2"
        f.seek(-48,2)
        return struct.unpack("<8s5Q",f.read(48))

def change_byte(path,offset):
    with path.open("r+b") as f:
        f.seek(offset);previous=f.read(1);assert previous
        f.seek(offset);f.write(bytes([previous[0]^1]))

with tempfile.TemporaryDirectory(prefix="nora-indexed-") as path:
    r,o=Path(path)/"assets",Path(path)/"out"
    r.mkdir();o.mkdir()
    wav(r/"kick.wav",22*1024**2 if LARGE else 4096)
    wav(r/"master.wav",28*1024**2 if LARGE else 8192)
    project = "mix 48000 48000\ninstrument Kit Kit.nori\npattern Kit Beat.norn 0 125\neffect master preset Shape.nore\n"
    if LARGE: project += ("# Archive edit history and annotations remain preserved.\n"*4000)
    (r/"Project.nora").write_text(project)
    (r/"Kit.nori").write_text("instrument 1\nzone 36 36 36 1 127 kick.wav\n")
    (r/"Beat.norn").write_text("pattern 1 120\nnote 0 36 120 32\n")
    (r/"Shape.nore").write_text("effect 1\neq 2000 1 .5\n")
    rows={"Project.nora":"song Project.nora CC-BY-SA-4.0 Archive test score",
          "Kit.nori":"instrument Kit.nori", "Beat.norn":"pattern Beat.norn", "Shape.nore":"effect Shape.nore",
          "kick.wav":"sample kick.wav CC0-1.0 Generated test recording", "master.wav":"master master.wav CC0-1.0 Generated playback"}
    for i in range(130 if LARGE else 2):
        name=f"K{i:03}.norn";(r/name).write_text("pattern 1 120\nnote 0 36 100 20\n");rows[name]="pattern "+name
    manifest="project 2 Project 1.2.3 Project.nora master=master.wav\n"+"\n".join(rows[x] for x in sorted(rows,key=str.lower))+"\n"
    (r/"Session.txt").write_text(manifest)
    a=build(r,o,"Session.txt","Project.norie")
    assert a["entry"]=="Project.nora" and a["master"]=="master.wav" and a["members"]==len(rows)
    arc=r/"Project.norie"
    if LARGE: assert arc.stat().st_size>48*1024**2 and a["members"]>128
    magic,idx,count,off,length,start=footer(arc)
    assert (magic,count,idx-off)==(b"NORAEND2",len(rows),length)
    assert idx+count*128+48==arc.stat().st_size
    with arc.open("rb") as f:f.seek(off);assert f.read(length)==manifest.encode()
    initial=filehash(arc)
    assert "not exist" in build(r,o,"Session.txt","Project.norie",False)
    assert initial==filehash(arc)
    meta=call(r,o,action="archive_inspect",name=arc.name,writable=False)
    assert meta["entry"]=="Project.nora" and meta["master"]=="master.wav"
    page=call(r,o,action="archive_members",name=arc.name,limit=3,writable=False)
    page2=call(r,o,action="archive_members",name=arc.name,limit=3,offset=page["next_offset"],writable=False)
    assert [e["name"] for e in page["items"]+page2["items"]]==sorted(rows,key=str.lower)[:6]
    item=call(r,o,action="archive_extract",name=arc.name,member="Kit.nori")
    assert item["name"]=="Kit.nori" and filehash(o/"Kit.nori")==filehash(r/"Kit.nori")
    assert "file must not exist" in call(r,o,action="archive_extract",name=arc.name,member="Kit.nori",expected=False)
    assert call(r,o,action="archive_extract",name=arc.name,member="../Kit.nori",expected=False)
    assert call(r,o,action="archive_extract",name=arc.name,member="Kit.nori",writable=False,expected=False)
    # Actual selected >16 MiB member. No decode or giant JSON response.
    kick=call(r,o,action="archive_extract",name=arc.name,member="kick.wav")
    assert kick["bytes"]==(r/"kick.wav").stat().st_size and filehash(o/"kick.wav")==filehash(r/"kick.wav")
    (o/"kick.wav").unlink()
    import_root=call(r,o,action="archive_import",name=arc.name)
    installed=r/import_root["directory"]
    assert filehash(installed/"kick.wav")==filehash(r/"kick.wav")
    assert (installed/"Project.nora").read_text()==project
    assert (installed/"MANIFEST.txt").read_text()==manifest
    assert "already exists" in call(r,o,action="archive_import",name=arc.name,expected=False)
    if not LARGE:
        call(r,o,action="archive_export",name=arc.name)
        assert initial==filehash(o/arc.name)
        # Bit flip in audio leaves cheap metadata readable; selected write
        # validates content and never publishes the incomplete copy.
        kick_index=sorted(rows,key=str.lower).index("kick.wav")
        with arc.open("rb") as f:
            f.seek(idx+128*kick_index+96);kick_offset=struct.unpack("<Q",f.read(8))[0]
        change_byte(arc,kick_offset+44)
        assert call(r,o,action="archive_inspect",name=arc.name)["members"]==len(rows)
        assert "checksum" in call(r,o,action="archive_extract",name=arc.name,member="kick.wav",expected=False)
        assert not (o/"kick.wav").exists()
        change_byte(arc,kick_offset+44)
        assert initial==filehash(arc)
        (r/"Pack.txt").write_text("pack 2 Reuse 1.0.0\npattern Beat.norn\nsample kick.wav CC0-1.0 Generated\ninstrument Kit.nori\n")
        assert build(r,o,"Pack.txt","Reuse.norp")["entry"] is None
        assert footer(r/"Reuse.norp")[-1]==2**64-1
        # Use an unreserved name so this isolates host byte admission
        # from the earlier explicit refusal to overwrite an existing edition.
        env={**os.environ,"NORA_ARCHIVE_MAX_BYTES":"1024"}
        existing_pack=filehash(r/"Reuse.norp")
        (r/"Limited.txt").write_text((r/"Pack.txt").read_text().replace("pack 2 Reuse ", "pack 2 Limited ",1))
        assert "exceeds" in build(r,o,"Limited.txt","Limited.norp",False,env)
        assert not (r/"Limited.norp").exists() and filehash(r/"Reuse.norp")==existing_pack
        (r/"Bad.txt").write_text("project 2 Bad 1.0.0 Project.nora\nsong Project.nora\n")
        assert "missing archive member" in build(r,o,"Bad.txt","Bad.norie",False)
        (r/"Bad.txt").write_text("pack 2 Bad 1.0.0\npattern ../Beat.norn\n")
        assert build(r,o,"Bad.txt","Bad.norp",False)
        (r/"Bad.txt").write_text("pack 2 Bad 1.0.0\nsample link.wav CC0-1.0 Generated\n")
        (r/"link.wav").symlink_to(r/"kick.wav")
        assert "private regular" in build(r,o,"Bad.txt","Bad.norp",False)
    assert not any(p.name.startswith(".nora") for p in r.iterdir())
    assert not any(p.name.startswith(".nora") for p in o.iterdir())
print("PASS native indexed Norie/Norp create/page/metadata/selected checksum/pack transaction")
