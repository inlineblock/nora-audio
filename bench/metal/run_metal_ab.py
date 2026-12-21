#!/usr/bin/env python3
"""Run separate CPU/Metal processes; record wall phases, fidelity and RSS."""
import argparse
import json
import platform
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from time import perf_counter

DEFAULT_CASES = ("short_mix", "bulk_mix", "variants", "fir127", "fir1024")


def measure(executable, mode, case, repeats):
    begin = perf_counter()
    result = subprocess.run(
        ["/usr/bin/time", "-l", str(executable), mode, case, str(repeats)],
        capture_output=True, text=True, check=False, timeout=90,
    )
    wall = (perf_counter() - begin)*1000
    if result.returncode:
        raise RuntimeError(f"{mode}/{case}: {result.stderr[:1200]}")
    summary = json.loads(result.stdout)
    peak = re.search(r"(\d+)\s+maximum resident set size", result.stderr)
    footprint = re.search(r"(\d+)\s+peak memory footprint", result.stderr)
    summary["process_wall_ms_all_repeats"] = wall
    if peak:
        summary["peak_process_rss_bytes"] = int(peak.group(1))
    if footprint:
        summary["peak_process_footprint_bytes"] = int(footprint.group(1))
    return summary


def rollout(executable, case, repeats):
    cpu = measure(executable, "cpu", case, repeats)
    gpu = measure(executable, "gpu", case, repeats)
    qa = measure(executable, "quality", case, 1)["quality"]
    out = {"cpu": cpu, "gpu": gpu, "quality": qa}
    if case == "variants":
        out["cpu_serial_optional"] = measure(executable, "cpu_serial", case, repeats)
    return out


def median_ms(rows):
    return median(r["wall_ms"] for r in rows)


def markdown(report):
    lines = [
        "| Workload | CPU median ms | Metal fresh buffers ms | Metal resident ms | Metal setup + first ms | CPU/GPU peak RSS MiB | Max abs difference |",
        "| --- | ---: | ---: | ---: | ---: | --- | ---: |",
    ]
    for case, entry in report["cases"].items():
        if "error" in entry:
            lines.append(f"\n{case}: {entry['error']}")
            continue
        cpu, gpu, qa = entry["cpu"], entry["gpu"], entry["quality"]
        peak_cpu = cpu.get("peak_process_rss_bytes", 0)/1048576
        peak_gpu = gpu.get("peak_process_rss_bytes", 0)/1048576
        lines.append(f"| {case} | {median_ms(cpu['renders']):.3f} | "
            f"{median_ms(gpu['fresh_buffers']):.3f} | {median_ms(gpu['resident_buffers']):.3f} | "
            f"{gpu['pipeline_and_queue_setup_ms'] + gpu['fresh_buffers'][0]['wall_ms']:.3f} | "
            f"{peak_cpu:.1f}/{peak_gpu:.1f} | {qa['maximum_absolute_pcm_fullscale']:.3g} |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--case", choices=DEFAULT_CASES, action="append")
    parser.add_argument("--repeats", type=int, choices=range(1,13), default=7)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    report = {
        "architecture": platform.machine(), "macos": platform.mac_ver()[0],
        "model": "Apple Metal compute architecture experiment; not Nora or Rattle execution",
        "case_repeats": args.repeats, "cases": {},
    }
    for case in (args.case or DEFAULT_CASES):
        try:
            report["cases"][case] = rollout(args.binary.resolve(), case, args.repeats)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            report["cases"][case] = {"error": str(error)}
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n")
    print(markdown(report))
    if any("error" in x or not x["quality"]["pass"] for x in report["cases"].values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
