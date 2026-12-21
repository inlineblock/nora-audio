#!/usr/bin/env python3
"""A fresh scoped client can discover and safely restore retired archives."""
import hashlib,json,os,struct,subprocess,tempfile,wave
from pathlib import Path
EX=Path(os.environ["NORA"]).resolve()
def call(root,out,action,expect=None,**args):
    requests=(dict(id=1,jsonrpc="2.0",method="initialize",params={"protocolVersion":"2025-11-25"}),
        dict(id=2,jsonrpc="2.0",method="tools/call",params={"name":"nora_library","arguments":dict(action=action,**args)}))
    p=subprocess.run([EX,"mcp","--assets",root,"--outputs",out,"--writable-assets"],
        input="".join(json.dumps(r,separators=(",",":"))+"\n" for r in requests),
        capture_output=True,text=True,check=True,timeout=15)
    line=p.stdout.splitlines()[-1]
    assert str(root) not in line and ".nora-retired/" not in line
    x=json.loads(line)["result"]
    if expect:
        assert x["isError"] and expect in x["content"][0]["text"],x
        return None
    assert not x["isError"],x
    return x["structuredContent"]
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory(prefix="nora-retired-discovery-") as p:
    base=Path(p); assets=base/"assets";out=base/"out";outside=base/"outside"
    for r in (assets,out,outside):r.mkdir()
    def lib(action,expect=None,**args):return call(assets,out,action,expect,**args)
    assert lib("list",retired=True)=={"items":[],"next_after":None}
    lib("list","requires true or false",retired="true")
    lib("list","only for pack or project",retired=True,kind="notes")
    lib("list","cursor must be an archive",retired=True,after="Old.md")
    with wave.open(str(assets/"Tone.wav"),"wb") as w:
        w.setparams((1,2,48000,0,"NONE","uncompressed"))
        w.writeframes(struct.pack("<4000h",*([450,-450]*2000)))
    (assets/"Song.nora").write_text("mix 48000 4000\nlayer Tone.wav 0 4000 0 0\n")
    (assets/"Pad.norn").write_text("pattern 1 480\nnote 0 60 70 30\n")
    song="project 2 Alpha 1.0.0 Song.nora\nsong Song.nora\nsample Tone.wav CC0-1.0 Generated test recording\n"
    packs={"Alpha.norie":song,
           "Live.norp":"pack 2 Live 1.0.0\npattern Pad.norn\n",
           "Rose.norp":"pack 2 Rose 1.0.0\npattern Pad.norn\n",
           "Zoo.norp":"pack 2 Zoo 1.0.0\npattern Pad.norn\n"}
    for name,body in packs.items():lib("archive_create",name=name,text=body)
    hashes={n:sha(assets/n) for n in packs}
    for n in ("Alpha.norie","Rose.norp","Zoo.norp"):
        old=lib("archive_inspect",name=n)["revision"]
        lib("archive_retire",name=n,revision=old)
        assert not (assets/n).exists()
    root=assets/".nora-retired"
    (root/"Ignore.md").write_text("not an archive and must not appear")
    # The retired namespace has no unrelated arbitrary scan count. Non-
    # archive files are omitted rather than charged against a list cap.
    for i in range(16385):
        (root/f"foreign-{i:05d}.cache").touch()
    first=lib("list",retired=True,limit=1)
    assert first=={"items":["Alpha.norie"],"next_after":"Alpha.norie"}
    second=lib("list",retired=True,after=first["next_after"],limit=1)
    assert second=={"items":["Rose.norp"],"next_after":"Rose.norp"}
    assert lib("list",retired=True,after=second["next_after"],limit=1)=={"items":["Zoo.norp"],"next_after":None}
    assert lib("list",retired=True,kind="project")["items"]==["Alpha.norie"]
    assert lib("list",retired=True,kind="pack")["items"]==["Rose.norp","Zoo.norp"]
    assert lib("list",retired=True,q="rOs")["items"]==["Rose.norp"]
    assert lib("list",retired=False,kind="pack")["items"]==["Live.norp"]
    fresh=lib("archive_inspect",name=first["items"][0],retired=True)
    lib("archive_restore","stale",name=first["items"][0],revision="0000000000000000")
    lib("archive_restore",name=first["items"][0],revision=fresh["revision"])
    assert sha(assets/"Alpha.norie")==hashes["Alpha.norie"] and sha(root/"Rose.norp")==hashes["Rose.norp"]
    assert lib("list",retired=True,kind="project")["items"]==[]
    assert lib("list",kind="project")["items"]==["Alpha.norie"]
    root.chmod(0o755)
    lib("list","private real directory",retired=True)
    root.chmod(0o700)
    moved=assets/"old-test-metadata";root.rename(moved)
    (outside/"External.norp").write_text("these external names must never be listed")
    root.symlink_to(outside,target_is_directory=True)
    lib("list","private real directory",retired=True)
    assert lib("list",kind="pack")["items"]==["Live.norp"]
    assert root.is_symlink() and (outside/"External.norp").is_file() and not any(out.iterdir())
print("PASS: cold retired pack/project discovery, bounded cursor and stale restore, exact bytes, private-path checks")
