#!/usr/bin/env python3
"""Black-box score clock tests and optional matched-process benchmark.

NORA=/absolute/nora NORA_BASE=/absolute/baseline python3 tools/test_score.py
Add --bench for measured CLI/MCP timings; --tokens uses cached tiktoken o200k_base.
"""
import argparse
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import wave

from make_public_fixtures import KICK, RIGHTS, SNARE, TONE, patterns, rights_rows, score_files, score_text

PATTERN_TEXT = patterns()
NORA = str(Path(os.environ["NORA"]).resolve())
BASE = os.environ.get("NORA_BASE")
if BASE:
    BASE = str(Path(BASE).resolve())
SOURCE = score_text()
RATE = 48000
PPQ = 480
# Independent exact arithmetic in the oracle. No float or per-note rounding.
MAP = [(0, 625000), (6500, 521831), (10417, 658436)]


def frame(tick, rate=RATE, ppq=PPQ, tempo=MAP):
    ticks_micros = sum(max(0, min(end, tick) - start) * micros
                       for (start, micros), end in zip(tempo, [t for t, _ in tempo[1:]] + [tick]))
    return math.floor(Fraction(ticks_micros * rate, ppq * 1000000) + Fraction(1, 2))


def inline():
    events = []
    rows = []
    names = []
    assert round(Fraction(60_000_000_000, 91_125)) == MAP[2][1]
    for line in SOURCE.splitlines():
        words = line.split()
        if not words or words[0].startswith("#") or words[0] in ("clock", "tempo"):
            continue
        if words[0] == "pattern":
            _, alias, filename, start, *opts = words
            names.append(filename)
            contents = [l.split() for l in PATTERN_TEXT[filename].splitlines()
                        if l and not l.startswith("#")]
            resolution = int(contents[0][2])
            for _, offset, key, velocity, duration in contents[1:]:
                origin = int(start[5:]) + Fraction(int(offset) * PPQ, resolution)
                when = frame(origin)
                end = frame(origin + Fraction(int(duration) * PPQ, resolution))
                events.append((when, " ".join(["note", alias, str(when), key, velocity,
                                               f"duration={max(1, end-when)}", *opts])))
        elif words[0] == "cue":
            rows.append(f"cue {words[1]} {frame(int(words[2][5:]))}")
        else:
            rows.append(line)
    rows.extend(line for _, line in sorted(events, key=lambda pair: pair[0]))
    assert len(events) == 161
    return "\n".join(rows) + "\n", set(names)


INLINE, NAMES = inline()
PATTERNS = [PATTERN_TEXT[name] for name in sorted(NAMES)]


def files(root):
    score_files(root)
    (root / "Expanded.nora").write_text(INLINE)


