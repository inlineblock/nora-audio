#!/usr/bin/env python3
"""Codec-sized loose recordings, compatible revisions, atomic writes and cancellation."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import struct
import subprocess
import tempfile
import time
from threading import Barrier
from test_flac import h, native_header, varframe

NORA=Path(os.environ["NORA"]).resolve()
MAX_OLD=16*1024*1024

def sha(p):
    digest = hashlib.sha256()
    with p.open("rb") as source:
        for block in iter(lambda: source.read(64 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def make_wave(p,frames,wide=True,signal=0.0625):
    # Public-safe original signal. Odd JUNK forces alignment to be selected
    # from the real WAV data offset, not file block boundaries.
    words=(3,2,48000,384000,8,32) if wide else (1,2,48000,192000,4,16)
    width=words[4]
    chunk=b"WAVEfmt "+struct.pack("<IHHIIHH",16,*words)+b"JUNK"+struct.pack("<I",1)+b"a\0"
    rest=chunk+b"data"+struct.pack("<I",frames*width)
    with p.open("wb") as f:
        f.write(b"RIFF"+struct.pack("<I",len(rest)+frames*width)+rest)
        if not signal:
            f.truncate(f.tell()+frames*width)
            return
        pulse=(struct.pack("<ffff",signal,-signal,0.,signal*2) if wide else struct.pack("<hhhh",126,-126,0,252))
        block=pulse*(8192//len(pulse))
        remaining=frames*width
        while remaining:
            n=min(remaining,len(block))
            f.write(block[:n]);remaining-=n

def cmd(root,out,action,name=None,write=True,**args):
    argv=[NORA,"library","--assets",root,"--outputs",out]
    if write:argv+=["--writable-assets"]
    req=dict(action=action,**args)
    if name is not None:req["name"]=name
    return [*argv,json.dumps(req)]

def lib(root,out,action,name=None,write=True,expected=None,**args):
    tool=subprocess.run(cmd(root,out,action,name,write,**args),capture_output=True,text=True,timeout=25)
    if expected is not None:
        assert tool.returncode!=0 and expected in tool.stderr,(action,name,tool.stderr,tool.stdout)
        return tool.stderr
    assert tool.returncode==0,(action,name,tool.stderr)
    return json.loads(tool.stdout)

def tool(id,**args):
    return dict(id=id,method="tools/call",params=dict(name="nora_library",arguments=args))

def encoded(*messages):
    return "".join(json.dumps(dict(jsonrpc="2.0",**m),separators=(",",":"))+"\n" for m in messages).encode()

def cancel(id):
    return dict(method="notifications/cancelled",params=dict(requestId=id))

def stage_partial(folder,match,size,other=None):
    end=time.monotonic()+12
    while time.monotonic()<end:
        for path in folder.glob(match):
            try:
                if 0<path.stat().st_size<size:return path
            except FileNotFoundError:
                pass
        if other is not None and other.poll() is not None:break
        time.sleep(.0005)
    raise AssertionError("did not witness private staged copy in progress")

def start_mcp(assets,out):
    return subprocess.Popen([NORA,"mcp","--assets",assets,"--outputs",out,"--writable-assets"],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)

def init_mcp(p):
    p.stdin.write(encoded(dict(id=1,method="initialize",params=dict(protocolVersion="2025-11-25"))))
    with selectors.DefaultSelector() as sel:
        sel.register(p.stdout,selectors.EVENT_READ)
        assert sel.select(8)
        assert json.loads(p.stdout.readline())["id"]==1

def result_rows(p,data):
    out,err=p.communicate(data,timeout=30)
    assert not p.returncode,err
    return {x["id"]:x["result"] for x in map(json.loads,out.splitlines())}

with tempfile.TemporaryDirectory(prefix="nora-loose-audio-") as raw:
    root=Path(raw)
    bank,out,receivers=root/"bank",root/"outputs",root/"fresh"
    for p in [bank,out,receivers]:p.mkdir()
    frames=2_738_822
    large="Generated.wav";alternate="Other.wav";live="Live.wav"
    make_wave(bank/large,frames);make_wave(bank/alternate,frames,signal=0.125)
    assert (bank/large).stat().st_size>MAX_OLD
    good_sha=sha(bank/large);alt_sha=sha(bank/alternate)
    assert alt_sha!=good_sha
    portable=lib(bank,out,"inspect",large,write=False)
    assert portable==lib(bank,out,"get",large,write=False)
    assert portable["bytes"]==(bank/large).stat().st_size and len(portable["revision"])==16
    page=lib(bank,out,"list",kind="audio",limit=1,write=False)
    assert page==dict(items=[large],next_after=large)
    assert lib(bank,out,"list",kind="audio",after=page["next_after"],write=False)["items"]==[alternate]
    lib(bank,out,"create",live,write=False,expected="read-only",**{"from":large})
    staged=lib(bank,out,"create",live,**{"from":large})
    assert staged["revision"]==portable["revision"] and sha(bank/live)==good_sha
    lib(bank,out,"create",live,expected="resource must not exist",**{"from":alternate})
    lib(bank,out,"replace",live,revision="0"*16,expected="stale revision",**{"from":alternate})
    assert sha(bank/live)==good_sha
    old_overwrite=lib(bank,out,"replace",live,revision=staged["revision"],**{"from":alternate})
    assert sha(bank/live)==alt_sha and old_overwrite["revision"]!=staged["revision"]
    # Two separate writers cannot update one recording from one old revision.
    barrier=Barrier(2)
    def compete(_):
        barrier.wait(10)
        return subprocess.run(cmd(bank,out,"replace",live,revision=old_overwrite["revision"],**{"from":large}),
            capture_output=True,timeout=20).returncode
    with concurrent.futures.ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(compete,range(2)))==[0,1]
    assert sha(bank/live)==good_sha
    lib(bank,out,"export",live)
    lib(bank,out,"export",live,expected="output must not exist")
    assert sha(out/live)==good_sha and (out/live).stat().st_nlink==1
    assert sorted(p.name for p in out.iterdir())==[live]
    with (out/live).open("rb") as f:
        assert f.read(12)[:4]==b"RIFF"
        assert f.read(24)[8:]==struct.pack("<HHIIHH",3,2,48000,384000,8,32)

    # Actual MCP render with a public-safe generated input, then materialize
    # the opaque handle into a separate working directory, without host copy.
    # The alias and canonical output share the old inode; assets never do.
    req=dict(id=2,method="tools/call",params=dict(name="nora_eval",arguments=dict(
        recipe=f"mix 48000 2000\nlayer {large} 0 1000 0 0 in=2000 out=4000\n",
        output="Listen.wav",format="pcm24")))
    with start_mcp(bank,out) as p:
        init_mcp(p)
        first=result_rows(p,encoded(req))
    assert not first[2]["isError"],first
    render=first[2]["structuredContent"]
    handle=render["handle"]
    assert render["artifact"]=="Listen.wav" and handle.startswith("nora-output:")
    canonical=out/f"nora-render-{handle.split(':')[1]}.wav"; named=out/"Listen.wav"
    render_sha=sha(canonical); identity=canonical.stat()
    assert sha(named)==render_sha and named.stat().st_ino==identity.st_ino and identity.st_nlink==2
    pending="InProject.wav"
    lib(bank,out,"create",pending,write=False,expected="read-only",artifact=handle)
    lib(bank,out,"create",pending,expected="exactly one",artifact=handle,**{"from":large})
    lib(bank,out,"create",pending,expected="expected a Nora artifact handle",artifact="Listen.wav")
    lib(bank,out,"create",pending,expected="invalid Nora artifact handle",artifact="nora-output:../Listen")
    lib(bank,out,"create",pending,expected="missing library resource",artifact="nora-output:"+"0"*32)
    lib(bank,out,"create","InProject.flac",expected="requires a WAV",artifact=handle)
    lib(bank,out,"create","NoText.nora",expected="unexpected create option",artifact=handle)
    nil_handle="nora-output:"+"1"*32
    (out/("nora-render-"+"1"*32+".wav")).symlink_to(bank/large)
    lib(bank,out,"create",pending,expected="not a link",artifact=nil_handle)
    lib(bank,out,"create",pending,expected="missing library resource",**{"from":"Listen.wav"})
    assert not (bank/pending).exists()
    with start_mcp(bank,out) as p:
        init_mcp(p)
        materialized=result_rows(p,encoded(tool(2,action="create",name=pending,artifact=handle)))
    assert not materialized[2]["isError"],materialized
    receipt=materialized[2]["structuredContent"]
    assert sha(bank/pending)==render_sha and (bank/pending).stat().st_nlink==1
    assert (bank/pending).stat().st_ino!=identity.st_ino
    (out/"Third.wav").hardlink_to(canonical)
    lib(bank,out,"create","TryAlias.wav",expected="not a link",artifact=handle)
    (out/"Third.wav").unlink()
    lib(bank,out,"replace",live,expected="stale revision",revision="0"*16,artifact=handle)
    assert sha(bank/live)==good_sha
    lib(bank,out,"replace",pending,revision=receipt["revision"],**{"from":large})
    current=lib(bank,out,"get",pending)["revision"]
    take=lib(bank,out,"replace",pending,revision=current,artifact=handle)
    assert sha(bank/pending)==render_sha and take==receipt
    assert named.stat().st_ino==canonical.stat().st_ino==identity.st_ino
    assert sha(named)==sha(canonical)==render_sha and canonical.stat().st_nlink==2
    req["params"]["arguments"]={"recipe":f"mix 48000 2000\nlayer {pending} 0 1000 0 0 in=0 out=2000\n","format":"pcm24"}
    with start_mcp(bank,out) as p:
        init_mcp(p)
        rerendered=result_rows(p,encoded(req))
    assert not rerendered[2]["isError"],rerendered
    assert sha(out/rerendered[2]["structuredContent"]["artifact"])==render_sha
    lib(bank,out,"delete",pending,revision=receipt["revision"])

    # A small authored clip/recipe references the big recording. The actual
    # licensed-origin ledger remains in the snapshot, not in loose CRUD.
    recipe="mix 48000 2000\nlayer Live.wav 0 1000 0 0 in=2000 out=4000\n"
    lib(bank,out,"create","Use.nora",text=recipe)
    lib(bank,out,"delete",live,revision=portable["revision"],expected="another resource")
    (bank/"Manifest.txt").write_text("pack 2 LargeAudio 1.0.0\nsample Live.wav CC0-1.0 Generated from deterministic sample values\nsong Use.nora\n")
    lib(bank,out,"archive_create","LargeAudio.norp",manifest="Manifest.txt")
    lib(bank,out,"archive_export","LargeAudio.norp")
    shutil.copyfile(out/"LargeAudio.norp",receivers/"LargeAudio.norp")
    old=receivers/lib(receivers,out,"archive_import","LargeAudio.norp")["directory"]
    assert (old/"MANIFEST.txt").read_text()==(bank/"Manifest.txt").read_text()
    assert lib(old,out,"get",live)["revision"]==portable["revision"] and sha(old/live)==good_sha
    assert lib(old,out,"list",kind="audio")["items"]==[live]
    lib(bank,out,"delete",live,revision=portable["revision"],expected="another resource")
    lib(bank,out,"delete","Use.nora",revision=lib(bank,out,"get","Use.nora")["revision"])
    lib(bank,out,"delete",live,revision=portable["revision"])
    assert not (bank/live).exists() and sha(old/live)==good_sha

    # Both container integrity paths are exercised without an encoder,
    # remote input, system time assumptions, or codec-size changes.
    flac=native_header(48000,1,16,16)+varframe(0,16,16,["00000000"+h(231,16)],0)
    (bank/"A.flac").write_bytes(flac);(bank/"Bad.flac").write_bytes(flac[:-1]+bytes([flac[-1]^1]))
    (bank/"Tail.flac").write_bytes(flac+b"\x00")
    with (bank/"BeyondCodec.flac").open("wb") as f:
        f.write(flac);f.truncate(MAX_OLD+1)
    lib(bank,out,"inspect","BeyondCodec.flac",expected="oversized")
    assert "BeyondCodec.flac" not in lib(bank,out,"list",kind="audio")["items"]
    f=lib(bank,out,"create","Copy.flac",**{"from":"A.flac"})
    legacy_hash=14695981039346656037
    for b in flac:legacy_hash=((legacy_hash^b)*1099511628211)&((1<<64)-1)
    assert f["revision"]==f"{legacy_hash:016x}"
    lib(bank,out,"export","Copy.flac")
    assert (out/"Copy.flac").read_bytes()==flac
    lib(bank,out,"replace","Copy.flac",revision=f["revision"],expected="frame data CRC",**{"from":"Bad.flac"})
    lib(bank,out,"create","Never.flac",expected="trailing bytes",**{"from":"Tail.flac"})
    lib(bank,out,"create","Wrong.wav",expected="same container",**{"from":"A.flac"})
    assert (bank/"Copy.flac").read_bytes()==flac and not (bank/"Never.flac").exists()
    shutil.copyfile(bank/large,bank/"NaN.wav")
    with (bank/"NaN.wav").open("r+b") as f:
        f.seek(-4,os.SEEK_END);f.write(b"\x00\x00\xc0\x7f")
    lib(bank,out,"create","Never.wav",expected="NaN or infinity",**{"from":"NaN.wav"})
    (bank/"Link.wav").symlink_to(bank/large)
    lib(bank,out,"create","Never.wav",expected="not a link",**{"from":"Link.wav"})
    assert not (bank/"Never.wav").exists()
    assert not (bank/".nora-library-lock").exists()
    (bank/"NaN.wav").unlink()

    # Deliberately larger but valid PCM ensures we observe the partial copy.
    # The fixture is sparse; only Nora's disposable stage can expand it.
    race=bank/"Race.wav"
    make_wave(race,16_000_000,signal=0)
    size=race.stat().st_size
    guarded=out/"Keep.txt";guarded.write_text("do not touch")
    with start_mcp(bank,out) as p:
        try:
            init_mcp(p)
            p.stdin.write(encoded(tool(2,action="create",name="Cancelled.wav",**{"from":race.name})))
            stage_partial(bank/".nora-library-lock","pending",size,p)
            # Request 3 is still queued behind the exclusive copy, before
            # it could create its own pending file. Request 2 is already staged.
            follow=result_rows(p,encoded(tool(3,action="create",name="BeforeFirstWrite.wav",**{"from":race.name}),
                cancel(3),cancel(2),tool(4,action="inspect",name=large)))
        except BaseException:
            p.kill();p.communicate();raise
    assert set(follow)=={4} and not follow[4]["isError"],follow
    assert follow[4]["structuredContent"]["revision"]==portable["revision"]
    assert not (bank/"Cancelled.wav").exists() and not (bank/"BeforeFirstWrite.wav").exists()
    assert not (bank/".nora-library-lock").exists() and guarded.read_text()=="do not touch"

    with start_mcp(bank,out) as p:
        try:
            init_mcp(p)
            p.stdin.write(encoded(tool(2,action="export",name=race.name)))
            stage_partial(out,".nora-*.part",size,p)
            # Real same-inode, same-size write. The old destination and all
            # unrelated files remain unchanged when the source stamp no longer matches.
            with race.open("r+b") as f:
                f.seek(-4,os.SEEK_END);f.write(struct.pack("<f",.25));f.flush()
            follow=result_rows(p,encoded(tool(4,action="inspect",name=large)))
        except BaseException:
            p.kill();p.communicate();raise
    assert follow[2]["isError"] and "changed during processing" in follow[2]["content"][0]["text"],follow
    assert not follow[4]["isError"] and guarded.read_text()=="do not touch"
    assert not (out/race.name).exists() and not list(out.glob(".nora-*.part"))
    assert not (bank/".nora-library-lock").exists()
print("PASS: 21.9 MB float32 loose CRUD, legacy revisions, FLAC CRC, output-handle materialization, cold archive import/dependencies, queued and in-flight cancellation, source mutation")
