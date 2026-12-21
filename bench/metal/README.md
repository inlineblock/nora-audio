# Apple Silicon Metal experiments (benchmark only)

These are two controlled tests on an Apple M4 Max (arm64, macOS 26.6.2,
Apple Swift 6.4.4, SDK 27.3). The shipped Nora implementation and its DSP
remain Rattle. None of the Swift, Metal shading language, Python, or Rust
projection below is linked into Nora or called by its CLI/MCP server.

## Short editing, bulk variants, direct FIR

![CPU Accelerate versus Metal end-to-end](results/m4max-dsp.svg)

At 48 kHz Float32, CPU is Accelerate/vDSP (parallel across the eight-variant
case). The medians include entire commands, synchronization, and full CPU
output readback; the fresh Metal path also allocates and copies buffers.

| Workload | CPU ms | Metal fresh / resident ms | CPU / Metal peak RSS |
| --- | ---: | ---: | ---: |
| 250 ms stereo, 4 trimmed tracks | 0.004 | 0.440 / 0.168 | 8.6 / 17.4 MiB |
| 8 s stereo, 24 trimmed tracks | 1.261 | 5.953 / 0.525 | 81.5 / 255.5 MiB |
| 8 × 4 s stereo variants, 24 tracks | 1.337 | 5.217 / 1.668 | 55.4 / 237.9 MiB |
| 3 s mono, synthetic 127-tap FIR | 0.364 | 0.616 / 0.541 | 9.2 / 22.8 MiB |
| 4 s mono, synthetic 1,024-tap FIR | 4.704 | 2.234 / 0.791 | 9.5 / 25.0 MiB |

All mixes were Float32 bit-identical; direct FIR error was ≤8.2×10⁻⁸ full scale.
For the 24-track bulk case, the median fresh input/buffer preparation was
4.241 ms while actual GPU execution was 0.391 ms and output copy was 0.161 ms.
Unified memory didn't eliminate allocation, copies or command overhead.
Full timing phases and cold setup are in [raw results](results/m4max-dsp.json).
Nine renders per test; the first Metal setup+render was 388.7 ms, subsequent
first-workload process setups varied; no OS-cache flush or cold-boot claim.

## Matched York Minster full-tail convolution

![Measured stereo IR, same full tail on both processors](results/m4max-york-tail.svg)

This second experiment uses the exact measured stereo ORTF impulse and
96,000-frame stereo fixture from [the Nora acoustics test](../../docs/acoustics.md).
Each output holds exactly dry length + IR length − 1 frames. No taper,
renormalization, truncation, dry gain, or added delay.

| IR taps | Full frames | Nora CPU partitioned ms | SciPy CPU fresh / resident ms | Metal fresh / resident ms |
| ---: | ---: | ---: | ---: | ---: |
| 512 | 96,511 | 9.004 | 2.416 / 1.630 | 2.747 / 1.574 |
| 4,096 | 100,095 | 12.678 | 2.578 / 1.803 | 2.732 / 1.513 |
| 32,768 | 128,767 | 22.689 | 2.379 / 1.657 | 2.493 / 1.612 |
| 131,072 | 227,071 | 44.010 | 5.664 / 3.833 | 4.808 / 0.969 |
| 240,000 | 335,999 | 64.181 | 12.571 / 8.549 | 3.408 / 1.654 |

Each row is a median of seven jobs. “Nora CPU” is the original non-uniform
convolution algorithm (64 direct taps + increasing FFT partition sizes)
run from a portable source projection, including new IR preparation, staging,
and tail generation. It is a streaming, zero-algorithmic-delay processor;
the two offline FFT engines instead buffer the entire clip. Comparisons
between Nora and Metal measure different algorithms and contracts. For an
offline CPU/GPU comparison, use the paired SciPy Float32/pocketfft and
Metal Float32 radix-2 results with the same power-of-two FFT extent.