def query(i, tool, args):
    return json.dumps({"jsonrpc":"2.0","id":i,"method":"tools/call",
                       "params":{"name":"nora_"+tool,"arguments":args}}, separators=(",", ":"))+"\n"


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class Mcp:
    def __init__(self, exe, root, out, writable=False):
        self.proc = subprocess.Popen(
            [exe, "mcp", "--assets", root, "--outputs", out, *(["--writable-assets"] if writable else [])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.i = 1
        self.send('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}\n')

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
        self.proc.stdout.close()
        assert not self.proc.returncode

    def send(self, request):
        self.proc.stdin.write(request)
        self.proc.stdin.flush()
        data = self.proc.stdout.readline()
        reply = json.loads(data)
        assert reply.get("result") is not None, reply
        return reply["result"], len(data.encode())

    def get(self, tool, args, error=False):
        self.i += 1
        reply, nbytes = self.send(query(self.i, tool, args))
        assert bool(reply.get("isError")) == error, reply
        return reply["structuredContent"], nbytes


def render(exe, root, recipe, wav):
    return subprocess.check_output([exe, "eval", recipe, "--out", wav], cwd=root, text=True)


def verify(root, out):
    # No behavior change in the inline workflow; existing Linux ELF can verify it.
    ref = out / "baseline.wav"
    render(BASE or NORA, root, "Expanded.nora", ref)
    expected = digest(ref)
    candidate = out / "timeline.wav"
    render(NORA, root, "Clock-Study.nora", candidate)
    assert digest(candidate) == expected
    with wave.open(str(candidate)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getnframes()) == (RATE, 2, 888000)

    head = "mix 48000 888000\ninstrument d Kit.nori\n"
    clock = "clock 480\ntempo 0 96\n"
    hit = "pattern d Steps.norn tick=12\n"
    cases = [
        (head+hit, "tick timing needs"), (head+"clock 480\n", "clock needs tempo"),
        (head+"clock 480\ntempo 1 96\n", "at tick 0"),
        (head+clock+"tempo 0 130\n", "increasing ticks"),
        (head+clock+"tempo 20 400.01\n", "20..400"),
        (head+clock+"tempo 1 149999us\n", "20..400"),
        (head+clock+"tempo 1 96.\n", "20..400"),
        (head+clock+"tempo 1 91.1234\n", "20..400"),
        (head+clock+"tempo 100000001 400\n", "ticks must"),
        (head+clock+hit+"tempo 20 130\n", "full tempo map"),
        (head+clock+"cue Ready tick=0\ntempo 20 130\n", "full tempo map"),
        (head+clock+"cue Ready tick=100000000\n", "outside mix"),
        (head+clock+"pattern d Steps.norn tick=100000000\n", "outside mix"),
        (head+clock+"pattern z Steps.norn tick=0\n", "define an instrument"),
        (head+clock+"pattern d Steps.norn tick=0 bus=missing\n", "unknown note bus"),
        (head+clock+hit+"note d 0 36 100\n", "one timing mode"),
        (head+clock+"note d 0 36 100\n"+hit, "one timing mode"),
        (head+clock+"pattern d Missing.norn tick=0\n", "missing library resource"),
        (head+clock+f"layer {KICK} 0 950 0 0 out=1 plays=16380 resample\n"+hit, "remaining event budget"),
        (head+clock+"".join(f"tempo {i} 96\n" for i in range(1, 129)), "maximum 128"),
        (head+clock+f"layer {KICK} 0 900 0 0 resample\n"+hit
          +f"layer {SNARE} 1200 900 0 0 resample xfade=128\n", "not a note"),
    ]
    with Mcp(NORA, root, out, writable=True) as client:
        valid, _ = client.get("preflight", {"recipe": SOURCE})
        assert valid["ok"], valid
        for text, fragment in cases:
            diagnostic, _ = client.get("preflight", {"recipe":text}, error=True)
            assert not diagnostic["ok"] and fragment in json.dumps(diagnostic), (fragment, diagnostic)
        result, _ = client.get("eval", {"recipe":SOURCE})
        assert digest(out / result["artifact"]) == expected
        assert result["statistics"]["clipped_samples"] == 0
        # Change the tempo only; the mark and note gates must actually move.
        changed, _ = client.get("eval", {"recipe":SOURCE.replace("tempo 6500 521831us", "tempo 6500 112")})
        assert digest(out / changed["artifact"]) != expected
        # Negative and ceiling bounds on parsing do not change after an invalid job.
        assert client.get("preflight", {"recipe":SOURCE})[0]["ok"]

        pack_name = "Clock-Study.norp"
        pack_text = manifest()
        for action, fields in [("create", {"text":pack_text}), ("export", {})]:
            client.get("library", {"action":action,"name":pack_name,**fields})
    receive = root.parent / "receive"
    receive.mkdir()
    shutil.copyfile(out / pack_name, receive / pack_name)
    with Mcp(NORA, receive, out, writable=True) as client:
        result, _ = client.get("library", {"action":"import", "name":pack_name})
    restored = receive / result["directory"]
    render(NORA, restored, "Clock-Study.nora", out / "restored.wav")
    assert digest(out / "restored.wav") == expected
    assert (restored / "PACK.txt").read_text() == pack_text
    return {"source_events":161,"end_cue_frame":frame(28*PPQ),"sha256":expected,
            "mcp_diagnostics":len(cases),"pack_roundtrip":True}


def manifest():
    return "\n".join(["pack 1 Clock-Study 1.0.0", "instrument Kit.nori", "instrument Tone.nori",
                      "song Clock-Study.nora", *(f"pattern {n}" for n in sorted(NAMES)), *rights_rows(),
                      f"sample {TONE} {RIGHTS}"])+"\n"


def summary(data):
    ordered = sorted(data)
    return {"p50":round(statistics.median(ordered),3),"p95":round(ordered[math.ceil(.95*len(data))-1],3)}


def timing(root, out, n):
    # Exact matching musical event lists; fresh process includes WAV write; warm
    # MCP preflight does not mix. Tokens are measured separately, not guessed.
    results = {"n":n,"os":platform.platform(),"arch":platform.machine(),
               "compiler_binary_sha256":digest(Path(NORA))}
    for mode, name, recipe in [("expanded", "Expanded.nora", INLINE), ("score", "Clock-Study.nora", SOURCE)]:
        rows = {key:[] for key in ["cli_render_ms","cli_render_peak_rss_bytes","mcp_preflight_ms","mcp_reply_bytes"]}
        with Mcp(NORA, root, out) as client:
            for _ in range(n):
                mark = time.perf_counter_ns()
                p = subprocess.Popen([NORA,"eval",name,"--out",out/"timetable.wav"], cwd=root,stdout=subprocess.DEVNULL)
                _, status, usage = os.wait4(p.pid,0)
                p.returncode = os.waitstatus_to_exitcode(status)
                assert not p.returncode
                rows["cli_render_ms"].append((time.perf_counter_ns()-mark)/1e6)
                rows["cli_render_peak_rss_bytes"].append(usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024))
                (out / "timetable.wav").unlink()
                mark = time.perf_counter_ns()
                pf, nbytes = client.get("preflight", {"recipe":recipe})
                rows["mcp_preflight_ms"].append((time.perf_counter_ns()-mark)/1e6)
                rows["mcp_reply_bytes"].append(nbytes)
                assert pf["ok"]
        results[mode] = {key:summary(data) for key,data in rows.items()}
    return results


def tokens():
    import tiktoken
    encoding = tiktoken.get_encoding("o200k_base")
    lines = {"score_text":SOURCE,"expanded_text":INLINE,"shared_pattern_files":"".join(PATTERNS),
             "score_eval_rpc":query(1,"eval",{"recipe":SOURCE}),
             "expanded_eval_rpc":query(1,"eval",{"recipe":INLINE})}
    return {k:{"bytes":len(s.encode()),"tokens":len(encoding.encode_ordinary(s))} for k,s in lines.items()}


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--bench",type=int)
    cli.add_argument("--tokens",action="store_true")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-score-test-") as folder:
        root = Path(folder) / "assets"
        out = Path(folder) / "out"
        root.mkdir()
        out.mkdir()
        files(root)
        data = verify(root, out)
        if args.bench:
            data["timing"] = timing(root, out, args.bench)
        if args.tokens:
            data["authoring"] = tokens()
        print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
