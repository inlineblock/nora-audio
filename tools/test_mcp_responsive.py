#!/usr/bin/env python3
"""Acceptance fixture for the *proposed* Nora cancellation contract.

NORA=path/to/nora python3 test_mcp_responsive.py
Expected to fail on 0.1.0. This never changes a project or needs network access.
Run on a normal build with at most 8 render workers and queue capacity >= 12.
"""
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import time
import wave

BINARY = str(Path(os.environ["NORA"]).resolve())
LARGE = ("mix 48000 480000\n"
         "effect master highpass 22 .707\n"
         "effect master compressor -9 1.7 400 2600 .35\n"
         "effect master limiter -1.6 2304\n" + "layer loop.wav 0 20 0 0\n" * 40)
SMALL = "mix 48000 1200\nlayer loop.wav 0 500 0 0 out=1200\n"
INIT = dict(method="initialize", id=0, params=dict(
    protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name="nora-cancel", version="1")))
READY = dict(method="notifications/initialized")


def tool(identifier, name, **args):
    return dict(id=identifier, method="tools/call", params=dict(name="nora_" + name, arguments=args))


def render(identifier, alias, recipe=LARGE):
    return tool(identifier, "eval", recipe=recipe, output=alias)


def cancel(identifier):
    return dict(method="notifications/cancelled", params=dict(requestId=identifier, reason="test"))


def encode(*rows):
    return b"".join((json.dumps(dict(r, jsonrpc="2.0"), separators=(",", ":")) + "\n").encode() for r in rows)


def read_reply(proc):
    with selectors.DefaultSelector() as poll:
        poll.register(proc.stdout, selectors.EVENT_READ)
        if not poll.select(timeout=10):
            raise TimeoutError("no MCP reply")
    return proc.stdout.readline()


