// Data-only effect racks. Resolve controls once per use, then discard the
// template: routing owns the exact same EffectSpec nodes as inline effects.
use crate::{audio, effects, file_open, routing};
use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

pub(crate) const MAX_BYTES: usize = 32 * 1024;
const MAX_MACROS: usize = 16;
const MAX_PRESETS: usize = 16;


enum ControlKind {
    Numeric { default: String, min: f64, max: f64 },
    Curve,
}


struct Control {
    name: String,
    kind: ControlKind,
    used: bool,
}


struct Stage {
    line: String,
    // Argument position, control index and optional literal prefix.
    bindings: Vec<(usize, usize, String)>,
}


pub(crate) struct Preset {
    macros: Vec<Control>,
    stages: Vec<Stage>,
}

pub(crate) fn name(value: &str) -> bool { file_open::scoped_name(value, ".nore") }

fn number(text: &str) -> Result<f64, &'static str> {
    if text.len() > 32 { return Err("effect macro number exceeds 32 characters"); }
    text.parse::<f64>().ok().filter(|n| n.is_finite()).ok_or("effect macros require finite numbers")
}

fn valid_symbol(name: &str) -> bool {
    !name.is_empty() && name.len() <= 32 &&
        name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

// Indices include the stage opcode and exclude the effect BUS prefix.
// These are the existing route fields, not new automation units or rules.
fn curve_slot(op: &str) -> Option<(usize, &'static str)> {
    match op {
        "gain_curve" => Some((1, "")),
        "lowpass" => Some((4, "cutoff_curve=")),
        "width" => Some((1, "curve=")),
        "moddelay" => Some((7, "wet_curve=")),
        "phaser" => Some((6, "wet_curve=")),
        _ => None,
    }
}

fn stage_curve<'a>(mut words: impl Iterator<Item = &'a str>) -> Option<(&'static str, &'a str)> {
    let (index, prefix) = curve_slot(words.next()?)?;
    words.nth(index - 1).and_then(|word| word.strip_prefix(prefix)).map(|name| (prefix, name))
}

fn control(macros: &mut Vec<Control>, words: &[&str]) -> Result<(), &'static str> {
    let curve = words[0] == "curve_macro";
    let fields = if curve { 2 } else { 5 };
    if words.len() != fields {
        return Err(if curve { "expected curve_macro NAME" } else { "expected macro NAME DEFAULT MIN MAX" });
    }
    let key = words[1];
    if !valid_symbol(key) { return Err("effect macro names use 1..32 ASCII letters, digits, underscore or hyphen"); }
    if macros.len() >= MAX_MACROS || macros.iter().any(|m| m.name.as_str() == key) {
        return Err("duplicate effect macro or limit reached (maximum 16)");
    }
    let kind = if curve {
        ControlKind::Curve
    } else {
        let default = number(words[2])?;
        let min = number(words[3])?;
        let max = number(words[4])?;
        if default < min || default > max || min >= max { return Err("expected MIN <= DEFAULT <= MAX with MIN < MAX"); }
        // Preserve the authored number spelling for integer-only fields.
        ControlKind::Numeric { default: words[2].to_string(), min, max }
    };
    macros.push(Control { name: key.to_string(), kind, used: false });
    Ok(())
}

