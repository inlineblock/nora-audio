# Local Linux agent workflows

Pinned synthetic capacity test, not a music-quality, network, SSD-I/O
or latest-code claim. We measured the Linux x86-64 [v0.1.0
release](https://github.com/inlineblock/nora-audio/releases/tag/v0.1.0)
and [d3aed9c](https://github.com/inlineblock/nora-audio/commit/d3aed9c3ef93640e5c0bc1c13870421ad6be2c3b),
an optimized Rust 1.88 + musl source projection, not direct Rattle.

- **Common**: 128 synthetic ½-second takes. Each task inspects a scoped PCM
  input, preflights its recipe and renders a WAV. All 128 WAVs were
  **byte-identical** at every width and between versions. Order was
  old–candidate–candidate–old; each metric is the median of its two runs.
- **Mixed, candidate only**: 128 independent pattern reads, revision-checked
  typed edits, preflights and renders of the updated patterns. One measured
  run per width; all edits and output hashes verified. Different workload,
  not a speed comparison with the old version.
- **Host**: Linux 6.18.64 x86-64, nine CPUs in the affinity mask, tmpfs.
  N initialized MCP processes; one stdio connection per process and 128
  workflows per arm. Time starts after initialization. RSS is sampled
  across Nora workers and excludes the Python harness.

| Clients | Common wall old / candidate, ms | Common p95 old / candidate, ms | Common aggregate RSS old / candidate, MiB | Mixed wall / p50 / p95, ms | Mixed workflows/s | Mixed aggregate RSS, MiB |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 178 / 281 | 2.5 / 4.5 | 1.4 / 1.7 | 383 / 2.5 / 5.4 | 334 | 1.8 |
| 4 | 113 / 166 | 6.3 / 6.7 | 5.0 / 7.0 | 168 / 4.1 / 10.1 | 762 | 7.1 |
| 16 | 102 / 141 | 26.5 / 23.9 | 16.3 / 26.5 | 122 / 11.8 / 22.8 | 1,053 | 26.4 |
| 32 | 74 / 94 | 29.3 / 38.3 | 29.1 / 51.2 | 111 / 20.3 / 44.7 | 1,151 | 52.4 |
| 64 | 82 / 87 | 53.3 / 48.5 | 58.3 / 100.2 | 133 / 38.2 / 82.9 | 960 | 101.7 |
| 128 | 87 / 90 | 62.8 / 71.6 | 110.2 / 199.1 | 114 / 64.9 / 99.6 | 1,125 | 201.9 |

The expanded runtime cost more memory at every common width and more elapsed
time in this sample. Although 128 independent agents completed the mixed
workload, 32 offered lower p95 and memory with comparable throughput.
This does not guarantee the same latency for a long session.

At 128 clients, common requests used 54,090 UTF-8 JSONL bytes in both
versions. Replies used 223,360 old / 237,056 candidate. Mixed requests and
replies used 98,580/256,384 bytes. These are **wire bytes, not model tokens**.
A separate same-revision race admitted one of 128 edits (85 stale, 42 busy),
with no lost update. Cancel after real private WAV staging left no audio
or temporary artifact.

## Reproduce

Follow [Linux source build instructions](install.md) at exact d3aed9c.
If your candidate binary hash differs, pass --rebuilt-source with its
actual source commit. Such a run is labelled separately.

    python3 -B bench/release/bench_release_mixed.py \
      --old /path/to/v0.1.0/nora --new /path/to/d3aed9c/nora \
      --clients 1,4,16,32,64,128 --rounds 2 --out /tmp/nora-workflows.json

The harness creates original synthetic inputs in disposable scratch, checks
output parity, and needs no external Python dependency, credentials,
recorded audio or downloads. Optional --trace records the protocol for
independent offline tokenizer verification.
[Raw numeric result](../bench/results/linux/d3aed9c-mixed-releases.json) ·
[Harness](../bench/release/bench_release_mixed.py)