def transaction(directory, rows, delayed=(), barrier=None, after_stage=False):
    output = directory / "outputs"
    output.mkdir()
    # These are not files owned by this request. Never sweep guessed paths.
    protected = [output / name for name in ("keep.wav", ".nora-00000000000000000000000000000000.tmp")]
    for path in protected:
        path.write_bytes(b"untouched")
    with subprocess.Popen([BINARY, "mcp", "--assets", str(directory / "assets"), "--outputs", str(output)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0) as proc:
        try:
            proc.stdin.write(encode(INIT))
            earlier = [read_reply(proc)]
            start = time.monotonic()
            if delayed:
                proc.stdin.write(encode(READY, *rows))
                if barrier is not None:
                    # Guarantee this cancellation is late, even on a heavily loaded machine.
                    for _ in rows:
                        earlier.append(read_reply(proc))
                        if json.loads(earlier[-1])["id"] == barrier:
                            break
                    else:
                        raise AssertionError("missing barrier response")
                elif after_stage:
                    deadline = time.monotonic() + 5
                    while True:
                        ours = set(output.glob(".nora-*.tmp")) - set(protected)
                        if ours:
                            assert not list(output.glob("nora-render-*.wav")), "published before request commit"
                            break
                        if time.monotonic() > deadline:
                            raise AssertionError("could not observe first staged take")
                        time.sleep(0.001)
                else:
                    time.sleep(0.010)  # Intended to overlap the first 19.2 million layer visits.
                remaining = encode(*delayed)
            else:
                remaining = encode(READY, *rows)
            out, err = proc.communicate(remaining, timeout=30)
            out = b"".join(earlier) + out
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
        assert proc.returncode == 0, (proc.returncode, err)
    replies = {}
    for line in out.splitlines():
        reply = json.loads(line)
        assert reply["jsonrpc"] == "2.0"
        assert reply["id"] not in replies, "duplicate reply or reply to notification"
        replies[reply["id"]] = reply
    assert replies[0]["result"]["protocolVersion"] == "2025-11-25"
    assert all(path.read_bytes() == b"untouched" for path in protected)
    files = [p for p in output.iterdir() if p not in protected]
    return replies, files, round((time.monotonic() - start) * 1000, 2)


def success(replies, identifier):
    reply = replies[identifier]
    assert not reply["result"]["isError"], reply
    return reply["result"]["structuredContent"]


def verify_wavs(files, surviving):
    # Every surviving named render must have exactly one hard-linked immutable artifact.
    assert len(files) == 2 * len(surviving), [p.name for p in files]
    assert len({p.stat().st_ino for p in files}) == len(surviving)
    for name, frames in surviving.items():
        path = next(p for p in files if p.name == name)
        assert path.stat().st_nlink == 2
        with wave.open(str(path), "rb") as wav:
            assert wav.getparams()[:4] == (2, 2, 48000, frames)
            assert len(wav.readframes(frames)) == frames * 4
    return {name: hashlib.sha256(next(p for p in files if p.name == name).read_bytes()).hexdigest()
            for name in surviving}


def run(case):
    with tempfile.TemporaryDirectory(prefix="nora-cancel-") as temp:
        root = Path(temp)
        (root / "assets").mkdir()
        with wave.open(str(root / "assets" / "loop.wav"), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x08\x00\xf8" * 240000)
        inspect = tool(21, "inspect", asset="loop.wav")
        preflight = tool(22, "preflight", recipe=SMALL)
        survivor = render(7, "valid.wav", SMALL)
        if case == "control":
            replies, files, elapsed = transaction(root, [render(5, "full.wav"), inspect, preflight])
            assert set(replies) == {0, 5, 21, 22}
            success(replies, 5)
            success(replies, 21)
            assert success(replies, 22)["ok"]
            verify_wavs(files, {"full.wav": 480000})
            print("control reply order", list(replies), "elapsed ms", elapsed)
            assert list(replies)[-1] == 5, "inspect and preflight must bypass a long render"
            return
        if case == "typed":
            # Unknown cancellation does not poison a future ID. A late cancel cannot undo an alias.
            rows = [cancel(7), survivor, cancel("7"), cancel(-1), inspect]
            replies, files, elapsed = transaction(root, rows, [cancel(7), cancel(7), preflight], barrier=7)
            assert set(replies) == {0, 7, 21, 22}
            success(replies, 7)
            success(replies, 21)
            assert success(replies, 22)["ok"]
            return verify_wavs(files, {"valid.wav": 1200})["valid.wav"]
        if case == "alias":
            replies, files, elapsed = transaction(root, [
                render(9, "same.wav"), render(10, "same.wav", SMALL),
                tool(11, "output_status"),
            ])
            first = success(replies, 9)
            assert replies[10]["result"]["isError"]
            assert "cannot create fresh output" in str(replies[10])
            assert list(replies)[-1] == 11
            success(replies, 11)
            verify_wavs(files, {"same.wav": 480000})
            assert first["artifact"] == "same.wav"
            return
        if case == "backpressure":
            pending = list(range(100, 150))
            rows = [render(i, f"drop-{i}.wav") for i in pending]
            rows += [cancel(i) for i in reversed(pending)]
            rows += [survivor, inspect, preflight, dict(method="ping", id=23)]
            replies, files, elapsed = transaction(root, rows)
            rejected = [reply for i, reply in replies.items() if i in pending]
            assert rejected and all(r.get("error", {}).get("code") == -32000 for r in rejected)
            assert set(replies) - set(pending) == {0, 7, 21, 22, 23}
            success(replies, 7)
            success(replies, 21)
            assert success(replies, 22)["ok"]
            assert replies[23]["result"] == {}
            verify_wavs(files, {"valid.wav": 1200})
            return
        if case == "queue":
            canceled = ["7", "8", "9", "10", "11", "12", "13", "14", "15", "16"]
            rows = [render(i, "drop-" + i + ".wav") for i in canceled]
            rows += [cancel(i) for i in reversed(canceled)] + [cancel("7"), cancel(-1), survivor, inspect]
            delayed = []
        else:
            canceled = ["7"]
            if case == "running":
                first = render("7", "drop.wav")
            elif case == "batch":
                first = tool("7", "batch", recipes=[LARGE, LARGE, LARGE])
            elif case in ("sweep", "after_stage"):
                first = tool("7", "sweep", recipe=LARGE, vary=[dict(layer=0, field="gain_milli")],
                             variants=[[19], [20], [21]])
            rows = [first, inspect]
            delayed = [cancel("7"), cancel("7"), survivor, preflight]
        replies, files, elapsed = transaction(root, rows, delayed, after_stage=(case == "after_stage"))
        print(case, "reply order", list(replies), "new files", len(files), "elapsed ms", elapsed)
        assert set(replies) - set(canceled) == {0, 7, 21, *([22] if delayed else [])}
        for identifier in canceled:
            # A notification gets no reply. A canceled call may be silent or return one cancellation error.
            reply = replies.get(identifier)
            if reply is not None:
                assert ("error" in reply or reply.get("result", {}).get("isError")) and "cancel" in str(reply).lower(), (
                    "canceled request completed or failed for an unrelated reason", identifier, str(reply)[:160])
        success(replies, 7)
        success(replies, 21)
        if delayed:
            assert success(replies, 22)["ok"]
        return verify_wavs(files, {"valid.wav": 1200})["valid.wav"]


if __name__ == "__main__":
    reference = run("typed")
    failures = {}
    for case in ("control", "running", "queue", "batch", "sweep", "after_stage", "alias", "backpressure"):
        try:
            digest = run(case)
            assert case in ("control", "alias", "backpressure") or digest == reference
        except AssertionError as exc:
            failures[case] = str(exc)
    if failures:
        raise SystemExit(json.dumps(failures, indent=2))
    print("PASS: metadata, typed cancellation, staging isolation, PCM parity and EOF drain")
