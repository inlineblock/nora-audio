#!/usr/bin/env python3
"""Create the benchmark-only Rust projection of exact Rattle module sources."""
import argparse
from pathlib import Path
import re
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--nora-source", type=Path, required=True, help="checkout containing src/acoustics.rt")
p.add_argument("--out-dir", type=Path, required=True)
args = p.parse_args()
args.out_dir.mkdir(parents=True, exist_ok=True)
for name in ("acoustics", "audio", "effects"):
    text = (args.nora_source / "src" / (name + ".rt")).read_text()
    text = re.sub(r"#\[derive\(Drop\)\]|#\[unconfined\]", "", text)
    text = text.replace("use std::num::MaybeNan;", "").replace("MaybeNan::new(", "(")
    text = text.replace("std::num::casts::FloatCast::cast(integral)", "integral as usize")
    text = text.replace("std::num::casts::FloatCast::cast(q20.round())", "q20.round() as i64")
    text = text.replace("std::num::casts::FloatCast::cast(fmul(amplitude, FULL_SCALE_Q20).round())",
                        "fmul(amplitude, FULL_SCALE_Q20).round() as i64")
    (args.out_dir / f"{name}.rs").write_text(text)
(args.out_dir / "portable_tail.rs").write_text(Path(__file__).with_name("portable_tail.rs").read_text())
subprocess.run(["rustc","--edition=2021","-A","dead_code","-O","-C","overflow-checks=yes",
                "portable_tail.rs","-o","nora-acoustic-tail-portable"],
               cwd=args.out_dir,check=True)
