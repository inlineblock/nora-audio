#!/usr/bin/env python3
"""Signed layer gain: standalone CLI + actual MCP exact cancellation and overlay.
Optional --game-assets DIR points to authorized LoadedPile.wav, GroundSettle.wav
and LoadedPile-Nora.wav; no game PCM is bundled in the repository.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--nora", default=os.environ.get("NORA"), required=not os.environ.get("NORA"))
parser.add_argument("--game-assets", type=Path)
args = parser.parse_args()
binary = str(Path(args.nora).resolve())

def write(path, samples, channels=1, rate=48000):
    with wave.open(str(path), "wb") as w:
        w.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))

def read(path):
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 2 and w.getnchannels() == 2 and w.getframerate() == 48000
        pcm = w.readframes(w.getnframes())
    return struct.unpack(f"<{len(pcm)//2}h", pcm)

def rpc(assets, outputs, tool, params):
    init = {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"polarity","version":"1"}}}
    req = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":params}}
    result = subprocess.run([binary,"mcp","--assets",str(assets),"--outputs",str(outputs)],
        input=json.dumps(init)+"\n"+json.dumps(req)+"\n",capture_output=True,text=True,check=True,timeout=10)
    return json.loads(result.stdout.splitlines()[1])["result"]

def spec(frames, *layers):
    return f"mix 48000 {frames}\n"+"".join("layer "+layer+"\n" for layer in layers)

with tempfile.TemporaryDirectory(prefix="nora-polarity-") as tmp:
    root = Path(tmp); assets = root/"assets"; outputs = root/"out"
    assets.mkdir(); outputs.mkdir()
    write(assets/"rail.wav", [-32768, 32767, -1, 1])
    write(assets/"stereo.wav", [12000, -9999, -11111, 8888, 12345, -111, -4096, 3276], channels=2)
    write(assets/"src.wav", [18001, -17000]*16, rate=24000)
    def eval_recipe(recipe):
        response=rpc(assets, outputs,"nora_eval",{"recipe":recipe})
        assert not response["isError"], response
        return read(outputs/response["structuredContent"]["artifact"])
    def cancel(asset, gain, pan, fades, frames, suffix=""):
        p=f"{asset} 0 {gain} {pan} {fades} {suffix}".strip()
        n=f"{asset} 0 {-gain} {pan} {fades} {suffix}".strip()
        assert eval_recipe(spec(frames,p,n)) == (0,)*(frames*2)
        assert eval_recipe(spec(frames,n,p)) == (0,)*(frames*2)
    direct=eval_recipe(spec(4,"rail.wav 0 1000 0 0"))
    assert direct == (-32768,-32768,32767,32767,-1,-1,1,1)
    assert eval_recipe(spec(4,"rail.wav 0 -1000 0 0")) == (32767,32767,-32767,-32767,1,1,-1,-1)
    assert eval_recipe(spec(4,"rail.wav 0 0 0 0")) == (0,)*8
    # Opposite signs must cancel in wide accumulation before final clipping,
    # even at rails, asymmetric stereo balance, fades and source conversion.
    for gain in [1,501,1000,4000]:
        cancel("rail.wav",gain,0,0,4)
        cancel("stereo.wav",gain,-321,"1:1",4)
        cancel("src.wav",gain,241,"4:5",64,"resample")
    for invalid in [-4001,4001]:
        assert rpc(assets,outputs,"nora_eval",{"recipe":spec(4,f"rail.wav 0 {invalid} 0 0")})["isError"]
    recipe=spec(4,"rail.wav 0 1000 0 0")
    sweep={"recipe":recipe,"vary":[{"layer":0,"field":"gain_milli"}],"variants":[[-4000],[-1000],[0],[1000],[4000]]}
    response=rpc(assets,outputs,"nora_sweep",sweep)
    assert not response["isError"], response
    for row,take in zip(sweep["variants"],response["structuredContent"]["takes"]):
        assert read(outputs/take["artifact"]) == eval_recipe(spec(4,f"rail.wav 0 {row[0]} 0 0"))
    before=set(outputs.iterdir())
    for invalid in [-4001,4001]:
        failure=rpc(assets,outputs,"nora_sweep",dict(sweep,variants=[[1000],[invalid]]))
        assert failure["isError"] and set(outputs.iterdir()) == before
    # Standalone CLI with a signed recipe and reference positive output.
    (assets/"signed.nora").write_text(spec(4,"rail.wav 0 1000 0 0","rail.wav 0 -1000 0 0"))
    subprocess.run([binary,"eval","signed.nora","--out","signed.wav"],cwd=assets,check=True,capture_output=True)
    assert read(assets/"signed.wav") == (0,)*8
    if args.game_assets:
        for name in ("LoadedPile.wav","GroundSettle.wav","LoadedPile-Nora.wav"):
            shutil.copyfile(args.game_assets/name,assets/name)
        # Same aligned gains in the pre-clipping mix; take 0 and 1 separately.
        # Use an existing authorized ground recording as a local context witness,
        # not a capture of the game engine/master chain.
        for take in range(2):
            start=take*29760; end=start+29760
            bed="GroundSettle.wav 0 500 0 0 in=0 out=29760"
            stock=f"LoadedPile.wav 0 500 0 0 in={start} out={end}"
            neg=f"LoadedPile.wav 0 -500 0 0 in={start} out={end}"
            new=f"LoadedPile-Nora.wav 0 500 0 0 in={start} out={end}"
            old=eval_recipe(spec(29760,bed,stock))
            target=eval_recipe(spec(29760,bed,new))
            replaced=eval_recipe(spec(29760,bed,stock,neg,new))
            assert replaced==target and old!=target
            print(f"game recording take {take}: exact {len(target)} sample cancellation+replacement; changed {sum(a!=b for a,b in zip(old,target))} samples")
print("PASS signed gain CLI/MCP; positive regression, range rejection, sweep preflight, stereo/fade/SRC cancellation")
