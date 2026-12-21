#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_effect_sweeps.py"""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import wave


ROOT = """mix 48000 4800
curve room 0:600 1200:600 1800:600 2400:600 3000:600 3600:600 4799:600
bus Dry master
bus Outside master
layer tone.wav 0 1000 0 0 bus=Dry
layer tone.wav 0 1000 0 0 bus=Outside
effect Dry gain_curve room rise 1200 3600
effect Outside lowpass 1150 0.707
effect Outside gain_curve room fall 1200 3600
"""
TARGETS = [
    {"bus":"Outside","effect":0,"field":"frequency_hz"},
    {"bus":"Dry","effect":0,"field":"transition_start_frame"},
    {"bus":"Dry","effect":0,"field":"transition_end_frame"},
    {"bus":"Outside","effect":1,"field":"transition_start_frame"},
    {"bus":"Outside","effect":1,"field":"transition_end_frame"},
    {"layer":0,"field":"pan_milli"},
]
ROWS = [[1150,1200,3600,1200,3600,0],[950,1800,3000,1800,3000,-120],
        [4400,2400,4799,2400,4799,250]]


def direct(row):
    hz,start,end,_,_,pan=row
    return (ROOT.replace("1150 0.707",f"{hz} 0.707")
            .replace("1200 3600",f"{start} {end}")
            .replace("tone.wav 0 1000 0 0 bus=Dry",f"tone.wav 0 1000 {pan} 0 bus=Dry"))


def main():
    with tempfile.TemporaryDirectory(prefix="nora-effect-sweeps-") as temp:
        root=Path(temp)
        assets,outputs=root/"assets",root/"outputs"
        assets.mkdir()
        outputs.mkdir()
        with wave.open(str(assets/"tone.wav"),"wb") as f:
            f.setparams((1,2,48000,0,"NONE","not compressed"))
            f.writeframes(b"".join(struct.pack("<h",i*997%15000-7500) for i in range(4800)))
        with subprocess.Popen([os.environ["NORA"],"mcp","--assets",str(assets),"--outputs",str(outputs)],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE) as server:
            serial=0
            def rpc(method, params):
                nonlocal serial
                serial+=1
                server.stdin.write((json.dumps({"jsonrpc":"2.0","id":serial,"method":method,"params":params})+"\n").encode())
                server.stdin.flush()
                packet=json.loads(server.stdout.readline())
                assert packet["id"]==serial and "error" not in packet,packet
                return packet["result"]
            def call(name,args):
                return rpc("tools/call",{"name":name,"arguments":args})
            rpc("initialize",{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"effect-test","version":"1"}})
            base={"recipe":ROOT,"vary":TARGETS,"variants":ROWS}
            sweep=call("nora_sweep",base)
            assert not sweep["isError"],sweep
            batch=call("nora_batch",{"recipes":[direct(row) for row in ROWS]})
            assert not batch["isError"],batch
            def wavs(reply):
                takes=reply["structuredContent"]["takes"]
                assert len(takes)==3 and all("error" not in t for t in takes),takes
                return [(outputs/t["artifact"]).read_bytes() for t in takes]
            assert wavs(sweep)==wavs(batch)
            assert len(set(wavs(sweep)))==3
            # Rollback on a malformed second variant; do not publish the first.
            bad_rows=[
                [24000,*ROWS[0][1:]],
                [1150,2500,2400,1200,3600,0],
                [1150,1200,4800,1200,3600,0],
                [1150.0,*ROWS[0][1:]],
            ]
            prior=set(outputs.iterdir())
            for bad in bad_rows:
                failure=call("nora_sweep",dict(base,variants=[ROWS[0],bad]))
                assert failure["isError"] and set(outputs.iterdir())==prior, failure
            for target in (
                {"bus":"Dry","effect":0,"field":"frequency_hz"},
                {"bus":"Outside","effect":8,"field":"frequency_hz"},
                {"bus":"Unlisted","effect":0,"field":"frequency_hz"},
                {"bus":"Outside","effect":0,"field":"transition_end_frame"},
                {"layer":0,"bus":"Outside","effect":0,"field":"frequency_hz"},
            ):
                failure=call("nora_sweep",dict(base,vary=[target],variants=[[1000]]))
                assert failure["isError"] and set(outputs.iterdir())==prior, failure
            failure=call("nora_sweep",dict(base,vary=[TARGETS[0]]*2,variants=[[1000,2000]]))
            assert failure["isError"] and set(outputs.iterdir())==prior, failure
            for recipe in (ROOT.replace("gain_curve room","gain_curve missing",1), ROOT.replace("1200:600","0:600"),
                           ROOT.replace("rise 1200 3600","rise 3600 1200")):
                failure=call("nora_eval",{"recipe":recipe})
                assert failure["isError"] and set(outputs.iterdir())==prior, failure
            # Exercise the integrated contract: signed layer gain and typed
            # effect rows work in one sweep with true mono output.
            subtraction=ROOT.replace("layer tone.wav 0 1000 0 0 bus=Dry\n",
                                     "layer tone.wav 0 1000 0 0 bus=Outside\n")
            signed=call("nora_sweep",{
                "recipe":subtraction,"channels":1,
                "vary":[{"layer":0,"field":"gain_milli"},TARGETS[0]],
                "variants":[[-1000,950],[-750,4400]],
            })
            assert not signed["isError"] and signed["structuredContent"]["channels"]==1,signed
            null,residual=signed["structuredContent"]["takes"]
            with wave.open(str(outputs/null["artifact"]),"rb") as f:
                assert f.getnchannels()==1 and f.readframes(4800)==b"\0"*9600
            with wave.open(str(outputs/residual["artifact"]),"rb") as f:
                assert f.getnchannels()==1 and f.readframes(4800)!=b"\0"*9600
            server.stdin.close()
            assert server.wait(timeout=10)==0
        print("Nora: typed filters + coupled complementary gain transitions, exact rows and fail-before-publish checks passed")


if __name__=="__main__":
    main()
