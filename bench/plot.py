#!/usr/bin/env python3
"""Generate the README charts from a checked-in benchmark result."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

CASES = ("mix", "trim_mix", "resample_96k_to_48k")
LABELS = ("Mix", "Trim + mix", "96 → 48 kHz")
NORA = "#077F87"
BASELINE = "#68758D"
TEXT = "#172638"


def style(ax, xlabel):
    ax.set_xlabel(xlabel, fontsize=11, color=TEXT)
    ax.set_axisbelow(True)
    ax.grid(axis="x", alpha=0.13)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.tick_params(length=0, colors=TEXT)
    ax.set_facecolor("white")


def grouped_bars(ax, labels, baseline, nora, xlabel, baseline_label, nora_label,
                 value_format):
    y = np.arange(len(labels))
    height = 0.32
    upper = ax.barh(y - height / 2, baseline, height=height, color=BASELINE,
                    label=baseline_label)
    lower = ax.barh(y + height / 2, nora, height=height, color=NORA, label=nora_label)
    ax.bar_label(upper, labels=[value_format(x) for x in baseline], padding=5, color=TEXT)
    ax.bar_label(lower, labels=[value_format(x) for x in nora], padding=5, color=TEXT,
                 fontweight="bold")
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlim(0, max(max(baseline), max(nora)) * 1.20)
    style(ax, xlabel)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.20), ncol=2, frameon=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads(args.result.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    engines = report["engines"]
    ffmpeg = engines["ffmpeg"]["cases"]
    historical = "nora_native_rust" not in engines
    portable = engines["nora_portable_projection" if historical else "nora_native_rust"]
    nora_label = "Nora portable projection (historical)" if historical else "Nora native Rust"
    expressions = report["authored_request_expressions_not_measured"]

    plt.rcParams.update({"font.size": 11, "font.family": "DejaVu Sans",
                         "text.color": TEXT, "figure.facecolor": "white"})
    fig, axes = plt.subplots(1, 2, figsize=(11.4, 4.2), layout="constrained",
                            gridspec_kw={"width_ratios": [1.2, 1]})
    fig.suptitle("Nora costs less agent context", fontsize=20, fontweight="bold")
    axes[0].set_title("Recipe + command tokens", loc="left", pad=15, fontweight="bold")
    grouped_bars(
        axes[0], LABELS,
        [expressions[c]["ffmpeg"]["request"]["tokens"] for c in CASES],
        [expressions[c]["nora_cli"]["request"]["tokens"] for c in CASES],
        "o200k_base tokens · lower is better", "FFmpeg", "Nora CLI", lambda v: f"{v:,}")
    batch = portable["persistent_mcp"]["workflow_comparisons"]["batch_vs_serial_32"][0]
    groups = ("serial", "batch")
    calls = [batch[g]["request_tokens"] for g in groups]
    replies = [batch[g]["response_text_without_audio_tokens"] for g in groups]
    y = np.arange(2)
    ax = axes[1]
    ax.set_title("32 matched takes · MCP", loc="left", pad=15, fontweight="bold")
    ax.barh(y, calls, color="#74C4C8", height=.45, label="Request")
    ax.barh(y, replies, left=calls, color=NORA, height=.45, label="Response text")
    for i, total in enumerate(a + b for a, b in zip(calls, replies)):
        ax.text(total + 225, i, f"{total:,}", va="center", fontweight="bold", color=TEXT)
    ax.set_yticks(y, ("32 calls", "1 batch"))
    ax.invert_yaxis()
    ax.set_xlim(0, (calls[0] + replies[0]) * 1.23)
    style(ax, "o200k_base tokens · identical PCM outputs")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.20), ncol=2, frameon=False)
    fig.savefig(args.output / "agent-token-cost.png", dpi=160)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(8.4, 4.4), layout="constrained")
    fig.suptitle("Equivalent audio work · measured benchmark", fontsize=19, fontweight="bold")
    ax.set_title("Apple Silicon · 1-second inputs · 3 repeat runs · quality gates passed",
                 fontsize=10, pad=15, color=BASELINE)
    grouped_bars(
        ax, LABELS,
        [ffmpeg[c]["repeated_fresh_process_median_ms"] for c in CASES],
        [portable["cases"][c]["repeated_fresh_process_median_ms"] for c in CASES],
        "Median elapsed milliseconds · lower is better",
        "FFmpeg (SWR resample)", nora_label,
        lambda v: f"{v:.2f}")
    fig.savefig(args.output / "matched-timing.png", dpi=160)
    plt.close(fig)


    def peak_mib(case):
        runs = [case["first_fresh_process"], *case["repeated_fresh_process_runs"]]
        return max(run["peak_single_process_rss_kib"] for run in runs) / 1024

    fig, ax = plt.subplots(figsize=(8.4, 4.4), layout="constrained")
    fig.suptitle("Equivalent audio work · peak process RAM", fontsize=19, fontweight="bold")
    ax.set_title("Apple Silicon · max per-process RSS across first + 3 repeat runs",
                 fontsize=10, pad=15, color=BASELINE)
    grouped_bars(
        ax, LABELS,
        [peak_mib(ffmpeg[c]) for c in CASES],
        [peak_mib(portable["cases"][c]) for c in CASES],
        "Peak resident memory (MiB) · lower is better",
        "FFmpeg (SWR resample)", nora_label,
        lambda v: f"{v:.2f}")
    fig.savefig(args.output / "matched-memory.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    main()
