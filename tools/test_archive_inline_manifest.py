#!/usr/bin/env python3
"""Both checked input forms build one identical indexed archive."""
import hashlib
import json
import os
import selectors
import struct
import time
from pathlib import Path
import subprocess
import tempfile

NORA = Path(os.environ["NORA"]).resolve()

def digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(64 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def call(assets, output, action, name=None, error=None, env=None, **fields):
    cmd = [NORA, "library", "--assets", assets, "--outputs", output, "--writable-assets"]
    args = dict(action=action, **fields)
    if name is not None:
        args["name"] = name
    p = subprocess.run([*cmd, json.dumps(args)], capture_output=True, text=True, timeout=15, env=env)
    if error is not None:
        assert p.returncode and error in p.stderr, (p.stdout, p.stderr)
        return
    assert not p.returncode, (p.stdout, p.stderr)
    return json.loads(p.stdout)

def mcp(assets, output, args):
    cmd = [NORA, "mcp", "--assets", assets, "--outputs", output, "--writable-assets"]
    init = {"method":"initialize", "params":{"protocolVersion":"2025-11-25"}}
    req = {"method":"tools/call", "params":{"name":"nora_library", "arguments":args}}
    body = "".join(json.dumps(dict(jsonrpc="2.0", id=i, **r))+"\n" for i,r in enumerate([init,req]))
    p = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=15)
    assert not p.returncode, (p.stdout, p.stderr)
    return json.loads(p.stdout.splitlines()[-1])["result"]

with tempfile.TemporaryDirectory(prefix="nora-inline-manifest-") as tmp:
    root=Path(tmp)
    a,b,o,f=[root/name for name in ("authored", "from-file", "output", "fresh")]
    for d in [a,b,o,f]:
        d.mkdir()
    session="mix 48000 24000\ninstrument T Tone.nori\nnote T 32 60 108 duration=15000\n"
    notes="# Night Shift\n\nMade with a portable voice instrument.\n"
    inst="instrument 1\nvoice pluck brightness=320 seed=3\n"
    for d in [a,b]:
        for name,text in [("Tone.nori",inst),("Night.nora",session),("Credits.md",notes)]:
            call(d,o,"create",name,text=text)
    manifest="project 2 Night 1.0.0 Night.nora notes=Credits.md\n# Original composition\nnotes Credits.md\nsong Night.nora\ninstrument Tone.nori\n"
    control="Night.norie"
    (b/"MANIFEST.txt").write_text(manifest)
    call(a,o,"archive_create",control,error="exactly one")
    call(a,o,"archive_create",control,error="exactly one",text=manifest,manifest="MANIFEST.txt")
    call(a,o,"archive_create",control,error="scoped .txt",manifest="../MANIFEST.txt")
    call(a,o,"archive_create",control,error="configured byte limit",text=manifest,env=dict(os.environ,NORA_ARCHIVE_MAX_MANIFEST="80"))
    call(a,o,"archive_create",control,error="line exceeds 4096",text=manifest+"#"+("a"*4100)+"\n")
    call(a,o,"archive_create",control,error="missing archive or member",text=manifest.replace("Tone.nori","ZMissing.nori"))
    assert not (a/control).exists() and not (a/"MANIFEST.txt").exists()
    r=mcp(a,o,dict(action="archive_create",name=control,text=manifest))
    assert not r["isError"],r
    call(b,o,"archive_create",control,manifest="MANIFEST.txt")
    same=digest(a/control)
    assert digest(b/control)==same
    assert not (a/"MANIFEST.txt").exists()
    assert call(a,o,"archive_get_notes",control)["text"]==notes
    guard=call(a,o,"archive_inspect",control)["revision"]
    newer=manifest.replace("1.0.0","1.0.1",1)
    call(a,o,"archive_replace",control,error="stale archive revision",revision="0"*16,text=newer)
    call(a,o,"archive_replace",control,error="must increase",revision=guard,text=manifest)
    call(a,o,"archive_replace",control,revision=guard,text=newer)
    fresh_version="Night-1.0.1.norie"
    assert (a/fresh_version).is_file() and digest(a/control)==same
    (f/fresh_version).write_bytes((a/fresh_version).read_bytes())
    installed=f/call(f,o,"archive_import",fresh_version)["directory"]
    assert (installed/"Night.nora").read_text()==session and (installed/"Credits.md").read_text()==notes
    assert "1.0.1" in (installed/"MANIFEST.txt").read_text().splitlines()[0]
    assert list(a.glob("*.txt"))==[] and not (a/".nora-library-lock").exists()

    # The existing barrier scheduler must cancel a queued inline write
    # before it is admitted. An independent bounded recording transfer
    # guarantees a real occupied worker. An oversized request must leave
    # no artifact and the following valid MCP frame must still work.
    frames=18_000_000
    wav_header=struct.pack("<4sI4s4sIHHIIHH4sI",b"RIFF",36+frames*4,b"WAVE",b"fmt ",16,1,2,48000,192000,4,16,b"data",frames*4)
    with (a/"Signal.wav").open("wb") as f:
        f.write(wav_header);f.truncate(len(wav_header)+frames*4)
    def wire(i,method,params):
        x=dict(jsonrpc="2.0",method=method,params=params)
        if i is not None:x["id"]=i
        return json.dumps(x,separators=(",",":")).encode()+b"\n"
    def tool(i,**args):
        return wire(i,"tools/call",dict(name="nora_library",arguments=args))
    proc=subprocess.Popen([NORA,"mcp","--assets",a,"--outputs",o,"--writable-assets"],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    try:
        proc.stdin.write(wire(1,"initialize",dict(protocolVersion="2025-11-25")))
        with selectors.DefaultSelector() as wait:
            wait.register(proc.stdout,selectors.EVENT_READ)
            assert wait.select(8)
            assert json.loads(proc.stdout.readline())["id"]==1
        proc.stdin.write(tool(2,action="create",name="Transfer.wav",**{"from":"Signal.wav"}))
        stage=a/".nora-library-lock"/"pending"
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            try:
                if 0<stage.stat().st_size<(a/"Signal.wav").stat().st_size:break
            except FileNotFoundError:
                pass
            time.sleep(.0005)
        else:raise AssertionError("did not observe active bounded transfer before queuing the archive")
        queued=tool(3,action="archive_create",name="Cancelled.norp",text="pack 2 Cancelled 1.0.0\ninstrument Tone.nori\n")
        cancel=wire(None,"notifications/cancelled",dict(requestId=3))
        bad=tool(5,action="archive_create",name="Oversized.norp",text="pack 2 Oversized 1.0.0\n#"+("x"*100000)+"\n")
        ping=tool(4,action="archive_inspect",name=control)
        out,err=proc.communicate(queued+cancel+bad+ping,timeout=25)
    except BaseException:
        proc.kill();proc.communicate();raise
    assert proc.returncode==0,err
    replies={x.get("id"):x for x in map(json.loads,out.splitlines())}
    assert set(replies)=={None,2,4},replies
    assert replies[None]["error"]==dict(code=-32700,message="Request exceeds framing limit"),replies
    assert all(not replies[i]["result"]["isError"] for i in [2,4]),replies
    assert not (a/"Cancelled.norp").exists() and not (a/"Oversized.norp").exists()
    assert not (a/".nora-library-lock").exists() and digest(a/control)==same

print("PASS: inline native MCP creation, same file-backed bytes, errors leave no files, revision-guarded new edition and cold install, queued cancel and request framing overflow")
