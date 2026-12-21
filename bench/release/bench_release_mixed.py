#!/usr/bin/env python3
"""Original synthetic reproducible Nora MCP/process matrix; no user/audio assets.

All arms run 128 workflows on the same <=128 initialized stdio processes.
Jobs remain local; no network, installs, resets, or externally hosted inputs.
The optional trace saves exact wire payloads for offline tokenizer verification.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import tempfile
import threading
import time
import wave

JOBS=128
FRAMES=24000
INIT={"id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},
      "clientInfo":{"name":"release-mixed-test","version":"1"}}}
READY={"method":"notifications/initialized"}
PAGE=os.sysconf("SC_PAGE_SIZE")
OLD_SHA="d1f27ad040478fae6bc4538813c131294108931898a37c88c55acd63824efee3"
NEW_SHA="c64f75d148077ec9d9dae63d3bd46ebd753ad6e08a13d4c83d7c3082244e351e"

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def encode(msg):
    return (json.dumps(dict(msg,jsonrpc="2.0"),separators=(",",":"))+"\n").encode()

def millis(ns): return round(ns / 1e6, 4)

def ranks(rows):
    rows=sorted(rows)
    return {"n":len(rows), "p50_ms":millis(rows[math.ceil(len(rows)*0.50)-1]),
            "p95_ms":millis(rows[math.ceil(len(rows)*0.95)-1]),
            "max_ms":millis(rows[-1])}

class Client:
    def __init__(self, binary, root, write, trace):
        argv=[str(binary), "mcp", "--assets", str(root/"assets"),"--outputs",str(root/"output")]
        if write: argv += ["--writable-assets"]
        self.p=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=-1)
        self.p.stdin.write(encode(INIT));self.p.stdin.flush()
        assert json.loads(self.p.stdout.readline())["id"]==0
        self.p.stdin.write(encode(READY));self.p.stdin.flush()
        self.seq=1
        self.ops=[]
        self.trace=[] if trace else None

    def call(self, toolname, **args):
        seq=self.seq;self.seq+=1
        raw=encode({"id":seq,"method":"tools/call",
                    "params":{"name":"nora_"+toolname,"arguments":args}})
        start=time.perf_counter_ns()
        self.p.stdin.write(raw); self.p.stdin.flush()
        reply=self.p.stdout.readline()
        elapsed=time.perf_counter_ns()-start
        msg=json.loads(reply)
        assert msg["id"]==seq, (toolname, msg)
        assert "result" in msg, msg
        value=msg["result"]
        self.ops.append((toolname if toolname!="library" else args["action"],elapsed,len(raw),len(reply)))
        if self.trace is not None: self.trace.append([raw.decode(),reply.decode()])
        return value

    def close(self):
        if self.p.stdin: self.p.stdin.close()
        if self.p.wait(timeout=20)!=0: raise RuntimeError(self.p.stderr.read().decode())
        self.p.stdout.close();self.p.stderr.close()

def data(reply):
    assert not reply.get("isError"), reply
    return reply["structuredContent"]

def make_fixture(root, kind):
    assets=root/"assets";assets.mkdir();(root/"output").mkdir()
    samples=[((i*211)%8001-4000)*min(i,64,FRAMES-i)//64 for i in range(FRAMES)]
    with wave.open(str(assets/"Wave.wav"),"wb") as fh:
        fh.setparams((1,2,48000,FRAMES,"NONE",""))
        fh.writeframes(struct.pack("<"+"h"*FRAMES,*samples))
    pattern="pattern 1 480\nnote 0 69 40 18\nnote 120 69 82 25\nnote 240 69 98 30\n"
    if kind=="mixed":
        (assets/"Keys.nori").write_text("instrument 1\nzone 69 69 69 1 127 Wave.wav release=50\n")
        for i in range(JOBS):
            (assets/f"Take{i:03}.norn").write_text(pattern)
    if kind=="conflict": (assets/"Shared.norn").write_text(pattern)

def rss(pids):
    result=[]
    for pid in pids:
        try:
            result.append(int(Path(f"/proc/{pid}/statm").read_text().split()[1])*PAGE)
        except (FileNotFoundError,ProcessLookupError,IndexError):
            continue
    return result

def matrix(binary, kind, clients, trace):
    with tempfile.TemporaryDirectory(prefix="nora-release-mixed-") as td:
        root=Path(td); make_fixture(root,kind)
        check_cpu=sorted(os.sched_getaffinity(0))
        start=time.perf_counter_ns()
        pool=[]
        try:
            for _ in range(clients): pool.append(Client(binary,root,kind!="common",trace is not None))
            init_ms=millis(time.perf_counter_ns()-start)
            pids=[c.p.pid for c in pool]
            pre_rss=rss(pids)
            assert len(pre_rss)==clients, (len(pre_rss),clients)
            seen=[sum(pre_rss),max(pre_rss),1]
            stop=threading.Event()
            def monitor():
                while not stop.is_set():
                    sizes=rss(pids)
                    if sizes:
                        seen[0]=max(seen[0],sum(sizes));seen[1]=max(seen[1],max(sizes));seen[2]+=1
                    stop.wait(.0015)
            watcher=threading.Thread(target=monitor,daemon=True)
            go=threading.Barrier(clients+1)
            results=[None]*JOBS
            def work(j):
                c=pool[j]
                go.wait(timeout=30)
                for i in range(j,JOBS,clients):
                    begin=time.perf_counter_ns()
                    if kind=="common":
                        source=f"mix 48000 {FRAMES}\nlayer Wave.wav 0 {380+3*i} {i*8-500} 27:83\n"
                        assert data(c.call("inspect",asset="Wave.wav"))["frames"]==FRAMES
                    else:
                        filename=f"Take{i:03}.norn"
                        first=data(c.call("library",action="read_events",name=filename,limit=1))
                        assert first["events"]==[[0,0,69,40,18]]
                        velocity=45+i%75
                        second=data(c.call("library",action="patch_events",name=filename,revision=first["revision"],
                                           edits=[{"index":0,"velocity":velocity}]))
                        assert second["edited"]==1 and second["revision"]!=first["revision"]
                        source=f"mix 48000 44000\nclock 480\ntempo 0 120\ninstrument keys Keys.nori\npattern keys {filename} tick=0\n"
                    assert data(c.call("preflight",recipe=source))["pcm_checked"] is False
                    art=data(c.call("eval",recipe=source))["artifact"]
                    results[i]=(time.perf_counter_ns()-begin,art)
                assert check_cpu==sorted(os.sched_getaffinity(0))
            with ThreadPoolExecutor(max_workers=clients) as tp:
                pending=[tp.submit(work,j) for j in range(clients)]
                watcher.start()
                start=time.perf_counter_ns();go.wait(timeout=30)
                try:
                    for task in pending: task.result(timeout=45)
                finally:
                    wall=time.perf_counter_ns()-start
                    stop.set();watcher.join()
            assert all(results)
            sums=[sha(root/"output"/item[1]) for item in results]
            assert len(set(sums))>=70, "not a corpus of distinct outputs"
            if kind=="mixed":
                for i in range(JOBS):
                    expected=f"note 0 69 {45+i%75} 18"
                    assert expected in (root/"assets"/f"Take{i:03}.norn").read_text()
                assert not list((root/"assets").glob(".nora-*"))
            operations={}
            wire=[0,0]
            for c in pool:
                for op,lat,inp,out in c.ops:
                    operations.setdefault(op,[]).append(lat)
                    wire[0]+=inp;wire[1]+=out
                if trace is not None:
                    for rec in c.trace:
                        trace.write(json.dumps(rec,separators=(",",":"))+"\n")
            return {"clients":clients,"workflows":JOBS,"startup_ms":init_ms,
                "wall_ms":millis(wall),"workflows_per_second":round(JOBS*1e9/wall,2),
                "workflow_latency":ranks([v[0] for v in results]), "operations":{op:ranks(a) for op,a in operations.items()},
                "request_bytes":wire[0],"response_bytes":wire[1],"token_count":None,
                "peak_sampled_largest_worker_rss_bytes":seen[1],"peak_sampled_aggregate_worker_rss_bytes":seen[0],
                "warm_entry_aggregate_rss_bytes":sum(pre_rss),"rss_samples":seen[2],
                "ordered_wav_hash_set_sha256":hashlib.sha256(''.join(sums).encode()).hexdigest()}
        finally:
            for c in reversed(pool): c.close()

def same_resource(new, clients):
    with tempfile.TemporaryDirectory(prefix="nora-release-conflict-") as td:
        root=Path(td);make_fixture(root,"conflict")
        pool=[]
        try:
            for _ in range(clients): pool.append(Client(new,root,True,False))
            before=data(pool[0].call("library",action="read_events",name="Shared.norn",limit=1))
            go=threading.Barrier(clients+1)
            def work(i):
                go.wait(timeout=20)
                ans=pool[i].call("library",action="patch_events",name="Shared.norn",revision=before["revision"],
                                 edits=[{"index":0,"velocity":45+i%75}])
                return ans
            with ThreadPoolExecutor(max_workers=clients) as tp:
                pending=[tp.submit(work,i) for i in range(clients)]
                go.wait(timeout=20)
                result=[p.result(timeout=20) for p in pending]
            winners=[i for i,r in enumerate(result) if not r.get("isError")]
            assert len(winners)==1, winners
            final=data(pool[0].call("library",action="read_events",name="Shared.norn",limit=1))
            assert final["events"]==[[0,0,69,45+winners[0]%75,18]]
            reasons={}
            for r in result:
                if r.get("isError"):
                    label=r["content"][0]["text"]
                    reasons[label]=reasons.get(label,0)+1
            assert not list((root/"assets").glob(".nora-*"))
            return {"clients":clients,"admitted":1,"conflict_or_stale":clients-1,"error_reasons":reasons,
                    "patch_latency":ranks([c.ops[-1 if j else -2][1] for j,c in enumerate(pool)])}
        finally:
            for c in reversed(pool): c.close()

def staged_cancel(binary):
    with tempfile.TemporaryDirectory(prefix="nora-release-cancel-") as td:
        root=Path(td);make_fixture(root,"common")
        cmd=[str(binary),"mcp","--assets",str(root/"assets"),"--outputs",str(root/"output")]
        p=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        try:
            recipe=("mix 48000 2880000\neffect master lowpass 650 .707\n"+"layer Wave.wav 0 18 0 0 plays=120\n"*30)
            request=encode({"id":1,"method":"tools/call","params":{"name":"nora_eval",
                "arguments":{"recipe":recipe,"output":"do-not-publish.wav"}}})
            p.stdin.write(encode(INIT)+encode(READY)+request)
            cutoff=time.monotonic()+8
            while not list((root/"output").glob(".nora-*.tmp")):
                if time.monotonic()>cutoff: raise AssertionError("no real staging observed")
                assert not list((root/"output").glob("*.wav"))
                time.sleep(.001)
            note=encode({"method":"notifications/cancelled","params":{"requestId":1,"reason":"local deterministic test"}})
            start=time.perf_counter_ns()
            output,error=p.communicate(note,timeout=15)
            elapsed=time.perf_counter_ns()-start
            assert p.returncode==0 and not error, error
            replies=[json.loads(line)["id"] for line in output.splitlines()]
            assert replies==[0] and not list((root/"output").iterdir()), (replies,list((root/"output").iterdir()))
            return {"cancelled_after_staging":True,"published_artifacts":0,"remaining_temp":0,
                    "cancel_to_exit_ms":millis(elapsed),"wire_cancel_bytes":len(note)}
        finally:
            if p.poll() is None: p.kill();p.communicate()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--old",type=Path,required=True);p.add_argument("--new",type=Path,required=True)
    p.add_argument("--clients",default="1,4,16,32,64,128");p.add_argument("--rounds",type=int,default=2)
    p.add_argument("--out",type=Path,required=True);p.add_argument("--trace",type=Path)
    p.add_argument("--rebuilt-source", help="Actual source commit of a locally rebuilt candidate")
    a=p.parse_args()
    tag="d3aed9c"
    old_sha,new_sha=sha(a.old.resolve()),sha(a.new.resolve())
    if old_sha!=OLD_SHA: p.error("need the published v0.1.0 Linux ELF")
    if new_sha!=NEW_SHA:
        if not a.rebuilt_source: p.error("not the recorded d3aed9c ELF; supply actual commit with --rebuilt-source")
        tag="rebuilt "+a.rebuilt_source
    binaries={"v0.1.0":a.old.resolve(),tag:a.new.resolve()}
    n=[int(x) for x in a.clients.split(",")]
    assert 1<=a.rounds<=4 and n and all(0<x<=128 for x in n)
    receipt={"host":platform.platform(),"affinity":sorted(os.sched_getaffinity(0)),
        "python":platform.python_version(),"store":"tmpfs scratch; no SSD or remote claim",
        "benchmark":"old/new common (inspect/preflight/render) ABBA; current mixed adds per-resource edit/read; no old edit/cancel feature claim",
        "old_sha256":old_sha,"new_sha256":new_sha,"exact_recorded_candidate":new_sha==NEW_SHA,"samples":[],"conflict":[]}
    trace=gzip.open(a.trace,"xt",compresslevel=3) if a.trace else None
    common=None; mixed=None
    def record(tag,variant,count,rep):
        nonlocal common,mixed
        metrics=matrix(binaries[variant],tag,count,trace)
        if tag=="common":
            common=metrics["ordered_wav_hash_set_sha256"] if common is None else common
            assert metrics["ordered_wav_hash_set_sha256"]==common
        else:
            mixed=metrics["ordered_wav_hash_set_sha256"] if mixed is None else mixed
            assert metrics["ordered_wav_hash_set_sha256"]==mixed
        receipt["samples"].append({"arm":tag,"version":variant,"rep":rep,**metrics})
        a.out.write_text(json.dumps(receipt,indent=2)+"\n")
        print(tag,variant,count,rep,metrics["wall_ms"],metrics["workflow_latency"]["p95_ms"],flush=True)
    try:
        for count in n:
            for rep in range(a.rounds):
                order=list(binaries) if rep%2==0 else list(reversed(binaries))
                for variant in order: record("common",variant,count,rep)
            record("mixed",tag,count,0)
        for count in n:
            receipt["conflict"].append(same_resource(binaries[tag],count))
        receipt["cancellation"]=staged_cancel(binaries[tag])
        a.out.write_text(json.dumps(receipt,indent=2)+"\n")
    finally:
        if trace is not None: trace.close()
if __name__=="__main__": main()
