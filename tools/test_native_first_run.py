#!/usr/bin/env python3
"""No host staging between a new scoped MCP session and a verified cold replay."""
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import time

NORA=Path(os.environ["NORA"]).resolve()

class Client:
    def __init__(self,a,o,writable=True):
        args=[NORA,"mcp","--assets",a,"--outputs",o]
        if writable:args+=["--writable-assets"]
        self.proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        self.sel=selectors.DefaultSelector();self.sel.register(self.proc.stdout,selectors.EVENT_READ)
        self.id=0;self.metrics=[]
        self.req("initialize",{"protocolVersion":"2025-11-25"})

    def req(self,method,params):
        self.id+=1
        line=(json.dumps(dict(jsonrpc="2.0",id=self.id,method=method,params=params),separators=(",",":"))+"\n").encode()
        began=time.perf_counter();self.proc.stdin.write(line)
        assert self.sel.select(20), (self.id,method,"Nora reply timeout")
        response=self.proc.stdout.readline()
        r=json.loads(response);assert r["id"]==self.id,r
        if method=="tools/call":
            self.metrics.append(dict(tool=params["name"],action=params["arguments"].get("action"),
                request_bytes=len(line),reply_bytes=len(response),ms=round((time.perf_counter()-began)*1000,3)))
        assert not r.get("error"), r
        out=r["result"];assert not out.get("isError",False),out
        return out.get("structuredContent",out)

    def tool(self,tool_name,**args):
        return self.req("tools/call",dict(name="nora_"+tool_name,arguments=args))

    def library(self,action,name,**args):
        return self.tool("library",action=action,name=name,**args)

    def __enter__(self):return self
    def __exit__(self,typ,value,tb):
        self.sel.close();self.proc.stdin.close()
        if typ is not None:self.proc.kill()
        result=self.proc.wait(6)
        if typ is None:assert not result,self.proc.stderr.read()
        self.proc.stdout.close();self.proc.stderr.close()

def sha(p):
    digest = hashlib.sha256()
    with p.open("rb") as source:
        for block in iter(lambda: source.read(64 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

with tempfile.TemporaryDirectory(prefix="nora-fresh-first-run-") as temp:
    root=Path(temp);assets=root/"session";outputs=root/"outputs";cold_outputs=root/"receiver-outputs"
    for d in (assets,outputs,cold_outputs):d.mkdir()
    song="mix 48000 26000\ninstrument T Tone.nori\nnote T 80 62 110 duration=19000\n"
    notes="# First Run\n\nOriginal test cue, generated entirely in Nora.\n"
    score="First-Run.nora";instrument="Tone.nori";notes_name="Notes.md";master="Master.wav"
    manifest=("project 2 First-Run 1.0.0 First-Run.nora master=Master.wav notes=Notes.md\n"
              "song First-Run.nora\n"
              "master Master.wav CC0-1.0 Original generated cue | creator=Nora test fixture\n"
              "notes Notes.md\ninstrument Tone.nori\n")
    bundle="First-Run.norie"
    assert not list(assets.iterdir()) and not list(outputs.iterdir())
    # Only Nora writes authored resources, the recorded master, its
    # archive, and the fresh session directory. The harness reads receipts
    # and hashes for assertions, not host-stage files into either root.
    with Client(assets,outputs) as live:
        live.library("create",instrument,text="instrument 1\nvoice pluck brightness=490 seed=8\n")
        live.library("create",notes_name,text=notes)
        live.library("create",score,text=song)
        dry=live.tool("preflight",recipe_file=score,format="pcm24")
        assert dry["frames"]==26000
        outs=live.tool("eval",recipe_file=score,format="pcm24",output="Audition.wav")
        expected=sha(outputs/outs["artifact"])
        placed=live.library("create",master,artifact=outs["handle"])
        assert placed["kind"]=="audio" and sha(assets/master)==expected
        live.library("archive_create",bundle,text=manifest)
        assert {p.name for p in assets.iterdir()}=={bundle,score,master,notes_name,instrument}
        credits=live.library("archive_inspect",bundle,member=master)["member"]["rights"]
        assert credits["license"]=="CC0-1.0" and credits["creator"]=="Nora test fixture"
        assert live.library("archive_get_notes",bundle)["text"]==notes
        received=live.library("archive_import",bundle)["directory"]
        live_metrics=live.metrics
    cold_root=assets/received
    assert (cold_root/"MANIFEST.txt").read_text()==manifest
    assert sha(cold_root/master)==expected and not list(cold_outputs.iterdir())
    assert (cold_root/score).read_text()==song
    with Client(cold_root,cold_outputs,writable=False) as cold:
        result=cold.tool("eval",recipe_file=score,format="pcm24",output="Cold.wav")
        assert sha(cold_outputs/result["artifact"])==expected
        cold_metrics=cold.metrics
    assert sha(outputs/"Audition.wav")==expected and sha(assets/master)==expected
    print(json.dumps(dict(host_media_or_manifest_writes=0,archive_and_cold_pcm24_sha=expected,
        independent_source_credits=True, calls=live_metrics+cold_metrics),indent=2))