pub(crate) fn parse(text: &str) -> Result<Preset, &'static str> {
    if text.len() > MAX_BYTES { return Err("effect preset exceeds 32768 bytes"); }
    let mut rack = Preset { macros: Vec::new(), stages: Vec::new() };
    let mut header = false;
    let mut curves = Vec::new();
    let mut declared: Vec<&str> = Vec::new();
    for line in text.lines() {
        let words: Vec<&str> = line.split_whitespace().collect();
        if words.is_empty() || words[0].starts_with('#') { continue; }
        if !header {
            if words.as_slice() != ["effect", "1"] { return Err("expected effect 1"); }
            header = true;
            continue;
        }
        if matches!(words[0], "macro" | "curve_macro") {
            if !rack.stages.is_empty() { return Err("declare macros before effect stages"); }
            control(&mut rack.macros, &words)?;
            continue;
        }
        if rack.stages.len() >= effects::MAX_EFFECTS { return Err("too many effects in preset (maximum 16)"); }
        // Literal host curves and required controls resolve through the same
        // effect parser. During inspection only, supply scratch definitions.
        if let Some((_, name)) = stage_curve(words.iter().copied()) {
            if !name.starts_with('$') && !declared.contains(&name) {
                routing::add_curve(&mut curves, &["curve", name, "0:1000"], audio::MAX_FRAMES)?;
                declared.push(name);
            }
        }
        let mut bindings = Vec::new();
        for (i, word) in words.iter().enumerate() {
            if let Some((prefix, key)) = word.split_once('$') {
                let curve = curve_slot(words[0]) == Some((i, prefix));
                let scalar = prefix.is_empty() && i != 0 && !(i == 1 && matches!(words[0], "reverb" | "gain_curve"));
                let point = words[0] == "gain" && prefix.ends_with(':');
                let stop = words[0] == "reverb" && i == 4 && prefix == "out=";
                let index = rack.macros.iter().position(|m| m.name.as_str() == key).ok_or("unknown effect macro")?;
                match &rack.macros[index].kind {
                    ControlKind::Numeric { .. } if !curve && (scalar || point || stop) => {},
                    ControlKind::Curve if curve => {},
                    ControlKind::Numeric { .. } => return Err("effect macro must occupy a numeric field"),
                    ControlKind::Curve => return Err("curve macro must occupy a named curve field"),
                }
                rack.macros[index].used = true;
                bindings.push((i, index, prefix.to_string()));
            }
        }
        rack.stages.push(Stage { line: line.to_string(), bindings });
    }
    if rack.stages.is_empty() { return Err("effect preset needs at least one stage"); }
    if rack.macros.iter().any(|m| !m.used) { return Err("unused effect macro"); }
    // Check defaults at the widest supported clock and duration. Normal
    // graph planning revalidates the actual clock, keys and dependencies.
    let inspect_curve = if rack.macros.iter().any(|m| matches!(&m.kind, ControlKind::Curve)) {
        // With one or more bound stages, at most MAX_EFFECTS-1 distinct
        // literal curves occupy scratch slots. Reuse one collision-free
        // placeholder for every required curve during inspection only.
        let mut name = "nora_inspect_curve".to_string();
        for i in 0..effects::MAX_EFFECTS {
            if !declared.contains(&name.as_str()) { break; }
            name = format!("nora_inspect_{}", i);
        }
        routing::add_curve(&mut curves, &["curve", name.as_str(), "0:1000"], audio::MAX_FRAMES)?;
        Some(name)
    } else { None };
    let mut buses = routing::new();
    rack.apply(&mut buses, &curves, "master", &[], audio::MAX_FRAMES, inspect_curve.as_deref())?;
    for effect in &buses[0].effects {
        if let routing::EffectSpec::Room(room) = effect { room.validate(96000)?; }
        else { let _ = effect.bind(96000)?; }
    }
    Ok(rack)
}

