#!/usr/bin/env python3
"""NORA=/absolute/path/to/nora python3 tools/test_presets.py"""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

BIN = str(Path(os.environ["NORA"]).resolve())
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run():
    with tempfile.TemporaryDirectory(prefix="nora-presets-") as tmp:
        root = Path(tmp)
        assets, out = root / "assets", root / "out"
        assets.mkdir()
        out.mkdir()
        for file in ("Dockside.nore", "Brass.nore"):
            shutil.copyfile(EXAMPLES / file, assets / file)
        for name, count in (("tone.wav", 12000), ("ir.wav", 8)):
            with wave.open(str(assets / name), "wb") as wav:
                wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                wav.writeframes(b"".join(struct.pack("<h", i * 503 % 24500 - 12250) for i in range(count)))
        header = "mix 48000 12000\nlayer tone.wav 0 800 0 0\n"
        rack = "effect master preset Dockside.nore\n"
        inline = ("effect master highpass 22 .707\neffect master compressor -9 1.7 400 2600 .35\n"
                  "effect master limiter -1.6 2304\n")

        def cli(*argv, bad=False):
            result = subprocess.run([BIN, *argv], capture_output=True, cwd=assets, timeout=8)
            assert bool(result.returncode) == bad and b"panic" not in result.stderr.lower(), result
            return None if bad else json.loads(result.stdout)

        def render(recipe, bad=False):
            (assets / "song.nora").write_text(recipe)
            target = assets / "take.wav"
            if target.exists():
                target.unlink()
            cli("eval", "song.nora", "--out", target.name, bad=bad)
            assert target.exists() != bad
            if not bad:
                return target.read_bytes()

        assert render(header + inline) == render(header + rack) != render(header)
        with subprocess.Popen([BIN, "mcp", "--assets", str(assets), "--outputs", str(out)],
                              cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            def rpc(method, params):
                proc.stdin.write(json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)) + "\n")
                proc.stdin.flush()
                response = json.loads(proc.stdout.readline())
                assert "error" not in response, response
                return response["result"]

            def call(name, bad=False, **args):
                prior = set(out.iterdir()) if bad else None
                result = rpc("tools/call", dict(name="nora_" + name, arguments=args))
                assert result["isError"] == bad, (name, result)
                if bad:
                    assert set(out.iterdir()) == prior
                return result.get("structuredContent")

            rpc("initialize", {"protocolVersion":"2025-11-25"})
            first = call("assets", kind="effect", limit=1)
            assert first == {"assets":["Brass.nore"], "next_after":"Brass.nore"}
            assert call("assets", kind="effect", after=first["next_after"])["assets"] == ["Dockside.nore"]
            assert "Brass.nore" not in call("assets")["assets"]
            call("assets", bad=True, kind="effect", after="tone.wav")
            info = call("inspect", asset="Brass.nore")
            assert info == cli("inspect", "Brass.nore")
            assert info["effect"] == 1 and info["stages"] == ["highpass", "eq", "eq", "gain"]
            assert info["macros"][0] == {"name":"edge","default":1.5,"min":-4,"max":4}
            split = ("mix 48000 12000\nbus A master\nbus B master\nlayer tone.wav 0 600 -500 0 bus=A\n"
                     "layer tone.wav 0 400 500 0 bus=B\neffect A gain 0:750\n")
            repeated = split + "effect A preset Brass.nore edge=-1 trim=800\neffect B preset Brass.nore\n" + rack
            manual = split
            for bus, edge, trim in (("A", -1, 800), ("B", 1.5, 950)):
                for stage in ("highpass 60 .707", f"eq 1700 0.92 {edge}", f"eq 4200 1.5 {edge}", f"gain 0:{trim}"):
                    manual += f"effect {bus} {stage}\n"
            manual += inline
            expected = render(manual)
            assert render(repeated) == expected
            assert call("preflight", recipe=manual) == call("preflight", recipe=repeated)
            takes = call("batch", recipes=[repeated, manual])["takes"]
            assert [(out / t["artifact"]).read_bytes() for t in takes] == [expected, expected]
            sweep = call("sweep", recipe=repeated, vary=[{"bus":"A", "effect":1, "field":"frequency_hz"}],
                         variants=[[60], [800]])["takes"]
            assert [(out / t["artifact"]).read_bytes() for t in sweep] == [
                expected, render(manual.replace("effect A highpass 60", "effect A highpass 800"))]

            path = assets / "Test.nore"
            use = "effect master preset Test.nore\n"
            path.write_text("effect 1\nmacro wet .25 0 1\nmacro len 5 1 8\nreverb ir.wav 1 $wet out=$len\n"
                            "gain_curve fade\ncompressor -20 2 0 20 1 key=Kick\n")
            assert call("inspect", asset=path.name)["sources"] == ["ir.wav"]
            side = header + "curve fade 0:1000 11999:900\nbus Kick master\nlayer tone.wav 0 250 0 0 bus=Kick\n"
            exp = side + "effect master reverb ir.wav 1 .25 out=5\neffect master gain_curve fade\n" + \
                "effect master compressor -20 2 0 20 1 key=Kick\n"
            assert render(side + use) == render(exp)
            assert (out / call("eval", recipe=side + use)["artifact"]).read_bytes() == render(exp)
            call("eval", bad=True, recipe=header + use)
            path.write_text("effect 1\nlowpass 1200 .707\n")
            assert (out / call("eval", recipe=header + use)["artifact"]).read_bytes() == render(
                header + "effect master lowpass 1200 .707\n")
            for bad in ("preset", "preset ../Test.nore", "preset Test.nore bad=1",
                        "preset Dockside.nore threshold=NaN", "preset Dockside.nore ceiling=-8",
                        "preset Dockside.nore ceiling=-2 ceiling=-1", "preset Brass.nore trim=700.5"):
                call("eval", bad=True, recipe=header + "effect master " + bad)
            call("eval", bad=True, recipe=header + rack * 6)
            call("eval", bad=True, recipe=header.replace("48000", "8000") + "effect master preset Brass.nore")
            for bad in ("", "effect 2\n", "effect 1\n", "effect 1\npreset Test.nore", "effect 1\nbus A master",
                        "effect 1\nreverb ../room.wav 1 1", "effect 1\ngain 0:$missing",
                        "effect 1\nmacro x 1 2 3\ngain 0:$x", "effect 1\ngain 0:5\nmacro x 1 0 2",
                        "effect 1\nmacro x 0 0 1\nmacro x 0 0 1\ngain 0:$x", "effect 1\ngain 0:4001",
                        "effect 1\nmacro x 1 0 2\nreverb $x 1 0", "effect 1\nmacro x 1 0 2\ngain 0:1",
                        "effect 1\ngain 0:10 0:100", "effect 1\n" + "gain 0:2\n" * 17, "#" * 32769):
                path.write_text(bad)
                call("inspect", bad=True, asset=path.name)
                call("eval", bad=True, recipe=header + use)
                render(header + use, bad=True)
            path.unlink()
            path.symlink_to(assets / "Brass.nore")
            assert path.name not in call("assets", kind="effect")["assets"]
            call("inspect", bad=True, asset=path.name)
            render(header + use, bad=True)
            path.unlink()
            os.mkfifo(str(path))
            render(header + use, bad=True)
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
        print("presets: CLI/MCP equivalence, shared controls, sweep, IR/curves/key, bounds and scoped files OK")


if __name__ == "__main__":
    run()