Fresh Metal includes upload/allocation, IR FFT, dry FFT, complex multiply,
inverse FFT, wait, and copy to CPU. Resident Metal includes all per-job
work except previously allocated buffers and the prepared IR spectrum.
The JSON separates queue/pipeline/twiddle setup, resident IR preparation,
first job, stage timestamps, process wall time, and process RSS. Media
decode and disk write are outside render medians; raw process wall includes
input and last output I/O. At 240,000 taps Metal setup + first fresh render
was 38.93 ms; that row's CPU streaming / Metal process peak RSS was
54.77 / 53.03 MiB. RSS does not include a separately fabricated aggregate
accelerator number. The SciPy process shares the fixture/quality driver;
no isolated memory claim is made for it.

Verification used an independent Float64 convolution oracle for **every**
output and tail sample. The portable Nora comparison passed a 2×10⁻¹²
absolute tolerance; Metal passed a 2×10⁻⁵ absolute and 2×10⁻⁶ RMS gate,
with observed peak absolute error ≤4.44×10⁻⁷ full scale. Fresh/resident
Metal outputs were Float32 bit-identical; that does not imply fixed-point,
Float64, or PCM24 bit-equivalence. See [raw tail results](results/m4max-york-tail.json).

### Decision

- Keep ordinary edits, short FIR and parallel variants on CPU.
- Large resident bulk mixes are plausible future offload; first avoid
  copies and the need for a CPU readback between GPU stages.
- Long *offline* convolution is a promising opt-in GPU experiment.
  At 240k measured taps, Metal won against optimized CPU whole-clip FFT
  by 3.69× fresh and 5.17× with the IR already resident. Smaller cases
  did not show that advantage. Do not use those ratios to sell a streaming
  accelerator or native Nora speed.
- [Upstream Rattle](https://github.com/anthropics/rattle) targets x86-64 Linux,
  and Nora declares that target. A true all-Rattle Metal backend would require
  verified Darwin/ARM64 host support, Metal bindings and a GPU kernel
  code-generation route. A companion Swift/MSL backend would relax the
  all-Rattle production constraint and is not part of this work.

## Reproduce

Requirements: Apple Silicon with access to its Metal GPU, Xcode tools,
Python, and for the full tail comparison, FFmpeg, Rust, NumPy and SciPy.
Use a writable scratch module cache; restricted headless environments may
report no Metal device even on a Mac with Apple GPU hardware.

```sh
# From the Nora repository root. Use freely replaceable scratch paths.
NORA_REPO="$PWD"
BENCH="$PWD/bench/metal"
OUT="$(mktemp -d)"
xcrun swiftc -swift-version 5 -O -module-cache-path "$OUT/modules" \
  "$BENCH/NoraMetalAB.swift" -framework Metal -framework Accelerate -o "$OUT/metal-ab"
python3 "$BENCH/run_metal_ab.py" "$OUT/metal-ab" --repeats 9 --json "$OUT/dsp.json"

xcrun swiftc -swift-version 5 -O -module-cache-path "$OUT/modules" \
  "$BENCH/NoraMetalFFT.swift" -framework Metal -o "$OUT/metal-fft"
python3 "$BENCH/build_portable_tail.py" --nora-source "$NORA_REPO" --out-dir "$OUT/portable"
# Supply the authorized, unmodified 48 kHz York Minster ORTF impulse locally.
python3 "$BENCH/run_tail_ab.py" --ir /path/to/Minster1_000_ORTF_48k.wav \
  --nora-portable "$OUT/portable/nora-acoustic-tail-portable" \
  --metal "$OUT/metal-fft" --repeats 7 --json "$OUT/york-tail.json"
python3 "$BENCH/chart.py"
```

The benchmark reads the [York Minster ORTF recording](https://www.space-net.hosted.york.ac.uk/node/54/index.html)
as linked and credited in the acoustics docs; the media is not bundled.
Expected WAV SHA-256:
`2fbf0285a8d4bb083b32d052d2e0359e1bc59cc426ec93098ad4e322862afb63`.
The benchmark's Rattle acoustics source matches commit `7afbd94`
(`src/acoustics.rt` SHA-256
`ae6c92f30c65f396ac880a7a4b8a214eb800cac82aa3ec995faaf04f28cbaa28`).
NumPy 1.26.4/SciPy 1.15.2 produced the measured fixture and independent oracle.
Only small source, figures and JSON are checked in, not binaries or media.
