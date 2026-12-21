#!/usr/bin/env python3
"""Black-box Nora packs/patterns, no network. NORA=/absolute/nora python3 tools/test_library.py"""
import concurrent.futures, json, os, shutil, struct, subprocess, tempfile, wave
from pathlib import Path

BIN = str(Path(os.environ["NORA"]).resolve())

def call(args, fail=False, cli=False, root=None, edit=True):
    root = root or assets
    cmd = [BIN, "library" if cli else "mcp", "--assets", str(root), "--outputs", str(out)]
    if edit: cmd.append("--writable-assets")
    if cli:
        cmd.append(json.dumps(args))
        data = ""
    else:
        data = "".join(json.dumps({"jsonrpc":"2.0","id":i,"method":method,"params":params})+"\n"
                       for i, (method,params) in enumerate([("initialize",{"protocolVersion":"2025-11-25"}),
                           ("tools/call",{"name":"nora_library","arguments":args})]))
    run = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=12)
    assert "panic" not in run.stderr, run
    if cli:
        assert bool(run.returncode) == fail, (args, run)
        return None if fail else json.loads(run.stdout)
    assert run.returncode == 0, run
    result = json.loads(run.stdout.splitlines()[-1])["result"]
    assert result["isError"] == fail, (args, result)
    return result.get("structuredContent")

def request(action, name, **kwargs):
    return {"action":action, "name":name, **kwargs}

def create(name, text, **kwargs):
    return call(request("create",name,text=text), **kwargs)

def render(root, src, outname):
    r = subprocess.run([BIN,"eval",src,"--out",str(out/outname)],cwd=root,capture_output=True,timeout=15)
    assert not r.returncode, r.stderr
    return (out/outname).read_bytes()

def checksum(b):
    h = 14695981039346656037
    for byte in b: h = ((h ^ byte) * 1099511628211) & ((1<<64)-1)
    return h.to_bytes(8,"little")

