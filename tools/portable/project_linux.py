#!/usr/bin/env python3
"""Portable Rust adaptation of the checked-out Rattle source, not a compiler."""
import re
from pathlib import Path
root = Path("src")
for original in sorted(root.glob("*.rt")):
    text = original.read_text()
    text = text.replace("#[derive(Clone, Drop)]", "#[derive(Clone)]")
    text = re.sub(r"#\[derive\(Drop\)\]|#!\[targets\(.*?\)\]|#\[unconfined\]", "", text)
    text = text.replace("use std::num::MaybeNan;", "").replace("MaybeNan::new(", "(")
    text = text.replace("use std::path::RefPath;", "use std::path::Path;").replace("RefPath<'_>", "&Path")
    text = text.replace("std::num::casts::FloatCast::cast(x.round())", "x.round() as i64")
    text = text.replace("std::num::casts::FloatCast::cast(integral)", "integral as usize")
    text = text.replace("std::num::casts::FloatCast::cast(q20.round())", "q20.round() as i64")
    text = text.replace("std::num::casts::FloatCast::cast(fmul(amplitude, FULL_SCALE_Q20).round())",
                        "fmul(amplitude, FULL_SCALE_Q20).round() as i64")
    text = re.sub(r"std::num::casts::FloatCast::cast\(\s*value\.round\(\)\.min\(32767\.0\)\.max\(-32768\.0\)\s*\)",
                  "(value.round().min(32767.0).max(-32768.0)) as i16", text)
    # The platform fence compiles identically from the same .rt body.
    if original.name == "file_open.rt" and text != original.read_text():
        raise SystemExit("source-level open flag selection must not be rewritten")
    if "std::num::casts::FloatCast" in text:
        raise SystemExit(f"unmapped Rattle cast: {original}")
    Path("projection", original.stem + ".rs").write_text(text)
