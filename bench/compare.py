#!/usr/bin/env python3
"""Bounded, reproducible Nora/FFmpeg/SoX audio and agent-workflow benchmarks."""
import argparse
import base64
import io
import re
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import select
import shlex
import shutil
from statistics import median
import struct
import subprocess
import sys
import tempfile
import time
import wave

RATE = 48_000
TOOLS = ("ffmpeg", "sox")
FFMPEG_SRC = {
    "soxr": f"aresample={RATE}:resampler=soxr:precision=28:dither_method=none",
    "swr": f"aresample={RATE}:resampler=swr:filter_size=96:phase_shift=10:cutoff=0.94:dither_method=none",
}


def wav_write(path, rate, samples):
    with wave.open(str(path), "wb") as dst:
        dst.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        dst.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def wav_read(path):
    with wave.open(str(path), "rb") as src:
        if src.getnchannels() != 2 or src.getsampwidth() != 2:
            raise ValueError(f"{path.name}: not stereo PCM16")
        rate = src.getframerate()
        data = src.readframes(src.getnframes())
    return rate, struct.unpack(f"<{len(data)//2}h", data), hashlib.sha256(data).hexdigest()


def stats_for(wav, case, expected):
    rate, samples, digest = wav_read(wav)
    want = case["frames"]
    result = {"pcm_sha256": digest, "wav_bytes": wav.stat().st_size,
              "frames": len(samples)//2, "rate": rate, "quality_pass": False}
    if rate != RATE or len(samples) != 2 * want:
        return result
    if expected is not None:
        error = [v - e for v, e in zip(samples, expected)]
        result["max_abs_error_pcm"] = max(map(abs, error))
        result["rms_error_pcm"] = math.sqrt(sum(v*v for v in error)/len(error))
        result["quality_pass"] = result["max_abs_error_pcm"] <= 1
    else:
        # 1 kHz passband left, 33 kHz stopband right; ignore FIR boundary transients.
        interior = samples[1600:-1600]
        a = 12_000 / math.sqrt(2)
        db = [20 * math.log10(max(1e-9, math.sqrt(sum(x*x for x in interior[i::2]) /
                                                 (len(interior)//2))) / a) for i in (0, 1)]
        result.update(passband_db=db[0], alias_db=db[1], quality_pass=abs(db[0]) < .1 and db[1] < -60)
    return result


RSS_LAUNCHER = None


def build_rss_launcher(directory):
    source = Path(__file__).resolve().with_name("rss_exec.c")
    launcher = directory / "rss-exec"
    compiler = shlex.split(os.environ.get("CC", "cc"))
    try:
        subprocess.run([*compiler, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        str(source), "-o", str(launcher)], check=True)
    except (OSError, subprocess.CalledProcessError) as reason:
        raise RuntimeError("Linux RSS measurement requires a working C compiler (set CC)") from reason
    return launcher


def start_measured(argv, receipt, **kwargs):
    if RSS_LAUNCHER is None:
        return subprocess.Popen(argv, **kwargs)
    fd = receipt.fileno()
    return subprocess.Popen([str(RSS_LAUNCHER), str(fd), *argv], pass_fds=(fd,), **kwargs)


def finish_measured(process, receipt, options=0):
    pid, status, usage = os.wait4(process.pid, options)
    if not pid:
        return None
    process.returncode = os.waitstatus_to_exitcode(status)
    if RSS_LAUNCHER is not None:
        receipt.seek(0)
        value = receipt.read(64).strip()
        if not value.isdigit():
            raise RuntimeError("Linux benchmark launcher did not report child RSS")
        return int(value)
    return usage.ru_maxrss / 1024 if sys.platform == "darwin" else usage.ru_maxrss


def exec_one(argv, cwd):
    # The receipt is separate from stdout/stderr, including tool error output.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as receipt:
        start = time.perf_counter()
        with start_measured(argv, receipt, cwd=cwd, stdout=out, stderr=err,
                            env=dict(os.environ, LC_ALL="C")) as process:
            peak_kib = finish_measured(process, receipt)
        elapsed = time.perf_counter() - start
        out.seek(0)
        err.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
        if process.returncode:
            raise RuntimeError(f"{shlex.join(argv)} failed: {stderr[-3000:]}")
    return elapsed * 1000, peak_kib, stdout, stderr


def measure_text(s):
    result = {"utf8_bytes": len(s.encode()), "characters": len(s)}
    if ENCODER is not None:
        result["tokens"] = len(ENCODER.encode_ordinary(s))
        result["encoding"] = ENCODER.name
    return result


def fixture(directory, seconds, recording):
    count = seconds * RATE
    if recording:
        with wave.open(str(recording), "rb") as src:
            if (src.getframerate(), src.getnchannels(), src.getsampwidth()) != (RATE, 2, 2):
                raise ValueError("real recording must be stereo 48 kHz PCM16 WAV")
            data = src.readframes(count)
        if len(data) != count * 4:
            raise ValueError("real recording is shorter than --seconds")
        first = list(struct.unpack(f"<{count * 2}h", data))
    else:
        first = []
        state = 1729
        for i in range(count):
            state = (1_664_525 * state + 1_013_904_223) & 0xFFFFFFFF
            # Multiples of 8 avoid quantizer tie-policy differences in exact cases.
            first.extend(((int(360 * math.sin(2*math.pi*1100*i/RATE)) + (state >> 27)) * 8,
                          (int(450 * math.sin(2*math.pi*1530*i/RATE)) - (state >> 27)) * 8))
    second = []
    for i in range(count // 2):
        env = .35 if i % 3600 < 1700 else 1.0
        second.extend((8 * int(730*env*math.sin(2*math.pi*770*i/RATE)),
                       8 * int(517*env*math.sin(2*math.pi*960*i/RATE))))
    tone = []
    for i in range(count * 2):
        tone.extend((round(12000*math.sin(2*math.pi*1000*i/(RATE*2))),
                     round(12000*math.sin(2*math.pi*33000*i/(RATE*2)))))
    for name, rate, samples in (("crowd.wav", RATE, first), ("impact.wav", RATE, second),
                                ("bands.wav", RATE*2, tone)):
        wav_write(directory / name, rate, samples)
    return {"crowd.wav": (RATE, first), "impact.wav": (RATE, second), "bands.wav": (RATE*2, tone)}


def cases_for(seconds, variants):
    total = RATE * seconds
    # Tuple: asset, destination start, source in, source out, gain quarter units, SRC.
    def case(name, layers):
        return {"name": name, "frames": total, "layers": layers}
    mix = case("mix", [("crowd.wav", 0, 0, total, 2, False),
                       ("impact.wav", 800, 0, total//2, 2, False)])
    trim = case("trim_mix", [("crowd.wav", 900, 360, total - 1400, 2, False),
                             ("impact.wav", 3000, 230, total//2 - 400, 1, False)])
    convert = case("resample_96k_to_48k", [("bands.wav", 0, 0, total*2, 4, True)])
    sweep = [case(f"variant_{i:02}", [
        ("crowd.wav", 0, 0, total, 2, False),
        ("impact.wav", 900+i*17, (i%8)*29, total//2-400, 1+i%3, False),
    ]) for i in range(variants)]
    return (mix, trim, convert), sweep


def oracle(case, sources):
    if any(layer[-1] for layer in case["layers"]):
        return None
    out = [0] * (case["frames"] * 2)
    for asset, start, first, last, gain, _ in case["layers"]:
        for i, value in enumerate(sources[asset][1][2*first:2*last]):
            out[2*start+i] += value * gain
    return [max(-32768, min(32767, (acc+2)//4 if acc >= 0 else -((-acc+2)//4))) for acc in out]


def nora_recipe(case, sources):
    lines = [f"mix {RATE} {case['frames']}"]
    for name, start, first, last, gain, src in case["layers"]:
        line = f"layer {name} {start} {gain*250} 0 0"
        if first or last != len(sources[name][1])//2:
            line += f" in={first} out={last}"
        if src:
            line += " resample"
        lines.append(line)
    return "\n".join(lines) + "\n"


def commands(engine, binary, case, sources, output, ffmpeg_src=FFMPEG_SRC["soxr"]):
    if engine.startswith("nora_"):
        script = nora_recipe(case, sources)
        return [[binary, "eval", "recipe.nora", "--out", output]], script
    if engine == "ffmpeg":
        args = [binary, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-filter_complex_threads", "1"]
        filters, inputs = [], []
        for i, (asset, start, first, last, gain, src) in enumerate(case["layers"]):
            args.extend(("-threads", "1", "-i", asset))
            f = f"[{i}:a]atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS"
            if src:
                f += "," + ffmpeg_src
            f += f",volume={gain/4}:precision=double,adelay={start}S:all=1[layer{i}]"
            filters.append(f)
            inputs.append(f"[layer{i}]")
        chain = "".join(inputs)
        if len(inputs) > 1:
            chain += f"amix=inputs={len(inputs)}:normalize=0:dropout_transition=0,"
        chain += f"apad=whole_len={case['frames']},atrim=end_sample={case['frames']}[out]"
        args += ["-filter_complex", ";".join(filters+[chain]), "-map", "[out]", "-threads",
                 "1", "-c:a", "pcm_s16le", output]
        return [args], ""
    batches, staged = [], []
    for i, (asset, start, first, last, gain, src) in enumerate(case["layers"]):
        intermediate = f"stage{i}.wav" if len(case["layers"]) > 1 else output
        count = (last-first) * RATE // sources[asset][0]
        cmd = [binary, "-D", "--single-threaded", asset, "-b",
               "32" if intermediate != output else "16", intermediate,
               "trim", f"{first}s", f"{last-first}s"]
        if src:
            cmd += ["rate", "-v", str(RATE)]
        cmd += ["vol", str(gain/4), "pad", f"{start}s", f"{case['frames']-start-count}s"]
        batches.append(cmd)
        staged.append(intermediate)
    if len(staged) > 1:
        combine = [binary, "-D", "--single-threaded", "--combine", "mix"]
        for stem in staged:
            combine += ["-v", "1.0", stem]  # Don't apply SoX's default 1/n attenuation.
        batches.append(combine + ["-b", "16", output])
    return batches, ""


def cli_trial(engine, binary, case, sources, assets, directory, defer_verify=False,
              ffmpeg_src=FFMPEG_SRC["soxr"]):
    directory.mkdir()
    for asset, *_ in case["layers"]:
        p = directory / asset
        if not p.is_symlink():
            p.symlink_to(assets / asset)
    output = "result.wav"
    commands_used, recipe = commands(engine, binary, case, sources, output, ffmpeg_src)
    if recipe:
        (directory / "recipe.nora").write_text(recipe)
    commands_summary = []
    responses, samples_ms, peak_rss = [], [], []
    for argv in commands_used:
        ms, kib, out, err = exec_one(argv, directory)
        commands_summary.append(shlex.join([Path(binary).name, *argv[1:]]))
        responses.append(out + err)
        samples_ms.append(ms)
        peak_rss.append(kib)
    timing = dict(process_total_ms=sum(samples_ms), process_starts=len(commands_used),
                  peak_single_process_rss_kib=max(peak_rss),
                  request=measure_text(recipe+"\n".join(commands_summary)),
                  response=measure_text("".join(responses)))
    if defer_verify:
        return timing
    return verify_trial(directory, case, sources, timing)


def verify_trial(directory, case, sources, timing):
    result = stats_for(directory / "result.wav", case, oracle(case, sources))
    result.update(timing)
    # Only files in this benchmark trial's fresh private directory.
    shutil.rmtree(directory)
    return result


def audio_bodies(node):
    """Find audio content blocks while leaving text/structured receipts alone."""
    if isinstance(node, list):
        for child in node:
            yield from audio_bodies(child)
    elif isinstance(node, dict):
        if node.get("type") == "audio" and isinstance(node.get("data"), str):
            yield node["data"]
        for key, child in node.items():
            if key != "data":
                yield from audio_bodies(child)


def response_cost(line, payload):
    bodies = list(audio_bodies(payload))
    data_strings = set(bodies)
    # Base64 needs no JSON escapes. Remove just the payload bytes from the
    # actual wire, retaining the exact JSON wrappers and any response text.
    text = re.sub(r'("data"\s*:\s*")([A-Za-z0-9+/=]+)(")',
                  lambda m: m[1] + ("" if m[2] in data_strings else m[2]) + m[3],
                  line.decode()) if bodies else line.decode()
    count = sum(len(body) for body in bodies)
    if len(text.encode()) + count != len(line):
        raise RuntimeError("could not isolate audio blocks from the measured MCP response")
    return {"wire_utf8_bytes": len(line), "text": measure_text(text),
            "audio_blocks": len(bodies), "audio_base64_bytes": count,
            "audio_decoded_bytes": sum(len(base64.b64decode(b, validate=True)) for b in bodies)}


def rpc_trial(binary, cases, sources, assets, directory):
    directory.mkdir()
    schema, results, comparisons = {}, [], {}
    argv = [binary, "mcp", "--assets", str(assets), "--outputs", str(directory)]
    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as receipt:
        start = time.perf_counter()
        process = start_measured(argv, receipt, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=err)
        request_id = 0
        pending = bytearray()

        def call(method, params):
            nonlocal request_id
            request_id += 1
            message = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                                  "params": params}, separators=(",", ":")) + "\n"
            begin = time.perf_counter()
            process.stdin.write(message.encode())
            process.stdin.flush()
            deadline = time.monotonic() + 30
            while b"\n" not in pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                    raise RuntimeError("MCP response timed out")
                chunk = os.read(process.stdout.fileno(), 65_536)
                if not chunk:
                    raise RuntimeError("MCP closed before returning a response")
                pending.extend(chunk)
                if len(pending) > 1_048_576:
                    raise RuntimeError("MCP benchmark response exceeds 1 MiB")
            end = pending.index(10) + 1
            line = bytes(pending[:end])
            del pending[:end]
            payload = json.loads(line)
            elapsed = (time.perf_counter()-begin)*1000
            if payload.get("error") or payload.get("result", {}).get("isError"):
                raise RuntimeError(f"MCP error: {str(payload)[:1200]}")
            if payload.get("id") != request_id:
                raise RuntimeError("MCP response did not match its request")
            result = payload["result"]
            return result, {"roundtrip_ms": elapsed, "request": measure_text(message),
                            "response": response_cost(line, result)}

        def tool(name, arguments):
            return call("tools/call", {"name": name, "arguments": arguments})

        def verified_path(name):
            if not isinstance(name, str) or Path(name).name != name or not name.endswith(".wav"):
                raise RuntimeError("MCP receipt had an invalid artifact basename")
            return directory / name

        def totals(timings, wall_ms):
            result = {
                "tool_calls": len(timings), "wall_ms_to_receipts": wall_ms,
                "request_wire_bytes": sum(t["request"]["utf8_bytes"] for t in timings),
                "response_wire_bytes": sum(t["response"]["wire_utf8_bytes"] for t in timings),
                "response_text_bytes": sum(t["response"]["text"]["utf8_bytes"] for t in timings),
                "response_audio_base64_bytes": sum(t["response"]["audio_base64_bytes"] for t in timings),
                "response_audio_decoded_bytes": sum(t["response"]["audio_decoded_bytes"] for t in timings),
            }
            if ENCODER is not None:
                result["token_encoding"] = ENCODER.name
                result["request_tokens"] = sum(t["request"]["tokens"] for t in timings)
                result["response_text_without_audio_tokens"] = sum(t["response"]["text"]["tokens"] for t in timings)
            return result

        def workflow(mode, variants, recipes):
            timings, takes = [], []
            start = time.perf_counter()
            if mode == "serial":
                for recipe in recipes:
                    response, timing = tool("nora_eval", {"recipe": recipe})
                    takes.append(response["structuredContent"])
                    timings.append(timing)
                cache = None
            else:
                response, timing = tool("nora_batch", {"recipes": recipes})
                data = response["structuredContent"]
                takes = data["takes"]
                if [take["index"] for take in takes] != list(range(len(variants))):
                    raise RuntimeError("nora_batch returned receipts out of order")
                timings.append(timing)
                cache = {key: data.get(key) for key in ("cache_hits", "decoded_assets", "decoded_bytes")}
            wall = (time.perf_counter()-start)*1000
            if len(takes) != len(variants) or any("error" in take for take in takes):
                raise RuntimeError("MCP variant trial did not return every render")
            pcm = [stats_for(verified_path(take["artifact"]), case, oracle(case, sources))
                   for take, case in zip(takes, variants)]
            row = totals(timings, wall)
            row.update(quality_pass=all(x["quality_pass"] for x in pcm),
                       output_wav_bytes=sum(x["wav_bytes"] for x in pcm),
                       pcm_sha256=[x["pcm_sha256"] for x in pcm])
            if cache is not None:
                row["batch_cache"] = cache
            return row, takes

        try:
            _, cost = call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                          "clientInfo": {"name": "nora-bench", "version": "1"}})
            schema["startup_to_initialize_ms"] = (time.perf_counter()-start)*1000
            schema["initialize"] = cost
            discovery, cost = call("tools/list", {})
            schema["schema"] = cost
            supported = {entry["name"] for entry in discovery["tools"]}
            last_artifact = None
            for i, case in enumerate(cases):
                filename = f"mcp_{i:02}.wav"
                response, cost = tool("nora_eval", {"recipe": nora_recipe(case, sources), "output": filename})
                info = stats_for(directory / filename, case, oracle(case, sources))
                info.update(case=case["name"], **cost)
                results.append(info)
                last_artifact = response.get("structuredContent")

            if last_artifact and "nora_preview" in supported:
                preview_start, preview_count = 512, 9_600  # 200 ms at 48 kHz.
                response, cost = tool("nora_preview", {"artifact": last_artifact["handle"],
                                                       "start_frame": preview_start,
                                                       "frame_count": preview_count})
                bodies = list(audio_bodies(response))
                if len(bodies) != 1:
                    raise RuntimeError("nora_preview did not return exactly one audio content block")
                with wave.open(io.BytesIO(base64.b64decode(bodies[0], validate=True)), "rb") as generated:
                    with wave.open(str(verified_path(last_artifact["artifact"])), "rb") as original:
                        original.setpos(preview_start)
                        exact = (generated.getframerate(), generated.getnchannels(), generated.getsampwidth(),
                                 generated.getnframes()) == (RATE, 2, 2, preview_count)
                        exact = exact and generated.readframes(preview_count) == original.readframes(preview_count)
                if not exact:
                    raise RuntimeError("preview WAV did not match the requested PCM source interval")
                comparisons["preview_200ms"] = {**cost, "sample_exact": exact}

            if "nora_batch" in supported:
                # Use exactly 32 one-second variants. The total-frame quota
                # is one minute, so 32 default two-second jobs would be rejected.
                _, variants = cases_for(1, 32)
                recipes = [nora_recipe(case, sources) for case in variants]
                paired = []
                for order in (("serial", "batch"), ("batch", "serial")):
                    row, artifacts = {}, []
                    for mode in order:
                        row[mode], takes = workflow(mode, variants, recipes)
                        artifacts.extend(takes)
                    row["same_pcm"] = row["serial"]["pcm_sha256"] == row["batch"]["pcm_sha256"]
                    row["order"] = order
                    if not row["same_pcm"] or not row["serial"]["quality_pass"] or not row["batch"]["quality_pass"]:
                        raise RuntimeError("serial and batch renders did not pass PCM parity")
                    paired.append(row)
                    for item in artifacts:
                        verified_path(item["artifact"]).unlink()
                comparisons["batch_vs_serial_32"] = paired
            else:
                comparisons["batch_unavailable"] = "MCP server did not advertise nora_batch"
        finally:
            process.stdin.close()
            deadline = time.monotonic() + 5
            while True:
                peak_kib = finish_measured(process, receipt, os.WNOHANG)
                if peak_kib is not None:
                    schema["peak_session_rss_kib"] = peak_kib
                    break
                if time.monotonic() >= deadline:
                    process.kill()
                time.sleep(.01)
    return dict(setup=schema, results=results, workflow_comparisons=comparisons)

def engine_version(engine, binary, directory):
    opt = "-version" if engine == "ffmpeg" else "--version" if engine == "sox" else "version"
    timings, version = [], ""
    for _ in range(3):
        ms, _, out, err = exec_one([binary, opt], directory)
        timings.append(ms)
        version = out or err
    return version.strip(), {"first_ms": timings[0], "repeated_median_ms": median(timings[1:])}


def ffmpeg_resampler(binary, assets, directory, preference):
    attempts = {}
    order = ("soxr", "swr") if preference == "auto" else (preference,)
    for name in order:
        config = FFMPEG_SRC[name]
        try:
            exec_one([binary, "-hide_banner", "-loglevel", "error", "-nostdin",
                      "-i", str(assets / "bands.wav"), "-t", "0.02", "-af", config,
                      "-f", "null", "-"], directory)
        except RuntimeError as exc:
            attempts[name] = str(exc).split(" failed: ", 1)[-1].strip()[-400:]
        else:
            return {"backend": name, "filter": config, "unavailable_attempts": attempts}
    return {"backend": None, "filter": None, "unavailable_attempts": attempts}


def run_engine(engine, binary, cases, variants, sources, assets, directory, repeats, workers, preference):
    directory.mkdir()
    version, startup = engine_version(engine, binary, directory)
    trials, skipped = {}, {}
    ffmpeg = ffmpeg_resampler(binary, assets, directory, preference) if engine == "ffmpeg" else None
    ffmpeg_src = ffmpeg["filter"] if ffmpeg else None
    for case in cases:
        if ffmpeg and ffmpeg_src is None and any(layer[-1] for layer in case["layers"]):
            skipped[case["name"]] = "No requested FFmpeg resampling backend is available"
            continue
        rows = [cli_trial(engine, binary, case, sources, assets, directory / f"{case['name']}-{i}",
                          ffmpeg_src=ffmpeg_src)
                for i in range(repeats+1)]
        trials[case["name"]] = dict(first_fresh_process=rows[0],
                                    repeated_fresh_process_runs=rows[1:],
                                    repeated_fresh_process_median_ms=median(r["process_total_ms"] for r in rows[1:]),
                                    deterministic=len({r["pcm_sha256"] for r in rows}) == 1)
    scales = []
    serial_hashes = None
    for jobs in sorted(set((1, workers))):
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(cli_trial, engine, binary, case, sources, assets,
                                   directory / f"w{jobs}_{case['name']}", True) for case in variants]
            timings = [f.result() for f in futures]
        elapsed = time.perf_counter() - t0
        rows = [verify_trial(directory / f"w{jobs}_{case['name']}", case, sources, timing)
                for case, timing in zip(variants, timings)]
        hashes = [row["pcm_sha256"] for row in rows]
        if serial_hashes is None:
            serial_hashes = hashes
        scales.append(dict(workers=jobs, variants=len(rows), elapsed_ms=elapsed*1000,
                           variants_per_second=len(rows)/elapsed, quality_pass=all(r["quality_pass"] for r in rows),
                           unique_pcm_outputs=len(set(hashes)), matches_serial=serial_hashes==hashes,
                           peak_single_process_rss_kib=max(r["peak_single_process_rss_kib"] for r in rows),
                           process_starts=sum(r["process_starts"] for r in rows),
                           request_utf8_bytes=sum(r["request"]["utf8_bytes"] for r in rows),
                           response_utf8_bytes=sum(r["response"]["utf8_bytes"] for r in rows)))
    result = dict(version=version, startup=startup, cases=trials, variant_scaling=scales)
    if ffmpeg is not None:
        result["resampler"] = ffmpeg
    if skipped:
        result["skipped_cases"] = skipped
    if engine.startswith("nora_"):
        result["persistent_mcp"] = rpc_trial(binary, [*cases, *variants], sources, assets, directory / "mcp")
    return result


def as_markdown(r):
    text = ["| Engine | Workload | First process ms | Repeat median ms | Peak process MiB | Quality |",
            "| --- | --- | ---: | ---: | ---: | --- |"]
    for engine, observed in r["engines"].items():
        for case, values in observed.get("cases", {}).items():
            first = values["first_fresh_process"]
            text.append(f"| {engine} | {case} | {first['process_total_ms']:.2f} | "
                        f"{values['repeated_fresh_process_median_ms']:.2f} | "
                        f"{first['peak_single_process_rss_kib']/1024:.2f} | "
                        f"{'pass' if first['quality_pass'] and values['deterministic'] else 'hold'} |")
    for engine, observed in r["engines"].items():
        resampler = observed.get("resampler", {}).get("backend")
        if resampler:
            text.append(f"\nFFmpeg resampling backend: {resampler}.")
        workflows = observed.get("persistent_mcp", {}).get("workflow_comparisons", {})
        for i, trial in enumerate(workflows.get("batch_vs_serial_32", []), 1):
            serial, batch = trial["serial"], trial["batch"]
            text.append(f"\n{engine}, 32 identical takes (order {i}): "
                        f"{serial['wall_ms_to_receipts']:.2f} ms / {batch['wall_ms_to_receipts']:.2f} ms "
                        f"serial / batch; {serial['response_text_bytes']} / "
                        f"{batch['response_text_bytes']} response text bytes; PCM parity passed.")
        if observed.get("skipped_cases"):
            for name, reason in observed["skipped_cases"].items():
                text.append(f"\n{engine} / {name}: skipped ({reason})")
    return "\n".join(text)


ENCODER = None


def main():
    global ENCODER, RSS_LAUNCHER
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora", type=Path, help="compiled native Rattle binary")
    p.add_argument("--portable", type=Path, help="portable projection, explicitly not Nora performance")
    p.add_argument("--recording", type=Path, help="local stereo 48 kHz PCM16 WAV; not copied into report")
    p.add_argument("--seconds", type=int, default=2, choices=range(1, 6))
    p.add_argument("--repeats", type=int, default=3, choices=range(1, 8))
    p.add_argument("--variants", type=int, default=8, choices=range(2, 17))
    p.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    p.add_argument("--ffmpeg-resampler", choices=("auto", "soxr", "swr"), default="auto",
                   help="try SoXR then high-quality native SWR, or require one backend")
    p.add_argument("--json", type=Path)
    p.add_argument("--count-tokens", action="store_true",
                   help="use installed tiktoken with o200k_base; may fetch its encoding table")
    p.add_argument("--table-from", type=Path, help="generate Markdown from a previously saved report")
    args = p.parse_args()
    if args.table_from:
        print(as_markdown(json.loads(args.table_from.read_text())))
        return
    if args.nora and args.portable and args.nora.resolve() == args.portable.resolve():
        p.error("native and portable paths must be distinct")
    # tiktoken may download encoding tables. Only try when the caller asks.
    if args.count_tokens:
        try:
            import tiktoken
            ENCODER = tiktoken.get_encoding("o200k_base")
        except (ImportError, OSError, ValueError):
            pass
    installed = {name: shutil.which(name) for name in TOOLS}
    if args.nora:
        installed["nora_native_rattle"] = str(args.nora.resolve())
    if args.portable:
        installed["nora_portable_projection"] = str(args.portable.resolve())
    if hasattr(os, "sched_getaffinity"):
        cpus = len(os.sched_getaffinity(0))
    else:
        cpus = os.cpu_count()
    info = dict(machine=dict(platform=platform.platform(), arch=platform.machine(), visible_cpus=cpus),
                seconds=args.seconds, repeats=args.repeats, variants=args.variants,
                workers=args.workers, local_recording=bool(args.recording),
                context_unit=ENCODER.name if ENCODER else "UTF-8 bytes and characters, not tokens",
                engines={}, unavailable=[name for name, path in installed.items() if not path])
    if not args.nora:
        info["unavailable"].append("nora_native_rattle (binary not provided)")
    with tempfile.TemporaryDirectory(prefix="nora-bench-") as root:
        directory = Path(root).resolve()
        if sys.platform == "linux":
            RSS_LAUNCHER = build_rss_launcher(directory)
        info["peak_rss_method"] = ("linux-wait4-from-fresh-launcher" if RSS_LAUNCHER is not None
                                   else "direct-wait4")
        assets = directory / "assets"
        assets.mkdir()
        sources = fixture(assets, args.seconds, args.recording)
        info["inputs"] = {name: dict(rate=rate, frames=len(samples)//2, pcm_sha256=wav_read(assets / name)[2])
                          for name, (rate, samples) in sources.items()}
        cases, variants = cases_for(args.seconds, args.variants)
        info["workloads"] = [*cases, *variants]
        for name, binary in installed.items():
            if binary:
                info["engines"][name] = run_engine(name, binary, cases, variants, sources, assets,
                                                    directory / name, args.repeats, args.workers,
                                                    args.ffmpeg_resampler)
        # Static authored expressions are useful even if no comparison binary
        # is installed. Keep them separate from observed wire/response costs.
        expressions = {}
        for case in cases:
            forms = {}
            for engine, binary in (("nora_cli", "nora"), ("ffmpeg", "ffmpeg"), ("sox", "sox")):
                observed = info["engines"].get("ffmpeg", {}).get("resampler", {})
                ffmpeg_src = observed.get("filter") or FFMPEG_SRC["soxr"]
                cmds, recipe = commands(engine, binary, case, sources, "result.wav", ffmpeg_src)
                forms[engine] = dict(request=measure_text(recipe+"\n".join(shlex.join(cmd) for cmd in cmds)),
                                     command_count=len(cmds))
            mcp = json.dumps({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{
                "name":"nora_eval","arguments":{"recipe":nora_recipe(case, sources),"output":"result.wav"},
            }}, separators=(",", ":"))+"\n"
            forms["nora_mcp"] = dict(request=measure_text(mcp), mcp_calls=1)
            expressions[case["name"]] = forms
        info["authored_request_expressions_not_measured"] = expressions
    if args.json:
        args.json.write_text(json.dumps(info, indent=2)+"\n")
    print(as_markdown(info))
    if info["unavailable"]:
        print("\nNot measured: " + ", ".join(info["unavailable"]))


if __name__ == "__main__":
    main()
