#!/usr/bin/env python3
"""Compare equal renders across warm local Nora MCP clients on Linux."""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import statistics
import sys
import tempfile
import threading
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
from make_paper_steps import create, recipe, RATE, TAKE_FRAMES, NAMES

T = time.perf_counter_ns
PAGE_KIB = os.sysconf("SC_PAGE_SIZE") // 1024
INIT = {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"nora-parallel-bench","version":"1"}}}
VARY = [{"layer":2,"field":"gain_milli"},{"layer":2,"field":"pan_milli"},{"layer":3,"field":"start_frame"}]

def ms(start):
    return (T() - start) / 1e6

def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def nbytes(x):
    return (json.dumps(x, ensure_ascii=False, separators=(",",":")) + "\n").encode()

def pctl(values, fraction):
    return sorted(values)[math.ceil(len(values)*fraction)-1]

class Client:
    def __init__(self, proc):
        self.proc = proc
        self.ident = 0

    @classmethod
    async def launch(cls, exe, sources, out):
        p = await asyncio.create_subprocess_exec(str(exe), "mcp", "--assets", str(sources), "--outputs", str(out),
              stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=2**20)
        c = cls(p)
        assert "serverInfo" in (await c.exchange(INIT))[0]
        return c

    async def exchange(self, line):
        data=nbytes(line)
        start=T()
        self.proc.stdin.write(data)
        await self.proc.stdin.drain()
        raw=await asyncio.wait_for(self.proc.stdout.readline(), 30)
        elapsed=ms(start)
        assert raw, "Unexpected end of MCP stdout"
        r=json.loads(raw)
        assert r.get("id")==line["id"] and "result" in r,r
        result=r["result"]
        assert not result.get("isError", False),result
        return result,len(data),len(raw),elapsed

    async def call(self,name,arguments):
        self.ident+=1
        value,tx,rx,d=await self.exchange({"jsonrpc":"2.0","id":self.ident,"method":"tools/call","params":{"name":name,"arguments":arguments}})
        payload=value.get("structuredContent")
        if payload is None:
            payload=json.loads(value["content"][0]["text"])
        return payload,tx,rx,d

    async def close(self):
        self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(),4)
        except asyncio.TimeoutError:
            self.proc.kill()
            await self.proc.wait()

def snapshot(pids):
    samples=[]
    for pid in pids:
        try:
            row=Path(f"/proc/{pid}/statm").read_text().split()
            samples.append(int(row[1])*PAGE_KIB)
        except FileNotFoundError:
            return None
    return sum(samples)

class Memory:
    def __init__(self, clients):
        self.pids=[c.proc.pid for c in clients]
        self.samples=[]
        self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)

    def run(self):
        while not self.stop.is_set():
            value=snapshot(self.pids)
            if value is not None:self.samples.append(value)
            self.stop.wait(.004)

    def collect(self):
        self.stop.set();self.thread.join()
        value=snapshot(self.pids)
        if value is not None:self.samples.append(value)
        return max(self.samples),len(self.samples)

def artifact_names(payload):
    if "takes" in payload:
        takes=payload["takes"]
        assert [take["index"] for take in takes]==list(range(len(takes)))
        return [take["artifact"] for take in takes]
    return [payload["artifact"]]

def pick_jobs(workers,takes,mode):
    if mode=="eval":
        return [[i] for i in range(takes)]
    size=min(16,math.ceil(takes/workers))
    return [list(range(i,min(i+size,takes))) for i in range(0,takes,size)]

