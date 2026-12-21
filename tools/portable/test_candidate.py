#!/usr/bin/env python3
"""Run release regression gates from the actual checkout and selected binary."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
ARG = {"test_agent_quickstart": "--nora", "test_fidelity": "--nora",
       "test_masters": "--nora", "test_native_voices": "", "test_synth_bend": "",
       "test_sample_root": "--nora"}
CODEC = {"test_flac", "test_mcp_flac"}

def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("nora", type=Path)
    cli.add_argument("--large", action="store_true",
                     help="also run the indexed archive large-file controls")
    cli.add_argument("--out", type=Path, required=True, help="new JSON receipt")
    args = cli.parse_args()
    binary = args.nora.resolve(strict=True)
    if args.out.exists() or args.out.is_symlink():
        cli.error("receipt output already exists")
    ffmpeg = shutil.which("ffmpeg")
    env = dict(os.environ, NORA=str(binary), PYTHONDONTWRITEBYTECODE="1",
               NORA_TEST_ARCHIVE_LARGE="0")
    if ffmpeg:
        env["FFMPEG"] = ffmpeg
    tests = [(p.stem, [sys.executable, "-B", str(p)], {}) for p in sorted((ROOT / "tools").glob("test_*.py"))]
    if args.large:
        for name in ("test_indexed_archive", "test_archive_dispatch"):
            p = ROOT / "tools" / (name + ".py")
            tests.append((name + "-large", [sys.executable, "-B", str(p)],
                          {"NORA_TEST_ARCHIVE_LARGE": "1"}))
    report = {}
    for name, cmd, extra in [("selftest", [str(binary), "selftest"], {})] + tests:
        if name in CODEC and ffmpeg is None:
            report[name] = {"status": None, "reason": "optional FFmpeg not installed"}
            print(name, "SKIP: optional FFmpeg not installed", flush=True)
            continue
        if name in ARG:
            if ARG[name]:
                cmd.append(ARG[name])
            cmd.append(str(binary))
        if name == "test_agent_quickstart":
            cmd.append("--require-named-recipe")
        if name in ("test_masters", "test_sample_root") and ffmpeg:
            cmd += ["--ffmpeg", ffmpeg]
        start = time.monotonic()
        run = subprocess.run(cmd, cwd=ROOT, env={**env, **extra}, timeout=180,
                             capture_output=True, text=True)
        report[name] = {"status": run.returncode, "seconds": round(time.monotonic() - start, 3),
                        "stdout": run.stdout, "stderr": run.stderr}
        print(name, "PASS" if run.returncode == 0 else "FAIL", flush=True)
    with args.out.open("x") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    print(sum(r["status"] == 0 for r in report.values()), "/", len(report), "passed")
    return int(any(r["status"] not in (0, None) for r in report.values()))

if __name__ == "__main__":
    sys.exit(main())