impl Preset {
    fn apply(&self, buses: &mut [routing::Bus], curves: &[routing::Curve], bus: &str,
             overrides: &[&str], frames: usize, inspect_curve: Option<&str>) -> Result<(), &'static str> {
        let mut values = [None; MAX_MACROS];
        for option in overrides {
            let (key, value) = option.split_once('=').ok_or("expected effect macro NAME=VALUE")?;
            let index = self.macros.iter().position(|m| m.name.as_str() == key).ok_or("unknown effect macro override")?;
            if values[index].is_some() { return Err("duplicate effect macro override"); }
            match &self.macros[index].kind {
                ControlKind::Numeric { min, max, .. } => {
                    let n = number(value)?;
                    if n < *min || n > *max { return Err("effect macro override outside declared range"); }
                }
                ControlKind::Curve => {
                    if !valid_symbol(value) { return Err("curve macro override must name a recipe curve"); }
                }
            }
            values[index] = Some(value);
        }
        for (index, control) in self.macros.iter().enumerate() {
            if values[index].is_none() {
                values[index] = Some(match &control.kind {
                    ControlKind::Numeric { default, .. } => default.as_str(),
                    ControlKind::Curve => inspect_curve.ok_or("provide a recipe curve for every curve macro")?,
                });
            }
        }
        for stage in &self.stages {
            let mut replacements = Vec::with_capacity(stage.bindings.len());
            for (_, index, prefix) in &stage.bindings {
                let value = values[*index].ok_or("missing prepared effect macro")?;
                replacements.push(format!("{}{}", prefix, value));
            }
            let mut words = vec!["effect", bus];
            words.extend(stage.line.split_whitespace());
            for ((i, _, _), value) in stage.bindings.iter().zip(replacements.iter()) {
                words[2 + *i] = value.as_str();
            }
            routing::add_effect(buses, curves, &words, frames)?;
        }
        Ok(())
    }

    pub(crate) fn sources(&self) -> Vec<&str> {
        let mut inputs = Vec::new();
        for stage in &self.stages {
            let mut words = stage.line.split_whitespace();
            if words.next() == Some("reverb") {
                if let Some(path) = words.next() {
                    if !inputs.contains(&path) { inputs.push(path); }
                }
            }
        }
        inputs
    }

    // Return only validated names and numbers, never comments or raw text.
    pub(crate) fn summary(&self) -> String {
        let stages: Vec<String> = self.stages.iter().map(|stage| {
            format!("\"{}\"", stage.line.split_whitespace().next().unwrap_or(""))
        }).collect();
        let sources: Vec<String> = self.sources().iter().map(|name| format!("\"{}\"", name)).collect();
        let mut macros = Vec::new();
        let mut curve_macros = Vec::new();
        for m in &self.macros {
            match &m.kind {
                ControlKind::Numeric { default, min, max } => macros.push(
                    format!("{{\"name\":\"{}\",\"default\":{},\"min\":{},\"max\":{}}}",
                            m.name, default.parse::<f64>().unwrap_or(0.0), min, max)),
                ControlKind::Curve => curve_macros.push(m.name.as_str()),
            }
        }
        let literal_curves = |prefix, field| {
            let mut names = Vec::new();
            for stage in &self.stages {
                if let Some((p, name)) = stage_curve(stage.line.split_whitespace()) {
                    if p == prefix && !name.starts_with('$') && !names.contains(&name) { names.push(name); }
                }
            }
            if names.is_empty() { String::new() }
            else { format!(",\"{}\":[\"{}\"]", field, names.join("\",\"")) }
        };
        let wet = literal_curves("wet_curve=", "wet_curves");
        let moving = literal_curves("cutoff_curve=", "cutoff_curves");
        let width = literal_curves("curve=", "width_curves");
        let controls = if curve_macros.is_empty() { String::new() }
            else { format!(",\"curve_macros\":[\"{}\"]", curve_macros.join("\",\"")) };
        format!("{{\"effect\":1,\"stages\":[{}],\"macros\":[{}],\"sources\":[{}]{}{}{}{}}}",
                stages.join(","), macros.join(","), sources.join(","), wet, moving, width, controls)
    }
}


pub(crate) fn read(assets: &Path, file: &str) -> Result<Preset, &'static str> {
    if !name(file) { return Err("expected a scoped .nore basename"); }
    let stream = std::fs::OpenOptions::new().read(true).custom_flags(file_open::read_flags(false)?)
        .open(assets.join(file).as_path()).map_err(|_| "cannot open effect preset")?;
    let metadata = stream.metadata().map_err(|_| "cannot inspect effect preset")?;
    if !metadata.file_type().is_file() || metadata.len() > MAX_BYTES as u64 {
        return Err("effect preset must be a regular file up to 32768 bytes");
    }
    let mut text = String::new();
    stream.take(MAX_BYTES as u64 + 1).read_to_string(&mut text).map_err(|_| "cannot read UTF-8 effect preset")?;
    parse(&text)
}


pub(crate) fn add(cache: &mut Vec<(String, Preset)>, buses: &mut [routing::Bus], curves: &[routing::Curve],
                  words: &[&str], frames: usize, assets: &Path) -> Result<(), &'static str> {
    if words.len() < 4 { return Err("expected effect BUS preset FILE.nore [NAME=VALUE ...]"); }
    let file = words[3];
    let index = match cache.iter().position(|(path, _)| path.as_str() == file) {
        Some(i) => i,
        None => {
            if cache.len() >= MAX_PRESETS { return Err("too many distinct effect presets (maximum 16)"); }
            cache.push((file.to_string(), read(assets, file)?));
            cache.len() - 1
        }
    };
    cache[index].1.apply(buses, curves, words[1], &words[4..], frames, None)
}
