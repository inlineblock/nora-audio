#!/usr/bin/env python3
"""Build the benchmark-only tail harness from exact Nora Rust modules."""
import argparse
from pathlib import Path
import shutil
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--nora-source", type=Path, required=True, help="checkout containing src/acoustics.rs")
p.add_argument("--out-dir", type=Path, required=True)
args = p.parse_args()
args.out_dir.mkdir(parents=True, exist_ok=True)
for name in ("acoustics", "audio", "effects"):
    filename = name + ".rs"
    shutil.copyfile(args.nora_source / "src" / filename, args.out_dir / filename)
shutil.copyfile(Path(__file__).with_name("portable_tail.rs"), args.out_dir / "portable_tail.rs")
subprocess.run(["rustc","--edition=2021","-A","dead_code","-O","-C","overflow-checks=yes",
                "portable_tail.rs","-o","nora-acoustic-tail-portable"],
               cwd=args.out_dir,check=True)
