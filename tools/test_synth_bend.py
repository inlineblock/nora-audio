#!/usr/bin/env python3
"""Rights-free synth bend regression for a built Nora executable. Python 3.9+."""
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import wave


def rpc(nora, assets, outputs, tool, arguments, error=None):
    init = {"id": 0, "jsonrpc": "2.0", "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"}}
    call = {"id": 1, "jsonrpc": "2.0", "method": "tools/call",
            "params": {"name": "nora_" + tool, "arguments": arguments}}
    p = subprocess.run([str(nora), "mcp", "--assets", str(assets), "--outputs", str(outputs)],
                       input=json.dumps(init) + "\n" + json.dumps(call) + "\n",
                       text=True, capture_output=True, check=True, timeout=30)
    result = json.loads(p.stdout.splitlines()[-1])["result"]
    if error is not None:
        assert result.get("isError") and error in str(result), result
        return
    assert not result.get("isError"), result
    return result["structuredContent"]


def render(nora, assets, outputs, recipe, name):
    opts = {"recipe": recipe, "format": "pcm24", "channels": 1}
    assert rpc(nora, assets, outputs, "preflight", opts)["ok"]
    info = rpc(nora, assets, outputs, "eval", dict(opts, output=name + ".wav"))
    path = outputs / info["artifact"]
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 3
        return path, w.getframerate(), w.readframes(w.getnframes())


def sample_frequency(pcm, rate, seconds, expected):
    center = round(rate * seconds)
    extent = round(rate * .048)
    window = pcm[3 * (center - extent):3 * (center + extent)]
    raw = [int.from_bytes(window[i:i+3], "little", signed=True) for i in range(0, len(window), 3)]
    mean = sum(raw) / len(raw)
    samples = [v - mean for v in raw]
    values = {}
    for lag in range(round(rate / expected * .92) - 1, round(rate / expected * 1.08) + 2):
        a, b = samples[:-lag], samples[lag:]
        dot = sum(x * y for x, y in zip(a, b))
        energy = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
        values[lag] = dot / energy if energy else 0.
    i = max(values, key=values.get)
    assert values[i] >= .92, (seconds, expected, values[i])
    offset = 0.
    if i-1 in values and i+1 in values:
        l, m, r = values[i-1], values[i], values[i+1]
        if abs(l - 2*m + r) > 1.e-10:
            offset = .5*(l-r)/(l-2*m+r)
    return rate / (i + offset)


def check(nora, old=None):
    with tempfile.TemporaryDirectory(prefix="nora-public-synth-bend-") as tmp:
        root = Path(tmp); assets = root / "assets"; outputs = root / "outputs"
        assets.mkdir(); outputs.mkdir()
        # Nora generates every sample deterministically. No audio assets or downloads.
        (assets / "Sub.nori").write_text(
            "instrument 1\nvoice sub low=24 high=96 attack_ms=15 decay_ms=1550 release_ms=100 brightness=350 variation=220 seed=89\n",
            encoding="ascii")
        header="mix 48000 72000\ninstrument lead Sub.nori\n"
        note="note lead 0 48 103 duration=67200"
        recipe=header+note+"\n"
        zero=header+note+" bend=0:0,50:0,100:0\n"
        seq="bend=0:0,35:0,55:400,100:400"
        active=header+note+" "+seq+"\n"
        _, sr, dry=render(nora,assets,outputs,recipe,"Unchanged")
        _, zr, flat=render(nora,assets,outputs,zero,"Zero")
        # This is the PCM fingerprint of the exact pre-bend production executable.
        assert sr==zr==48000 and len(dry)==72000*3 and dry==flat
        assert hashlib.sha256(dry).hexdigest()==EXPECTED_UNCHANGED_PCM
        if old is not None:
            assert render(old,assets,outputs,recipe,"Stock")[2]==dry
        _, ar, movement=render(nora,assets,outputs,active,"Moved")
        assert ar==48000 and len(movement)==len(dry) and movement!=dry
        assert movement[:3*19000]==dry[:3*19000]
        base=440*2**((48-69)/12)
        target=base*2**(400/1200)
        for at, predicted in ((.24,base),(.63,(base+target)/2),(1.03,target)):
            observed=sample_frequency(movement,ar,at,predicted)
            assert abs(1200*math.log2(observed/predicted))<7, (at, observed, predicted)
        (assets/"Gesture.norn").write_text("pattern 1 4800\nnote 0 48 103 6720 "+seq+"\n",encoding="ascii")
        pat=header+"pattern lead Gesture.norn 0 60\n"
        assert render(nora,assets,outputs,pat,"Pattern")[2]==movement
        (assets/"Phrase.nora").write_text(active,encoding="ascii")
        dense=outputs/"Dense.wav"
        subprocess.run([str(nora),"eval","Phrase.nora","--out",str(dense),"--format","pcm24","--channels","1"],
                       cwd=str(assets),check=True,capture_output=True,timeout=30)
        with wave.open(str(dense),"rb") as w:
            assert w.getframerate()==ar and w.readframes(w.getnframes())==movement
        high="mix 8000 12000\ninstrument lead Sub.nori\nnote lead 0 96 103 duration=10000"
        rpc(nora,assets,outputs,"preflight",
            {"recipe":high+" bend=0:0,35:1200,100:1200\n"},error="voice bend crosses Nyquist")
        _, rate, shifted=render(nora,assets,outputs,high+" bend=0:-1200\n","InBand")
        assert rate==8000 and any(shifted)
        if old is not None:
            assert render(nora,assets,outputs,high+"\n","HighStockNew")[2]==render(old,assets,outputs,high+"\n","HighStockOld")[2]
        print("Synth bend: unbent/flat PCM, measured pitch, reusable pattern, dense/MCP parity and 8 kHz boundaries passed.")


EXPECTED_UNCHANGED_PCM = "9e4ef81fbab4bac108cdaa9d602f5da5832a36afddfa271ab149e0cdea6672e1"
if __name__ == "__main__":
    if len(sys.argv) not in (2,3):
        raise SystemExit("usage: test_synth_bend.py NORA [NORA_WITHOUT_SYNTH_BEND]")
    check(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve() if len(sys.argv)==3 else None)
