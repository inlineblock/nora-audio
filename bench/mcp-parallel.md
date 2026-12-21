# MCP throughput & cost on released Nora v0.1.0

Compare three ways of rendering the **same 128 distinct half-second takes**: one
`nora_eval` per take, a list of independent recipes in `nora_batch`, or one
base recipe and compact parameter changes in `nora_sweep`. Each output is
24,000 frames of 48 kHz stereo PCM16. Every variant has the same PCM bytes across
all strategies, client counts, warm-ups and measured runs. No recordings, models
or private assets are required; the bundled Paper Steps script generates the
four input sounds from mathematical signals.

![Nora v0.1.0: elapsed time, UTF-8 JSON traffic, and peak aggregate resident memory with 1, 4, 16, or 64 MCP processes](results/linux/mcp-parallel-v0.1.0.svg)

| Clients | Request strategy | Wave p50 / p95 (ms) | Takes/s | JSON in + out (KiB) | Peak aggregate RSS (MiB) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | Separate eval | 457.64 / 615.33 | 262 | 170.8 | 1.7 |
| 1 | Recipe batch | 421.07 / 494.60 | 305 | 72.4 | 1.7 |
| 1 | Typed sweep | 407.13 / 629.01 | 295 | 30.1 | 1.7 |
| 4 | Separate eval | 147.22 / 262.81 | 774 | 170.8 | 6.7 |
| 4 | Recipe batch | 128.54 / 263.74 | 855 | 72.4 | 6.9 |
| 4 | Typed sweep | 139.04 / 150.00 | 979 | 30.1 | 6.8 |
| 16 | Separate eval | 85.63 / 133.19 | 1,397 | 170.6 | 21.2 |
| 16 | Recipe batch | 69.45 / 100.52 | 1,672 | 75.6 | 25.1 |
| 16 | Typed sweep | 100.17 / 153.42 | 1,190 | 37.2 | 24.5 |
| 64 | Separate eval | 96.68 / 121.22 | 1,330 | 170.4 | 77.1 |
| 64 | Recipe batch | 75.41 / 81.72 | 1,716 | 95.0 | 85.7 |
| 64 | Typed sweep | 71.29 / 72.80 | 1,795 | 80.2 | 91.7 |

**Takeaway.** At one warm client, typed sweeps moved 30,792 bytes for a wave
versus 174,904 bytes with separate calls (82% less). The 16-client recipe batch
had the lowest observed median wave time (69.45 ms) and used about 25 MiB of
aggregate process RSS. At 64 clients the typed sweep was 71.29 ms median and
used about 92 MiB; its lower p95 in this run does not make 64 clients a general
speed recommendation. Sweeps reduce repeated authoring payload, but advantage
shrinks when work is split into very small requests. **Wire bytes are not model
tokens**; the older matched tokenizer comparisons remain separate.

## Reproduce

1. Download and verify the x86-64 Linux executable from the
   [v0.1.0 release](https://github.com/inlineblock/nora-audio/releases/tag/v0.1.0).
   The release tarball SHA-256 is
   `8c4940dd7d8131efc132591296b446f1f148aab0fd83bd3b8d79c06e9e9e5e8b`;
   the ELF SHA-256 is
   `d1f27ad040478fae6bc4538813c131294108931898a37c88c55acd63824efee3`.
2. From this repository, run the Python 3.11+ standard-library harness:

   ```sh
   python3 bench/mcp_parallel.py --nora /path/to/nora --json /tmp/nora-parallel.json \
     --workers 1 4 16 64 --takes 128 --rounds 6
   python3 bench/plot_mcp_parallel.py /tmp/nora-parallel.json /tmp/nora-parallel.svg
   ```

3. To generate and listen to the standalone four-second example:

   ```sh
   python3 examples/make_paper_steps.py /tmp/nora-paper-steps
   cd /tmp/nora-paper-steps
   /absolute/path/to/nora eval Paper-Steps.nora --out Paper-Steps.wav
   ```

[Exact machine-readable receipt](results/linux/mcp-parallel-v0.1.0.json)
includes each measured wave and every timed MCP call, generated-source hashes,
the 128 matched PCM digests, and separate startup times. Nine logical CPUs were
available in the Intel Xeon 8370C Linux VM. Each cell uses one warm-up and
six measured waves with the same number of deliverable takes. This is local,
warm subprocess IPC and file output: server launch, WAV SHA verification, and
the filesystem cleanup are excluded from the wall timer. No network, model
inference or audio payload passed through JSON-RPC. Batch/sweep group the
same takes using up to 16 per request; actual calls and subgroup sizes vary
with worker count. The reported p95 for six wave samples is the observed
maximum, not a fleet percentile or service-level guarantee. Peak aggregate
RSS sums sampled resident pages of the Nora worker processes, which can count
shared pages multiple times and excludes the harness. This is an optimized
Rust projection on Linux, not a direct Rattle compiler benchmark. Compare
results only for equivalent hardware and workloads.
