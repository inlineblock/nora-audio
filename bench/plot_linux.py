#!/usr/bin/env python3
"""Plot the isolated process Linux benchmark (no token counts required)."""

import argparse
import json
import statistics
from pathlib import Path

from plot import CASES, LABELS, grouped_bars, plt


def median_elapsed_ms(case):
    return case["repeated_fresh_process_median_ms"]


def median_peak_mib(case):
    return statistics.median(
        run["peak_single_process_rss_kib"]
        for run in case["repeated_fresh_process_runs"]
    ) / 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    engines = report["engines"]
    ffmpeg = engines["ffmpeg"]["cases"]
    historical = "nora_native_rust" not in engines
    nora = engines["nora_portable_projection" if historical else "nora_native_rust"]["cases"]
    nora_label = "Nora historical projection" if historical else "Nora native Rust"
    fig, axes = plt.subplots(1, 2, figsize=(13, 5), layout="constrained")
    fig.suptitle(nora_label + " · Linux", fontsize=19, fontweight="bold")
    metrics = (
        ("Median elapsed time", median_elapsed_ms, "Milliseconds"),
        ("Median peak process RAM", median_peak_mib, "MiB"),
    )
    for ax, (title, metric, unit) in zip(axes, metrics):
        ax.set_title(title, loc="left", fontweight="bold")
        grouped_bars(
            ax, LABELS, [metric(ffmpeg[c]) for c in CASES],
            [metric(nora[c]) for c in CASES],
            unit + " · lower is better", "FFmpeg", nora_label,
            lambda value: f"{value:.2f}",
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output)
    plt.close(fig)


if __name__ == "__main__":
    main()
