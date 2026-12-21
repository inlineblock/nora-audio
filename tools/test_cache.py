#!/usr/bin/env python3
"""NORA=/path/to/nora python3 tools/test_cache.py [--bench]"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import statistics
import struct
import subprocess
import tempfile
import time
import wave


def write_asset(path, frames, amplitude):
    with wave.open(str(path), "wb") as clip:
        clip.setparams((2, 2, 48000, frames, "NONE", "uncompressed"))
        clip.writeframes(struct.pack("<2h", amplitude, -amplitude) * frames)


class Server:
    """Multiple requests in one process so stale state cannot hide behind restarts."""

    def __init__(self, assets, outputs):
        self.outputs = outputs
        self.serial = 0
        self.process = subprocess.Popen(
            [os.environ["NORA"], "mcp", "--assets", str(assets), "--outputs", str(outputs)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.send("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                 "clientInfo": {"name": "cache-test", "version": "1"}})

    def send(self, method, params):
        self.serial += 1
        request = {"jsonrpc": "2.0", "id": self.serial, "method": method, "params": params}
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        assert select.select([self.process.stdout], [], [], 15)[0], "server timed out"
        response = json.loads(self.process.stdout.readline())
        assert response["id"] == self.serial, response
        return response["result"]

    def render(self, recipe, error=None):
        before = set(self.outputs.iterdir())
        start = time.perf_counter_ns()
        result = self.send("tools/call", {"name": "nora_eval", "arguments": {"recipe": recipe}})
        elapsed_ms = (time.perf_counter_ns() - start) / 1e6
        if error:
            assert result["isError"] and error in result["content"][0]["text"], result
            assert set(self.outputs.iterdir()) == before, "failed job left output"
            return
        assert not result["isError"], result
        receipt = result["structuredContent"]
        output = self.outputs / receipt["artifact"]
        body = output.read_bytes()
        output.unlink()
        return body, receipt["statistics"], elapsed_ms

    def close(self):
        self.process.stdin.close()
        try:
            assert self.process.wait(timeout=10) == 0
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise


def recipe(names, frames, rate=48000, options=""):
    layers = "".join(f"layer {name} 0 1000 0 0{options}\n" for name in names)
    return f"mix {rate} {frames}\n" + layers


def verify(server, assets):
    # Five references to a 60-second stereo asset used to exceed 48 MiB.
    frames = 60 * 48000
    source = assets / "field.wav"
    write_asset(source, frames, 313)
    repeated = recipe([source.name] * 5, frames)
    raw, stats, _ = server.render(repeated)
    assert stats["peak_pcm"] == 1565 and stats["frames"] == frames
    assert len(raw) == 44 + frames * 4
    assert raw[44:48] == raw[-4:] == struct.pack("<2h", 1565, -1565)

    # Streaming pays for each read without caching a whole 11.52 MB asset.
    # Five aliases no longer need space for five decoded recordings.
    aliases = [f"alias{i}.wav" for i in range(5)]
    for name in aliases:
        os.link(source, assets / name)
    assert server.render(recipe(aliases, frames))[0] == raw
    assert server.render(recipe([source.name] * 22, frames))[1]["peak_pcm"] == 22 * 313
    server.render(recipe([source.name] * 200, frames), "input window budget")
    server.render(recipe([source.name] * 40, frames // 2, rate=24000, options=" resample"),
                  "weighted processing budget")

    # The session ends after each request: no stale hits across edits or symlinks.
    short = recipe([source.name] * 3, 2, options=" in=20 out=22")
    assert server.render(short)[1]["peak_pcm"] == 939
    source.unlink()
    write_asset(source, frames, 111)
    assert server.render(short)[1]["peak_pcm"] == 333
    source.unlink()
    source.symlink_to(assets / aliases[0])
    server.render(short, "regular file")
    source.unlink()
    server.render(short, "cannot read asset")
    print("Nora: repeated-source reuse, IO and DSP limits, replacement and symlink checks passed")


def benchmark(server, assets):
    # Distinct names require independent descriptors; repeated references
    # share one opened descriptor. PCM for this large asset stays windowed.
    frames = 10 * 48000
    names = [f"bench{i}.wav" for i in range(16)]
    write_asset(assets / names[0], frames, 281)
    for name in names[1:]:
        os.link(assets / names[0], assets / name)
    jobs = {"distinct": recipe(names, frames), "repeated": recipe([names[0]] * 16, frames)}
    timings = {case: [] for case in jobs}
    reference = None
    for trial in range(21):
        for case in (jobs if trial % 2 == 0 else reversed(jobs)):
            raw, stats, elapsed = server.render(jobs[case])
            result = (hashlib.sha256(raw).hexdigest(), stats)
            if reference is None:
                reference = result
            assert reference == result and stats["peak_pcm"] == 4496
            if trial:
                timings[case].append(elapsed)
    print("identical output SHA-256:", reference[0])
    for case, samples in timings.items():
        print(f"{case}: n={len(samples)}, median={statistics.median(samples):.2f} ms, "
              f"p95={sorted(samples)[18]:.2f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-cache-test-") as temp:
        assets, outputs = Path(temp) / "input", Path(temp) / "output"
        assets.mkdir()
        outputs.mkdir()
        server = Server(assets, outputs)
        try:
            verify(server, assets)
            if args.bench:
                benchmark(server, assets)
        finally:
            server.close()


if __name__ == "__main__":
    main()
