#!/usr/bin/env python3
"""Generated send parity and custody. Set NORA and optionally NORA_SEND_BASELINE."""
import hashlib,io,json,os
from pathlib import Path
import struct,subprocess,tempfile,wave
new=Path(os.environ["NORA"]).resolve()
stock=Path(os.environ["NORA_SEND_BASELINE"]).resolve() if os.getenv("NORA_SEND_BASELINE") else None
# Independently rendered by pre-send native Nora ed99a9fa5b2475848.
GOLDEN = {'no_send': {'wave': 'ff9ae782d6731743d7c75e687ffe8c3fc67cb1ee8b8d6ebaf10b34b7bc1d776c', 'pcm': 'aec17b607a42deb3571861d9505e337b76441fc7cab74cf2cc6514fa2f29450b'}, 'flat': {'wave': '63ed16353cea6dcf2c6cc7e8ac780737ce09048f7caa48d861dd81c631384678', 'pcm': '6967ff5a1699484e231a3657bc4b98ed8ef3669be74e410dd45557c78e0e7765'}, 'explicit_curve': {'wave': '553a6ad3229e17bffdbe089d2a25655163981ff405402ff17e51c99cb84351d4', 'pcm': 'df52247fb288c3ef7799a19adcef97d619fc93831c1bbcad19ee686984a9a1c5'}}

class Pipe:
    def __init__(self,path,a,o): self.path,self.a,self.o=path,a,o;self.seq=0
    def __enter__(self):
        self.sp=subprocess.Popen([str(self.path),"mcp","--assets",str(self.a),"--outputs",str(self.o)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        self.rpc("initialize",{"protocolVersion":"2025-11-25"});return self
    def __exit__(self,*args):
        self.sp.stdin.close();assert self.sp.wait(timeout=10)==0
    def rpc(self,m,params):
        self.seq+=1
        self.sp.stdin.write(json.dumps({"jsonrpc":"2.0","id":self.seq,"method":m,"params":params},
                    separators=(",",":"))+"\n");self.sp.stdin.flush()
        res=json.loads(self.sp.stdout.readline());assert res["id"]==self.seq and "error" not in res,res
        return res["result"]
    def tool(self,tool,bad=False,**args):
        before=set(self.o.iterdir())
        r=self.rpc("tools/call",{"name":"nora_"+tool,"arguments":args})
        assert r["isError"]==bad,r
        if bad:
            assert before==set(self.o.iterdir())
            return r["content"][0]["text"]
        return r["structuredContent"]
    def eval(self,recipe):
        r=self.tool("eval",recipe=recipe,format="pcm24")
        path=self.o/r["artifact"]; b=path.read_bytes();path.unlink()
        return b
    def dense(self,recipe):
        text=self.a/"send-test.nora";text.write_text(recipe)
        wav=self.o/"send-test.wav"
        cmd=[str(self.path),"eval",text.name,"--format","pcm24","--out",str(wav)]
        x=subprocess.run(cmd,cwd=self.a,capture_output=True,text=True,timeout=30)
        assert x.returncode==0,x.stderr
        b=wav.read_bytes();wav.unlink();text.unlink()
        return b

def sha(blob):return hashlib.sha256(blob).hexdigest()

with tempfile.TemporaryDirectory(prefix="nora-send-stress-") as tmp:
    p=Path(tmp);a,o=p/"assets",p/"outputs";a.mkdir();o.mkdir()
    with wave.open(str(a/"Source.wav"),"wb") as f:
        f.setparams((2,2,48000,0,"NONE",""))
        values=[v for i in range(997) for v in (1302+i%737,-631-i%311)]
        f.writeframes(struct.pack(f"<{len(values)}h",*values))
    ref="mix 48000 19001\nbus A master\nbus B master\nbus C master\n"
    layers="layer Source.wav 3833 1000 0 0 bus=A\n"
    soil=ref+layers
    three=soil+"send A B 1000\nsend B C 1000\n"
    flat=soil+layers.replace("bus=A","bus=B")+layers.replace("bus=A","bus=C")
    direct=soil+"curve Focus 0:0 3966:0 4181:750 4543:1000 8990:1000\nsend A B 1000 curve=Focus\n"
    explicit=soil+layers.replace("bus=A","bus=B")+"effect B gain 0:0 3966:0 4181:750 4543:1000 8990:1000\n"

    def verify(label,blob):
        with wave.open(io.BytesIO(blob),"rb") as f:
            assert f.getparams()[:4]==(2,3,48000,19001)
            pcm=f.readframes(f.getnframes())
        assert {"wave":sha(blob),"pcm":sha(pcm)}==GOLDEN[label],label
    reference=None
    if stock:
        assert stock!=new and sha(stock.read_bytes())!=sha(new.read_bytes()),"baseline must be a distinct pre-send executable"
        with Pipe(stock,a,o) as older:
            reference={}
            for label,recipe in [("no_send",soil),("flat",flat),("explicit_curve",explicit)]:
                reference[label]=older.eval(recipe)
                verify(label,reference[label])

    with Pipe(new,a,o) as n:
        base=n.eval(soil);verify("no_send",base)
        assert n.eval(soil+"send A B 0\n")==base
        assert n.eval(soil+"curve Nothing 0:0 19000:0\nsend A B 1000 curve=Nothing\n")==base
        reconvergence=n.eval(three);verify("flat",reconvergence)
        assert n.dense(three)==reconvergence
        dynamic=n.eval(direct);verify("explicit_curve",dynamic)
        assert dynamic==n.dense(direct) and dynamic!=base
        if reference:
            assert (base,reconvergence,dynamic)==tuple(reference[k] for k in ("no_send","flat","explicit_curve"))
        for body,reason in (
            ("send A A 800\n","distinct"),
            ("send master B 300\n","distinct"),
            ("send A master 300\n","distinct"),
            ("send A Missing 200\n","unknown send return"),
            ("send A B 1000\nsend A B 300\n","duplicate"),
            ("send A B 1000\nsend B A 1000\n","cycle"),
            ("send A B 1000\neffect A compressor -12 2 5 110 0 key=B\n","cycle"),
            ("send A B 4001\n","0..4000"),
            ("send A B 200 curve=Missing\n","unknown send curve"),
            ("curve Invalid 0:1001\nsend A B 200 curve=Invalid\n","0..1000"),
        ):
            msg=n.tool("preflight",bad=True,recipe=soil+body)
            assert reason in msg,(body,msg)
            n.tool("eval",bad=True,recipe=soil+body)
        assert not set(o.iterdir())
        print(json.dumps({"candidate_sha256":sha(new.read_bytes()),"distinct_old_run":bool(stock),
            "passive_WAV_and_PCM_goldens_exact":True,"whole_dense_and_stream_equal":True,
            "ten_invalid_cases_error_before_publish":True,"zero_bypass_exact":True},indent=2))