with tempfile.TemporaryDirectory(prefix="nora-library-test-") as temp:
    base = Path(temp)
    assets, out, incoming = base/"bank", base/"out", base/"incoming"
    for folder in (assets,out,incoming): folder.mkdir()
    for name,level in [("one.wav",3000),("two.wav",5000)]:
        with wave.open(str(assets/name),"wb") as f:
            f.setparams((1,2,48000,0,"NONE","raw"))
            f.writeframes(struct.pack("<600h", *([level]*600)))

    kit = "instrument 1\nzone 36 36 36 1 127 one.wav\n"
    fx = "effect 1\nmacro level 900 0 1100\ngain 0:$level\n"
    pat = "pattern 1 480\nnote 0 36 120 240\nnote 480 36 80 240\n"
    song = "mix 48000 60000\ninstrument d kit.nori\neffect master preset mix.nore\npattern d roll.norn 0 120\n"
    pack = ("pack 1 Blue 1.0.0\ninstrument kit.nori\nrack mix.nore\npattern roll.norn\n"
            "song session.nora\nsample one.wav CC0-1.0 generated for this test\n")
    create("kit.nori",kit,fail=True,edit=False)
    assert not (assets/"kit.nori").exists()
    k=create("kit.nori",kit)
    create("kit.nori",kit,fail=True)
    create("mix.nore",fx,cli=True)
    p=create("roll.norn",pat)
    create("session.nora",song)
    assert call({"action":"list","kind":"pattern","q":"ROLL"},edit=False)["items"] == ["roll.norn"]
    assert call(request("get","kit.nori"),cli=True,edit=False)["text"] == kit
    assert call(request("inspect","session.nora"))["references"] == ["kit.nori","mix.nore","roll.norn"]
    a=call({"action":"list","limit":2})
    b=call({"action":"list","limit":2,"after":a["next_after"]})
    assert a["items"]+b["items"] == sorted(p.name for p in assets.iterdir() if p.is_file())[:4]
    for args in [{"action":"list","limit":0},{"action":"list","limit":65},{"action":"list","q":23},
                 request("delete","roll.norn", revision=p["revision"]),request("delete","kit.nori", revision=k["revision"]),
                 request("delete","one.wav",revision=call(request("get","one.wav"))["revision"]),
                 request("replace","kit.nori",text=kit),request("replace","kit.nori",text=kit,revision="0"*16),
                 request("replace","kit.nori",text="instrument 1",revision=k["revision"]),
                 request("create","exec.sh",text="whoami"),request("create","evil.nori",text=kit.replace("one.wav","../one.wav")),
                 request("create","evil.nora",text="mix 48000 500\nlayer /tmp/bad.wav 0 1000 0 0"),
                 request("create","evil.norn",text=pat.replace("120","128")),
                 request("create","evil.norn",text="pattern 1 480\nnote 0 36 80 1\n"+"note 0 36 80 1\n"*512),
                 request("create","evil.nora",text=song.replace("120","0")),
                 request("create","evil.nora",text=song.replace("120","20")),
                 request("create","evil.nora",text=song+"pattern d roll.norn 99999999 100"),
                 request("get","../kit.nori"),request("replace","kit.nori",revision=k["revision"],text=kit+" "*32768)]:
        call(args,fail=True)
    assert (assets/"kit.nori").read_text() == kit
    assert not (assets/".nora-library-lock").exists()
    for bad in [pack.replace("1.0.0","1.00.0"), pack.replace("1.0.0","999999999999.0.0"),
                pack.replace("one.wav","../one.wav"), pack.replace("one.wav","two.wav"),
                pack.replace(" CC0-1.0 generated for this test",""), pack+"sample One.wav x y\n",
                pack+"sample one.wav x y\n",pack+"instrument Blue.norp\n",pack.replace("roll.norn","nonexistent.norn"),
                pack.replace("pattern roll.norn\n",""), pack+"shell exec\n"]:
        create("Blue.norp",bad,fail=True)
        assert not (assets/"Blue.norp").exists()
    for special in ("link.wav","pipe.wav","big.wav","hard.wav"):
        file=assets/special
        if special=="link.wav": file.symlink_to(assets/"one.wav")
        elif special=="pipe.wav": os.mkfifo(file)
        elif special=="hard.wav": os.link(assets/"one.wav",file)
        else:
            with file.open("wb") as f: f.truncate(16*1024*1024+1)
        call(request("get",special),fail=True)
        create("Blue.norp",pack+f"sample {special} CC0-1.0 x\n",fail=True)
        file.unlink()
    wav=call(request("create","copy.wav",**{"from":"one.wav"}))
    wav=call(request("replace","copy.wav",revision=wav["revision"],**{"from":"two.wav"}))
    assert (assets/"copy.wav").read_bytes()==(assets/"two.wav").read_bytes()
    call(request("delete","copy.wav",revision=wav["revision"]),cli=True)
    snap=create("Blue.norp",pack,cli=True)
    assert call(request("inspect","Blue.norp"))["count"]==5
    assert call(request("get","Blue.norp"))["text"]==pack
    call(request("replace","Blue.norp",revision=snap["revision"],text=pack),fail=True)
    new_pack=pack.replace("1.0.0","1.1.0")
    snap=call(request("replace","Blue.norp",revision=snap["revision"],text=new_pack))
    call(request("export","Blue.norp"))
    call(request("export","Blue.norp"),fail=True)
    data=(out/"Blue.norp").read_bytes()
    assert data==(assets/"Blue.norp").read_bytes()
    transport=incoming/"Blue.norp"
    for broken in [data[:-1],data+b"bad",data[:-8]+b"badcheck",data[:12]+b"\xff"*4]:
        transport.write_bytes(broken)
        call(request("import","Blue.norp"),fail=True,root=incoming)
        assert list(incoming.iterdir())==[transport]
    # A valid checksum must never be mistaken for trusted content.
    for before,after in [(b"one.wav",b"../.wav"),(b"480 36 80",b"480 36 00"),(b"RIFF",b"EXEC")]:
        dirty=data[:-8].replace(before,after)
        assert dirty!=data[:-8] and len(dirty)==len(data)-8
        transport.write_bytes(dirty+checksum(dirty))
        call(request("import","Blue.norp"),fail=True,root=incoming)
        assert list(incoming.iterdir())==[transport]
    transport.write_bytes(data)
    install=call(request("import","Blue.norp"),root=incoming,cli=True)
    imported=incoming/install["directory"]
    call(request("import","Blue.norp"),root=incoming,fail=True)
    assert (imported/"PACK.txt").read_text()==new_pack
    assert create("Blue.norp",new_pack,root=imported)["revision"]==snap["revision"]
    before=render(assets,"session.nora","original.wav")
    assert render(imported,"session.nora","unpacked.wav")==before
    plain=song.replace("pattern d roll.norn 0 120","note d 0 36 120 duration=12000\nnote d 24000 36 80 duration=12000")
    create("expanded.nora",plain)
    assert render(assets,"expanded.nora","expanded.wav")==before
    create("other.nori",kit.replace("one.wav","two.wav"))
    alt=song.replace("kit.nori","other.nori").replace("0 120","0 96")
    create("second.nora",alt)
    assert render(assets,"second.nora","second.wav")!=before
    create("alt.nora",plain.replace("kit.nori","other.nori").replace("24000","30000").replace("12000","15000"))
    assert render(assets,"alt.nora","alternate.wav")== (out/"second.wav").read_bytes()
    call(request("delete","Blue.norp",revision=snap["revision"]))
    assert not (assets/"Blue.norp").exists() and (assets/"kit.nori").exists() and imported.exists()
    # Same initial revision: of two concurrent writers, at most one may win.
    def race(i):
        command=request("replace","roll.norn",revision=p["revision"],text=pat+f"# take {i}\n")
        return subprocess.run([BIN,"library","--assets",str(assets),"--outputs",str(out),"--writable-assets",json.dumps(command)],
                              capture_output=True,timeout=10).returncode
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(race,[1,2]))==[0,1]
    assert not (assets/".nora-library-lock").exists()
print("PASS: library CLI/MCP CRUD, bounded pages, guards, pack isolation, two kits, 96/120 BPM parity")