async def bench(exe,sources,out,n,takes,rounds,mode,oracle):
    start=T()
    clients=await asyncio.gather(*(Client.launch(exe,sources,out) for _ in range(n)))
    cold=ms(start)
    variants=[(330+i*5,(i*71)%1401-700,5140+(i*121)%5200) for i in range(takes)]
    recipes=[recipe(v) for v in variants]
    jobs=pick_jobs(n,takes,mode)
    async def call(c,tags):
        if mode=="eval":
            return await c.call("nora_eval",{"recipe":recipes[tags[0]],"channels":2,"format":"pcm16"})
        if mode=="batch":
            return await c.call("nora_batch",{"recipes":[recipes[i] for i in tags],"channels":2,"format":"pcm16"})
        return await c.call("nora_sweep",{"recipe":recipe(variants[0]),"vary":VARY,"variants":[variants[i] for i in tags],"channels":2,"format":"pcm16"})
    async def sample():
        start=T()
        async def agent(k,c):
            taken=[]
            for tags in jobs[k::n]:
                value,tx,rx,lat=await call(c,tags)
                taken.append((tags,artifact_names(value),tx,rx,lat))
            return taken
        joined=await asyncio.gather(*(agent(k,c) for k,c in enumerate(clients)))
        return [x for group in joined for x in group],ms(start)
    try:
        # One identical untimed warm-up and byte validation for each cell.
        rows=[]
        for it in range(rounds+1):
            mem=Memory(clients)
            mem.thread.start()
            try:results,elapsed=await sample()
            finally:peak,ns=mem.collect()
            names=set()
            for tags,arts,*_ in results:
                assert len(tags)==len(arts),(tags,arts)
                for i,name in zip(tags,arts):
                    assert Path(name).name==name and name.endswith(".wav") and name not in names,name
                    names.add(name)
                    path=out/name
                    with wave.open(str(path),"rb") as wf:
                        assert (wf.getnchannels(),wf.getsampwidth(),wf.getframerate(),wf.getnframes())==(2,2,RATE,TAKE_FRAMES)
                        pcm=hashlib.sha256(wf.readframes(TAKE_FRAMES)).hexdigest()
                    if i not in oracle:oracle[i]=pcm
                    assert oracle[i]==pcm,(mode,n,i)
                    path.unlink()
            assert len(names)==takes
            if it:rows.append({"wall_ms":round(elapsed,5),"rss_kib_sampled":peak,"rss_samples":ns,
                               "calls":len(results),"input_bytes":sum(x[2] for x in results),
                               "output_bytes":sum(x[3] for x in results),
                               "call_ms":[round(x[4],5) for x in results]})
        pooled=[t for row in rows for t in row["call_ms"]]
        return {"mode":mode,"workers":n,"largest_takes_per_call":max(map(len,jobs)),"artifacts_per_wave":takes,
                "startup_ms_excluded":round(cold,3),"runs":rows,
                "summary":{"wave_ms_p50":round(statistics.median(r["wall_ms"] for r in rows),3),
                 "wave_ms_p95":round(pctl([r["wall_ms"] for r in rows],.95),3),
                 "call_ms_p50":round(statistics.median(pooled),3),"call_ms_p95":round(pctl(pooled,.95),3),
                 "renders_per_second":round(1000*takes*len(rows)/sum(r["wall_ms"] for r in rows),2),
                 "input_B_per_wave_p50":int(statistics.median(r["input_bytes"] for r in rows)),
                 "output_B_per_wave_p50":int(statistics.median(r["output_bytes"] for r in rows)),
                 "total_B_per_wave_p50":int(statistics.median(r["input_bytes"]+r["output_bytes"] for r in rows)),
                 "peak_sampled_aggregate_rss_kib":max(r["rss_kib_sampled"] for r in rows)}}
    finally:
        await asyncio.gather(*(c.close() for c in clients))

async def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",type=Path,required=True,help="existing executable; never installed or downloaded")
    p.add_argument("--json",type=Path,required=True)
    p.add_argument("--workers",nargs="+",type=int,default=[1,4,16,64])
    p.add_argument("--takes",type=int,default=128)
    p.add_argument("--rounds",type=int,default=6)
    args=p.parse_args()
    assert sys.platform.startswith("linux") and 1<=args.takes<=128 and 1<=args.rounds<=20
    assert all(1<=n<=min(args.takes,64) for n in args.workers)
    assert not args.json.exists(),"Choose a new receipt filename."
    exe=args.nora.resolve()
    with tempfile.TemporaryDirectory(prefix="nora-mcp-public-") as tmp:
        base=Path(tmp);dest=base/"renders";dest.mkdir();sources=create(base/"assets")
        durable={"bench":"original synthetic Paper Steps; equal half-second PCM16 stereo takes",
         "binary_sha256":digest(exe),"platform":platform.platform(),"logical_cpus":len(os.sched_getaffinity(0)),
         "warmup_per_cell":1,"timed_waves_per_cell":args.rounds,"frames_per_take":TAKE_FRAMES,"rate":RATE,
         "sources_sha256":{n:digest(sources/n) for n in NAMES},
         "measurement":{"bytes":"actual UTF-8 JSONL TX+RX, no initializes or WAV payload",
          "rss":"maximum simultaneous sample of summed per-process resident pages; includes shared double-counting",
          "clock":"warm local subprocess IPC and file render parsed to receipt; excludes setup and PCM validation",
          "scope":"fixed 128 or requested variant outputs; three API strategies; no network or token estimates"},
         "cells":[]}
        oracle={}
        for n in args.workers:
            modes=["eval","batch","sweep"]
            if n!=args.workers[0]:random.Random(91+n).shuffle(modes)
            for mode in modes:
                result=await bench(exe,sources,dest,n,args.takes,args.rounds,mode,oracle)
                durable["cells"].append(result)
                print(n,mode,result["summary"],flush=True)
        assert len(oracle)==args.takes and len(set(oracle.values()))==args.takes
        durable["parity"]={"passed":True,"distinct_take_count":len(oracle),"pcm_sha256":[oracle[i] for i in range(args.takes)]}
        args.json.write_text(json.dumps(durable,indent=2)+"\n", encoding="utf-8")

if __name__=="__main__":
    asyncio.run(main())
