#!/usr/bin/env python3
"""Matched York Minster stereo IR: Nora CPU partitioned tail vs Apple GPU FFT."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
from statistics import median
import subprocess
import tempfile
from time import perf_counter_ns

import numpy as np
import scipy
from scipy.fft import irfft, rfft
from scipy.signal import fftconvolve

IR_SHA = "2fbf0285a8d4bb083b32d052d2e0359e1bc59cc426ec93098ad4e322862afb63"
LENGTHS = (512,4096,32768,131072,240000)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ms(start):
    return (perf_counter_ns()-start)/1e6


def timed_command(argv):
    start = perf_counter_ns()
    p = subprocess.run(["/usr/bin/time","-l",*map(str,argv)],
                       capture_output=True,text=True,timeout=60,check=False)
    process = ms(start)
    if p.returncode:
        raise RuntimeError(f"{argv[0]}: {p.stderr[:5000]}")
    result = json.loads(p.stdout)
    peak = re.search(r"(\d+)\s+maximum resident set size",p.stderr)
    result["peak_process_rss_bytes"] = int(peak.group(1)) if peak else None
    result["process_wall_ms_all_repeats"] = process
    return result


def metrics(witness, reference, dry_frames):
    if witness.shape != reference.shape:
        raise ValueError(f"wrong full tail shape: {witness.shape} vs {reference.shape}")
    error = witness.astype(np.float64)-reference
    return {
        "max_abs_fullscale": float(np.max(np.abs(error))),
        "rms_fullscale": float(np.sqrt(np.mean(error*error))),
        "tail_max_abs_fullscale": float(np.max(np.abs(error[dry_frames:]))),
        "tail_frames": len(error)-dry_frames,
        "finite": bool(np.all(np.isfinite(error))),
    }


def cpu_fft(dry, ir, full_frames, runs):
    n = 1 << (full_frames-1).bit_length()
    dry, ir = dry.astype(np.float32), ir.astype(np.float32)
    rows = []
    cold = []
    result = None
    for _ in range(runs):
        start = perf_counter_ns()
        h = rfft(ir,n=n,axis=0,workers=2)
        x = rfft(dry,n=n,axis=0,workers=2)
        result = irfft(x*h,n=n,axis=0,workers=2)[:full_frames].copy()
        cold.append({"wall_ms":ms(start)})
    start = perf_counter_ns()
    h = rfft(ir,n=n,axis=0,workers=2)
    setup = ms(start)
    for _ in range(runs):
        start = perf_counter_ns()
        x = rfft(dry,n=n,axis=0,workers=2)
        result = irfft(x*h,n=n,axis=0,workers=2)[:full_frames].copy()
        rows.append({"wall_ms":ms(start)})
    return {"fft_frames":n,"ir_prepare_ms":setup,"fresh_ir":cold,"resident_ir":rows},result


def markdown(report):
    lines = ["| IR taps | Full output frames | Nora CPU partitioned ms | SciPy FFT fresh/resident ms | Metal FFT fresh/resident ms | Metal µPCM peak error |",
             "| ---: | ---: | ---: | --- | --- | ---: |"]
    def med(label): return median(row["wall_ms"] for row in label)
    for run in report["cases"]:
        cpu = run["nora_cpu_portable"]
        scipy_fft = run["scipy_cpu_fft"]
        metal = run["metal_gpu_fft"]
        lines.append(f"| {run['impulse_frames']:,} | {run['output_frames']:,} | "
                     f"{med(cpu['fresh_ir']):.3f} | {med(scipy_fft['fresh_ir']):.3f}/{med(scipy_fft['resident_ir']):.3f} | "
                     f"{med(metal['fresh_buffers']):.3f}/{med(metal['resident_buffers']):.3f} | "
                     f"{run['quality']['metal_fresh']['max_abs_fullscale']*1e6:.3f} |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ir", type=Path, required=True)
    parser.add_argument("--nora-portable", type=Path, required=True)
    parser.add_argument("--metal", type=Path, required=True)
    parser.add_argument("--repeats", type=int, choices=range(1,13), default=7)
    parser.add_argument("--taps", type=int, choices=LENGTHS, action="append")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    ir_hash = digest(args.ir.read_bytes())
    if ir_hash != IR_SHA:
        raise ValueError("IR must be the exact York Minster ORTF WAV from the reproduction notes")
    origin = subprocess.check_output(["ffmpeg","-v","error","-i",str(args.ir),"-f","f64le","-"])
    measured = np.frombuffer(origin,dtype="<f8").reshape(-1,2)[:240000]
    dry = np.random.default_rng(67).uniform(-.20,.20,(96000,2)).astype("<f8")
    dry[12311:50291] = 0.0
    report = {
        "architecture":platform.machine(),"macos":platform.mac_ver()[0],"numpy":np.__version__,
        "scipy":scipy.__version__,"nora_cpu_path":"separate harness using exact Nora Rust modules",
        "preprocessing":"Same exact normalized stereo measured samples, no taper or renormalization. GPU and SciPy architecture runs quantize input and IR to float32 before FFT.",
        "impulse_wav_sha256":ir_hash,"dry_stereo_f64_sha256":digest(dry.tobytes()),
        "sample_rate":48000,"dry_frames":len(dry),"repeats":args.repeats,"cases":[],
    }
    with tempfile.TemporaryDirectory(prefix="nora-tail-ab-") as root:
        root=Path(root)
        dry.tofile(root/"dry.f64")
        for length in args.taps or LENGTHS:
            impulse = measured[:length]
            impulse.tofile(root/"ir.f64")
            full_frames = len(dry)+len(impulse)-1
            reference = np.stack([fftconvolve(dry[:,c],impulse[:,c]) for c in (0,1)],axis=1)
            cpu = timed_command([args.nora_portable.resolve(),root/"dry.f64",root/"ir.f64",
                                 root/"cpu.f64",args.repeats])
            cpu_result=np.fromfile(root/"cpu.f64",dtype="<f8").reshape(-1,2)
            baseline, scipy_result = cpu_fft(dry,impulse,full_frames,args.repeats)
            metal = timed_command([args.metal.resolve(),root/"dry.f64",root/"ir.f64",
                                   root/"fresh.f32",root/"resident.f32",args.repeats])
            fresh=np.fromfile(root/"fresh.f32",dtype="<f4").reshape(-1,2)
            resident=np.fromfile(root/"resident.f32",dtype="<f4").reshape(-1,2)
            q = {name:metrics(witness,reference,len(dry)) for name,witness in
                 (("nora_cpu_portable",cpu_result),("scipy_cpu_fft",scipy_result),
                  ("metal_fresh",fresh),("metal_resident",resident))}
            if q["nora_cpu_portable"]["max_abs_fullscale"] > 2e-12:
                raise AssertionError(q)
            if not all(x["finite"] and x["max_abs_fullscale"] <= 2e-5 and
                       x["rms_fullscale"] <= 2e-6 for x in q.values()):
                raise AssertionError(q)
            if not np.array_equal(fresh,resident):
                raise AssertionError("Metal fresh and resident output differed")
            report["cases"].append({
                "impulse_frames":length, "impulse_normalized_f64_sha256":digest(impulse.tobytes()),
                "output_frames":full_frames,"nora_cpu_portable":cpu,"scipy_cpu_fft":baseline,
                "metal_gpu_fft":metal,"quality":q,"metal_fresh_resident_bit_identical":True,
            })
    if args.json:
        args.json.write_text(json.dumps(report,indent=2)+"\n")
    print(markdown(report))


if __name__ == "__main__":
    main()
