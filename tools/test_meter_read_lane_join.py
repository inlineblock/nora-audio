#!/usr/bin/env python3
"""Linux integration gate for the two independently staged MCP changes."""
import argparse,json,os,select,subprocess,sys,tempfile,time,wave
from pathlib import Path

def frame(i,tool_name,**args):
    return {"jsonrpc":"2.0","id":i,"method":"tools/call",
            "params":{"name":"nora_"+tool_name,"arguments":args}}

def notify(i):
    return {"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":i}}

def send(p,*rows):
    wire="".join(json.dumps(r,separators=(",",":"))+"\n" for r in rows)
    p.stdin.write(wire.encode())
    p.stdin.flush()

def take(p):
    assert select.select([p.stdout],[],[],8)[0],"Nora did not reply"
    return json.loads(p.stdout.readline())

def answer(row):
    assert "error" not in row and not row["result"].get("isError"),row
    return row["result"].get("structuredContent",row["result"])

def call_once(binary, assets, out, i, tool_name, **arguments):
    init={"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}
    line=lambda obj:json.dumps(obj,separators=(",",":"))+"\n"
    rec=subprocess.run([str(binary),"mcp","--assets",str(assets),"--outputs",str(out),
                        "--writable-assets"], input=line(init)+line(frame(i,tool_name,**arguments)),
                       text=True,capture_output=True,check=True,timeout=10)
    return answer(next(json.loads(row) for row in rec.stdout.splitlines()
                       if json.loads(row)["id"]==i))

def run(binary,root):
    assets=root/"inputs"; assets.mkdir()
    out=root/"outputs"; out.mkdir()
    sound=assets/"Programme.wav"
    with wave.open(str(sound),"wb") as f:
        f.setparams((1,2,48000,0,"NONE","not compressed"))
        block=b"\x00\x08\x00\xf8"*24000
        for _ in range(120): f.writeframesraw(block)
    original="pattern 1 480\nnote 0 57 91 72\n"
    (assets/"Guide.norn").write_text(original)
    (assets/"Readme.md").write_text("# Local edit\n")
    staging=root/"staging"; staging.mkdir()
    (staging/"Pocket.norn").write_text("pattern 1 480\nnote 0 42 99 120\n")
    (staging/"Pack.txt").write_text("pack 2 Focus 1.0.0\npattern Pocket.norn\n")
    call_once(binary,staging,out,10,"library",action="archive_create",name="Focus.norp",manifest="Pack.txt")
    (assets/"Focus.norp").write_bytes((staging/"Focus.norp").read_bytes())
    archive_rev=call_once(binary,assets,out,10,"library",action="archive_inspect",name="Focus.norp")["revision"]
    p=subprocess.Popen([str(binary),"mcp","--assets",str(assets),"--outputs",str(out),
       "--writable-assets"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    try:
        send(p,{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}})
        assert take(p)["id"]==1
        send(p,frame(2,"analyze",asset=sound.name,meters=True,bins=0,rail_limit=0))
        fd=Path(f"/proc/{p.pid}/fd")
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            opened=False
            for pin in fd.iterdir():
                try: opened=os.readlink(pin)==str(sound)
                except FileNotFoundError: continue
                if opened: break
            if opened: break
            time.sleep(0.001)
        else: raise AssertionError("active programme descriptor not observed")
        started=time.monotonic()
        send(p,frame(3,"library",action="list",kind="pattern",limit=1),
               frame(4,"library",action="get",name="Readme.md"),
               frame(5,"library",action="read_events",name="Guide.norn",limit=1))
        data={}
        for _ in range(3):
            row=take(p)
            assert row["id"] in (3,4,5),("typed read blocked by active analysis",row["id"])
            data[row["id"]]=answer(row)
        before_ms=(time.monotonic()-started)*1000
        assert data[3]["items"]==["Guide.norn"] and data[4]["text"]=="# Local edit\n"
        rev=data[5]["revision"]
        import_options=dict(action="archive_import",name="Focus.norp",members=["Pocket.norn"],revision=archive_rev)
        send(p,frame(10,"library",**import_options),notify(10),
               frame(11,"library",**import_options),
               frame(6,"library",action="patch_events",name="Guide.norn",revision=rev,
                     edits=[{"index":0,"velocity":102}]),
               frame(7,"library",action="read_events",name="Guide.norn",limit=1),
               frame(12,"library",action="list",kind="pattern",limit=3),
               frame(8,"library",action="get",name="Readme.md"),notify(8))
        assert (assets/"Guide.norn").read_text()==original and not (assets/"Pocket.norn").exists()
        send(p,notify(2),frame(9,"analyze",asset=sound.name,start_frame=0,frame_count=8000,meters=True))
        messages,_=p.communicate(timeout=15)
        rows=[json.loads(row) for row in messages.splitlines()]
        ids=[q["id"] for q in rows]
        assert p.returncode==0 and sorted(ids)==[6,7,9,11,12],ids
        assert ids.index(11)<ids.index(6)<ids.index(7) and ids.index(6)<ids.index(12),ids
        outrows={x["id"]:answer(x) for x in rows}
        assert outrows[6]["revision"]==outrows[7]["revision"]!=rev
        assert outrows[7]["events"][0][3]==102 and outrows[9]["frames"]==8000
        assert outrows[11]["copied"]==1 and outrows[12]["items"]==["Guide.norn","Pocket.norn"]
        assert (assets/"Pocket.norn").read_bytes()==(staging/"Pocket.norn").read_bytes()
        assert not list(out.iterdir())
        return {"typed_reads_ms_on_active_descriptor":round(before_ms,4),
                "active_meter_silent_cancel":True,"queued_metadata_silent_cancel":True,
                "queued_selected_import_cancelled":True,"selected_publish_then_pattern_write_then_typed_read":True,
                "revision_order_preserved":True,"reused_connection_short_meter_frames":8000}
    finally:
        if p.poll() is None:
            p.kill();p.communicate()

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",type=Path,default=Path(os.environ.get("NORA","./nora")))
    args=p.parse_args()
    if sys.platform!="linux":
        print("SKIP: active descriptor check requires Linux /proc.")
        raise SystemExit(0)
    with tempfile.TemporaryDirectory(prefix="nora-join-") as temp:
        print(json.dumps(run(args.nora.resolve(),Path(temp)),indent=2))
