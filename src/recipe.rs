// Recipe timing uses mix frames unless a score placement explicitly uses tick=N.
// Half-open source ranges still use source frames.
use crate::audio::{MAX_EVENTS, MAX_FRAMES, MAX_LAYERS};
use crate::{instrument, routing};
use std::collections::BTreeMap;
use std::path::Path;

const MAX_CUES: usize = 256;


pub struct Cue {
    pub name: String,
    pub frame: usize,
}

// An authored source frame aligned to an ordinary frame/cue. Keep the
// target so later dense sweep mutations cannot silently detach the anchor.
pub(crate) struct LayerAnchor {
    pub(crate) frame: u32,
    pub(crate) target: u32,
    pub(crate) rate: u32,
    pub(crate) before: u32,
    pub(crate) after: u32,
}

impl LayerAnchor {
    pub(crate) fn lead(&self, first: usize, output_rate: u32) -> Result<usize, &'static str> {
        let offset=(self.frame as usize).checked_sub(first).ok_or("anchor must lie inside the source range")?;
        crate::resample::convert_count(offset,self.rate,output_rate)
    }
}


pub struct Layer {
    pub(crate) line: usize,
    pub path: String,
    pub(crate) note: Option<instrument::Note>,
    // An explicit recorded pair was placed by its source-frame arrival.
    pub(crate) transition_source_rate: Option<u32>,
    pub(crate) anchor: Option<LayerAnchor>,
    pub(crate) bus: usize,
    pub start: usize,
    pub gain: i64,
    pub pan: i64,
    pub resample: bool,
    pub source_in: usize,
    pub source_out: Option<usize>,
    pub fade_in: usize,
    pub fade_out: usize,
    pub plays: usize,
    pub seam: usize,
    // The preceding layer's end depends on the actual asset duration.
    pub from_previous: bool,
    pub required_end: Option<usize>,
}


pub struct Recipe {
    pub rate: u32,
    pub frames: usize,
    pub layers: Vec<Layer>,
    pub cues: Vec<Cue>,
    pub(crate) buses: Vec<routing::Bus>,
    pub(crate) bend_points: usize,
}

fn define_cue(recipe: &mut Recipe, words: &[&str], score: &mut crate::score::Score<'_>) -> Result<(), &'static str> {
    if words.len() != 3 { return Err("expected cue NAME FRAME or tick=N"); }
    let name = words[1];
    if name.len() > 64 || !name.as_bytes().iter().all(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-') {
        return Err("cue names use 1..64 ASCII letters, digits, underscore or hyphen");
    }
    if recipe.cues.len() >= MAX_CUES { return Err("too many cues (maximum 256)"); }
    if recipe.cues.iter().any(|cue| cue.name.as_str() == name) { return Err("duplicate cue name"); }
    let frame = match words[2].strip_prefix("tick=") {
        Some(at) => score.cue(at, recipe.rate, recipe.frames)?,
        None => words[2].parse::<usize>().map_err(|_| "invalid cue frame")?,
    };
    if frame >= recipe.frames { return Err("cue frame outside mix"); }
    recipe.cues.push(Cue { name: name.to_string(), frame });
    Ok(())
}

// A section selects exactly one note pattern at its fixed song-clock
// position. All identifiers and filenames borrow existing recipe text.
// Never open, schedule or advance instrument state for unselected takes.

struct TakeSection<'a> {
    line: usize,
    span: TakeSpan,
    takes: BTreeMap<&'a str,&'a str>,
    selected: Option<&'a str>,
    placed: bool,
}

// Both existing placement grammars validate the same authored pattern span.
#[derive(Clone, Copy)]
pub(crate) struct TakeSpan {
    pub(crate) ppq: u64,
    pub(crate) start: u64,
    pub(crate) end: u64,
}

impl TakeSpan {
    pub(crate) fn check_ppq(self, current: u64) -> Result<(), &'static str> {
        if current != self.ppq { return Err("selected take pattern must match the section ppq"); }
        Ok(())
    }
    pub(crate) fn check_gate(self, offset: u64, length: u64) -> Result<(), &'static str> {
        if offset < self.start || offset >= self.end || length > self.end-offset {
            return Err("selected take note or gate crosses its section bounds");
        }
        Ok(())
    }
}

fn take_name(value: &str) -> bool {
    !value.is_empty() && value.len() <= 64 &&
        value.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

// The archive checks one recipe line at a time. Its dependency adapter can
// reuse this same declaration/filename validation without planning audio.
pub(crate) fn take_reference<'a>(words: &[&'a str]) -> Result<&'a str, &'static str> {
    if words.len() != 4 || words[0] != "take" || !take_name(words[1]) || !take_name(words[2])
        || !crate::file_open::scoped_name(words[3], ".norn") {
        return Err("expected take SECTION NAME FILE.norn");
    }
    Ok(words[3])
}

// A take slot is never an asset path. Call this with the whole row from
// dependency discovery as well as the renderer to retain strict syntax.
pub(crate) fn take_placement<'a>(words: &[&'a str]) -> Result<Option<&'a str>, &'static str> {
    if words.first().copied() != Some("pattern") { return Ok(None); }
    let Some(section) = words.get(2).and_then(|word| word.strip_prefix("take=")) else { return Ok(None); };
    let invalid = "expected pattern INSTRUMENT take=SECTION START BPM or tick=N [bus=NAME]";
    if !take_name(section) || !take_name(words[1]) { return Err(invalid); }
    let start = *words.get(3).ok_or(invalid)?;
    let next = if let Some(tick) = start.strip_prefix("tick=") {
        let _ = crate::score::tick(tick)?;
        4
    } else {
        if let Some(cue) = start.strip_prefix('@') {
            if !take_name(cue) { return Err(invalid); }
        } else {
            let _ = start.parse::<usize>().map_err(|_| invalid)?;
        }
        let _ = words.get(4).and_then(|b| b.parse::<u64>().ok())
            .filter(|v| *v>=20 && *v<=400).ok_or(invalid)?;
        5
    };
    if words.len()!=next && !(words.len()==next+1 && words[next].strip_prefix("bus=").map_or(false,take_name)) {
        return Err(invalid);
    }
    Ok(Some(section))
}

fn section_line<'a>(sections: &mut BTreeMap<&'a str,TakeSection<'a>>,
                    words: &[&'a str], line: usize) -> Result<(), &'static str> {
    match words[0] {
        "section" => {
            if words.len()!=5 || !take_name(words[1]) {
                return Err("expected section NAME ppq=N tick=START end_tick=END");
            }
            let ppq=words[2].strip_prefix("ppq=").and_then(|n| n.parse::<u64>().ok())
                .filter(|n| *n>=1 && *n<=9600).ok_or("section ppq must be 1..9600")?;
            let start=crate::score::tick(words[3].strip_prefix("tick=").ok_or("expected section tick=START")?)?;
            let end=crate::score::tick(words[4].strip_prefix("end_tick=").ok_or("expected section end_tick=END")?)?;
            if end<=start { return Err("section end tick must be after its start"); }
            if sections.contains_key(words[1]) { return Err("duplicate section name"); }
            sections.insert(words[1],TakeSection {line,span:TakeSpan {ppq,start,end},
                takes:BTreeMap::new(),selected:None,placed:false});
        }
        "take" => {
            let path=take_reference(words)?;
            let section=sections.get_mut(words[1]).ok_or("define a section before declaring its takes")?;
            if section.placed { return Err("declare all takes before placing the section"); }
            if section.takes.contains_key(words[2]) { return Err("duplicate take name within section"); }
            section.takes.insert(words[2],path);
        }
        "select" => {
            if words.len()!=3 || !take_name(words[1]) || !take_name(words[2]) {
                return Err("expected select SECTION TAKE");
            }
            let section=sections.get_mut(words[1]).ok_or("define a section before selecting its take")?;
            if section.placed { return Err("select a take before placing its section"); }
            if section.selected.is_some() { return Err("a section must have exactly one selection"); }
            if !section.takes.contains_key(words[2]) { return Err("selected take is not declared in this section"); }
            section.selected=Some(words[2]);
        }
        _ => return Err("invalid section declaration"),
    }
    Ok(())
}

fn resolve_take<'a>(sections: &mut BTreeMap<&'a str,TakeSection<'a>>, name: &str)
                    -> Result<(&'a str,TakeSpan), &'static str> {
    let section=sections.get_mut(name).ok_or("unknown pattern take section")?;
    if section.placed { return Err("place each selected section exactly once"); }
    let selected=section.selected.ok_or("select a declared take before placing its section")?;
    let path=*section.takes.get(selected).ok_or("selected take is not declared in this section")?;
    section.placed=true;
    Ok((path,section.span))
}

fn words_for_takes(line: &str) -> Vec<&str> {
    // Ordinary recipe lines need no allocation here. Record at most one
    // extra token beyond the widest take placement so malformed rows fail.
    let mut words=line.split_whitespace();
    let Some(command)=words.next() else { return Vec::new(); };
    if matches!(command,"section"|"take"|"select") {
        let mut take=Vec::with_capacity(6);
        take.push(command);
        take.extend(words.take(5));
        return take;
    }
    if command=="pattern" {
        if let (Some(alias),Some(target))=(words.next(),words.next()) {
            if target.starts_with("take=") {
                let mut take=Vec::with_capacity(7);
                take.extend([command,alias,target]);
                take.extend(words.take(4));
                return take;
            }
        }
    }
    Vec::new()
}

// Archive validation already streams unbounded ordinary recipe text. Keep
// only its take clauses here, under the same caller-owned project metadata
// budget; share syntax, catalog checks and note bounds with rendering.

pub(crate) struct TakeMetadata { declarations: String }

impl TakeMetadata {
    pub(crate) fn new() -> Self { Self { declarations:String::new() } }

    pub(crate) fn observe(&mut self, line: &str, remaining: &mut usize) -> Result<(), &'static str> {
        if words_for_takes(line).is_empty() { return Ok(()); }
        let bytes = line.len().checked_add(1).ok_or("take metadata budget exceeded")?;
        if bytes > *remaining { return Err("take metadata budget exceeded"); }
        *remaining -= bytes;
        self.declarations.push_str(line);
        self.declarations.push('\n');
        Ok(())
    }

    pub(crate) fn finish(self, remaining: &mut usize,
            mut read: impl FnMut(&str,usize) -> Result<Vec<u8>, &'static str>) -> Result<(), &'static str> {
        if self.declarations.is_empty() { return Ok(()); }
        let mut sections = BTreeMap::new();
        for (i,line) in self.declarations.lines().enumerate() {
            let words=words_for_takes(line);
            if words.is_empty() { continue; }
            if words[0]=="pattern" {
                let name=take_placement(&words)?.ok_or("invalid section placement")?;
                let _=resolve_take(&mut sections,name)?;
            } else {
                section_line(&mut sections,&words,i+1)?;
            }
        }
        let mut files:BTreeMap<&str,Vec<TakeSpan>>=BTreeMap::new();
        for section in sections.values() {
            if !section.placed { return Err("each declared take section needs one placement"); }
            for path in section.takes.values() {
                files.entry(*path).or_insert_with(Vec::new).push(section.span);
            }
        }
        for (path,spans) in files {
            let cap=(*remaining).min(32*1024);
            if cap==0 { return Err("take metadata budget exceeded"); }
            let data=read(path,cap)?;
            if data.is_empty() || data.len()>cap { return Err("take metadata budget exceeded"); }
            *remaining -= data.len();
            let pattern=crate::pattern::parse(crate::library::source(&data)?)?;
            for span in spans {
                span.check_ppq(pattern.ticks)?;
                for &(offset,_,_,length) in &pattern.notes { span.check_gate(offset,length)?; }
            }
        }
        Ok(())
    }
}

pub(crate) fn start_frame(recipe: &Recipe, word: &str) -> Result<usize, &'static str> {
    if word.starts_with("@") {
        let name = word.get(1..).ok_or("invalid cue reference")?;
        for cue in &recipe.cues {
            if cue.name.as_str() == name { return Ok(cue.frame); }
        }
        return Err("unknown cue; define cue NAME FRAME before using @NAME");
    }
    let start = word.parse::<usize>().map_err(|_| "expected start frame or @NAME")?;
    if start >= recipe.frames { return Err("start frame outside mix"); }
    Ok(start)
}

fn fades(word: &str) -> Result<(usize, usize), &'static str> {
    let mut parts = word.split(':');
    let fade_in = parts.next().ok_or("expected fade")?.parse::<usize>().map_err(|_| "invalid fade-in")?;
    let fade_out = match parts.next() {
        Some(v) => v.parse::<usize>().map_err(|_| "invalid fade-out")?,
        None => fade_in,
    };
    if parts.next().is_some() { return Err("expected FADE or FADE_IN:FADE_OUT"); }
    Ok((fade_in, fade_out))
}

// Both fades include their zero and unity endpoints: N shared frames span N-1 intervals.
fn join_previous(recipe: &mut Recipe, next: &mut Layer, overlap: usize) -> Result<(), &'static str> {
    if overlap < 2 || overlap > recipe.frames - next.start {
        return Err("xfade must overlap at least two frames within the mix");
    }
    let previous = recipe.layers.last_mut().ok_or("xfade needs a preceding layer")?;
    if previous.note.is_some() { return Err("xfade requires a preceding audio layer, not a note"); }
    if next.bus != previous.bus { return Err("xfade requires both layers on the same bus"); }
    if next.start < previous.start { return Err("xfade starts before preceding layer"); }
    if previous.fade_out != 0 || next.fade_in != 0 {
        return Err("xfade requires zero outgoing and incoming fades at the join");
    }
    previous.required_end = Some(next.start + overlap);
    previous.fade_out = overlap - 1;
    next.from_previous = true;
    next.fade_in = overlap - 1;
    Ok(())
}

fn parse_layer_anchor(
    marker:&str, protect:Option<&str>, target:usize, rate:u32,
) -> Result<LayerAnchor,&'static str> {
    let (frame, source_rate)=match marker.split_once(':') {
        Some((frame, source_rate)) => (
            frame, source_rate.parse::<u32>().map_err(|_|"invalid anchor source rate")?),
        None => (marker,rate),
    };
    if !(8000..=96000).contains(&source_rate) { return Err("invalid anchor source rate"); }
    let frame=frame.parse::<u32>().map_err(|_|"invalid anchor source frame")?;
    if frame as usize>=MAX_FRAMES { return Err("invalid anchor source frame"); }
    let (before,after)=if let Some(protect)=protect {
        let (before,after)=protect.split_once(':').ok_or("expected protect=PRE:POST")?;
        let before=before.parse::<u32>().map_err(|_|"invalid protect span")?;
        let after=after.parse::<u32>().map_err(|_|"invalid protect span")?;
        if before as usize>MAX_FRAMES || after==0 || after as usize>MAX_FRAMES {
            return Err("invalid protect span");
        }
        (before,after)
    } else { (0,1) };
    Ok(LayerAnchor {frame,target:target as u32,rate:source_rate,before,after})
}

fn add_layer(recipe: &mut Recipe, words: &[&str], used: usize, line: usize, after_pending_note: bool,
    max_plays: usize, transition_source_rate: Option<u32>) -> Result<usize, &'static str> {
    if words.len() < 6 { return Err("expected layer PATH START GAIN PAN FADE [options]"); }
    let target = start_frame(recipe, words[2])?;
    let gain = words[3].parse::<i64>().map_err(|_| "invalid gain")?;
    let pan = words[4].parse::<i64>().map_err(|_| "invalid pan")?;
    if gain < -4000 || gain > 4000 || pan < -1000 || pan > 1000 {
        return Err("gain must be -4000..4000 and pan -1000..1000");
    }
    let (fade_in, fade_out) = fades(words[5])?;
    let mut resample = false;
    let mut source_in = None;
    let mut source_out = None;
    let mut plays = None;
    let mut seam = None;
    let mut xfade = None;
    let mut bus = None;
    let mut anchor = None;
    let mut protect = None;
    for option in &words[6..] {
        if *option == "resample" {
            if resample { return Err("duplicate resample option"); }
            resample = true;
            continue;
        }
        let mut parts = option.split('=');
        let key = parts.next().ok_or("expected layer option")?;
        if key == "bus" {
            if bus.is_some() { return Err("duplicate layer bus"); }
            let name = parts.next().ok_or("expected bus=NAME")?;
            if parts.next().is_some() { return Err("expected bus=NAME"); }
            bus = Some(routing::find(&recipe.buses, name).ok_or("define a layer's bus before using it")?);
            continue;
        }
        if key=="anchor" || key=="protect" {
            let (option,empty,duplicate)=if key=="anchor" {
                (&mut anchor,"expected anchor=SOURCE_FRAME[:SOURCE_RATE]","duplicate layer anchor")
            } else { (&mut protect,"expected protect=PRE:POST","duplicate layer protect") };
            if option.is_some() { return Err(duplicate); }
            let value=parts.next().ok_or(empty)?;
            if value.is_empty() || parts.next().is_some() { return Err(empty); }
            *option=Some(value);
            continue;
        }
        let target = match key {
            "in" => &mut source_in,
            "out" => &mut source_out,
            "plays" => &mut plays,
            "seam" => &mut seam,
            "xfade" => &mut xfade,
            _ => return Err("expected in=N, out=N, plays=N, seam=N, xfade=N, anchor=FRAME[:RATE], protect=PRE:POST, bus=NAME or resample"),
        };
        if target.is_some() { return Err("duplicate layer option"); }
        let value = parts.next().ok_or("expected option=N")?.parse::<usize>().map_err(|_| "expected nonnegative option value")?;
        if parts.next().is_some() { return Err("expected option=N"); }
        *target = Some(value);
    }
    let source_in = source_in.unwrap_or(0);
    if source_out.map_or(false, |end| end <= source_in) { return Err("source out must be greater than in"); }
    let plays = plays.unwrap_or(1);
    let seam = seam.unwrap_or(0);
    if plays == 0 || plays > max_plays - used {
        return Err(if max_plays == MAX_LAYERS { "expected 1..128 total layer plays" }
                   else { "expected positive plays within schedule memory budget" });
    }
    if seam == 1 || (seam != 0 && plays == 1) { return Err("seam needs repeated plays and at least two overlapping frames"); }
    let (start,anchor)=if let Some(marker)=anchor {
        if plays!=1 { return Err("anchor requires one layer play"); }
        let mark=parse_layer_anchor(marker,protect,target,recipe.rate)?;
        if source_out.map_or(false,|end|mark.frame as usize>=end) {
            return Err("anchor must lie inside the source range");
        }
        let lead=mark.lead(source_in,recipe.rate)?;
        let start=target.checked_sub(lead).ok_or("anchor places the layer before frame zero")?;
        (start,Some(mark))
    } else {
        if protect.is_some() { return Err("protect requires a layer anchor"); }
        (target,None)
    };
    let mut layer = Layer {
        line, path: words[1].to_string(), bus: bus.unwrap_or(0), start, gain, pan, resample, source_in, source_out,
        fade_in, fade_out, plays, seam, from_previous: false, required_end: None, note: None,
        transition_source_rate, anchor,
    };
    if let Some(overlap) = xfade {
        if after_pending_note { return Err("xfade requires a preceding audio layer, not a note"); }
        join_previous(recipe, &mut layer, overlap)?;
    }
    recipe.layers.push(layer);
    Ok(used + plays)
}


pub(crate) struct Diagnostic {
    pub(crate) line: usize, // zero means no reliable recipe position
    pub(crate) field: &'static str,
    pub(crate) reason: &'static str,
    pub(crate) resource: Option<String>,
}

impl Diagnostic {
    pub(crate) fn new(line: usize, field: &'static str, reason: &'static str) -> Self {
        Self { line, field, reason, resource:None }
    }

    pub(crate) fn with_scoped_audio(mut self, name:&str) -> Self {
        // Only an admitted authored basename may leave the workspace.
        if crate::file_open::source_name(name) { self.resource=Some(name.to_string()); }
        self
    }

    pub(crate) fn layer(line: usize, reason: &'static str) -> Self {
        let field = match reason {
            "invalid gain" => "gain",
            "invalid pan" => "pan",
            "gain must be -4000..4000 and pan -1000..1000" => "gain/pan",
            "invalid cue reference" | "unknown cue; define cue NAME FRAME before using @NAME"
                | "expected start frame or @NAME" | "start frame outside mix" => "start",
            "invalid fade-in" | "invalid fade-out" | "expected FADE or FADE_IN:FADE_OUT"
                | "fades overlap or exceed clip length" | "expected fade" => "fade",
            "expected anchor=SOURCE_FRAME[:SOURCE_RATE]" | "duplicate layer anchor"
                | "invalid anchor source rate" | "invalid anchor source frame" | "anchor requires one layer play"
                | "anchor source rate does not match the opened source" | "anchor must lie inside the source range"
                | "anchor has no rendered sample inside the layer" | "anchor places the layer before frame zero"
                | "layer start and crop no longer align to anchor" => "anchor",
            "expected protect=PRE:POST" | "invalid protect span" | "duplicate layer protect"
                | "protect requires a layer anchor" | "protected anchor span crosses a crop, fade or crossfade" => "protect",
            "source out must be greater than in" | "source range outside recording or empty" => "in/out",
            "sample-rate mismatch; add resample to the layer" | "resampled clip exceeds frame limit" => "resample",
            "xfade must equal the exact overlap with preceding layer"
                | "xfade needs a preceding layer" | "xfade requires both layers on the same bus"
                | "xfade starts before preceding layer" | "xfade requires a preceding audio layer, not a note" => "xfade",
            "expected 1..128 total layer plays" | "layer plays do not fit mix duration"
                | "layer plays exceed mixer budget" => "plays",
            "loop seams and fades cannot overlap within a play"
                | "seam needs repeated plays and at least two overlapping frames"
                | "seam requires repeated plays and must be shorter than one play" => "seam",
            "expected bus=NAME" | "duplicate layer bus" | "define a layer's bus before using it" => "bus",
            _ => "layer",
        };
        Self::new(line, field, reason)
    }
}


pub fn parse(source: &str, assets: &Path) -> Result<Recipe, &'static str> {
    parse_limited(source, assets, MAX_LAYERS, MAX_EVENTS, routing::DENSE_BUSES).map_err(|error| error.reason)
}


pub(crate) fn parse_stream(source: &str, assets: &Path) -> Result<Recipe, Diagnostic> {
    let capacity = crate::stream::SCHEDULE_CAPACITY;
    parse_limited(source, assets, capacity, capacity, routing::MAX_BUSES)
}


fn parse_limited(source: &str, assets: &Path, max_plays: usize, max_events: usize, max_buses: usize) -> Result<Recipe, Diagnostic> {
    let mut recipe = Recipe { rate: 0, frames: 0, layers: Vec::new(), cues: Vec::new(), buses: routing::new(), bend_points: 0 };
    let mut instruments = instrument::Bank::new();
    let mut score = crate::score::Score::new();
    let mut sections = BTreeMap::new();
    let mut presets = Vec::new();
    let mut curves = Vec::new();
    let mut send_budget = crate::graph::MAX_STREAM_EFFECT_STATE;
    let mut header = false;
    let mut used = 0;
    let mut notes = 0;
    let mut after_pending_note = false;
    for (number, line) in source.lines().enumerate() {
        let words: Vec<&str> = line.split_whitespace().collect();
        if words.is_empty() || words[0].starts_with("#") { continue; }
        let parsed = (|| -> Result<(), &'static str> {
            match words[0] {
            "mix" => {
                if header || words.len() != 3 { return Err("expected a single mix RATE FRAMES header"); }
                recipe.rate = words[1].parse::<u32>().map_err(|_| "invalid sample rate")?;
                recipe.frames = words[2].parse::<usize>().map_err(|_| "invalid frame count")?;
                if recipe.rate < 8000 || recipe.rate > 96000 || recipe.frames == 0 || recipe.frames > MAX_FRAMES {
                    return Err("unsupported sample rate or duration");
                }
                header = true;
            }
            "bus" if header => routing::add_bus(&mut recipe.buses, &words, max_buses)?,
            "curve" if header && words.get(2)==Some(&"unit=tick") => {
                let rate=recipe.rate;
                routing::add_tick_curve(&mut curves,&words,recipe.frames,|tick|score.anchor_frame(tick,rate))?;
            },
            "curve" if header => routing::add_curve(&mut curves, &words, recipe.frames)?,
            "send" if header => routing::add_send(&mut recipe.buses, &curves, &words, &mut send_budget)?,
            "effect" if header && words.get(2) == Some(&"preset") => {
                crate::preset::add(&mut presets, &mut recipe.buses, &curves, &words, recipe.frames, assets)?;
            }
            "effect" if header => routing::add_effect(&mut recipe.buses, &curves, &words, recipe.frames)?,
            "clock" if header => score.clock(&words, number + 1)?,
            "tempo" if header => score.tempo(&words)?,
            "cue" if header => define_cue(&mut recipe, &words, &mut score)?,
            "instrument" if header => instrument::define(&mut instruments, &words, assets)?,
            "section" | "take" | "select" if header => section_line(&mut sections,&words,number + 1)?,
            "pattern" if header => {
                let mut replaced=["";6];
                let (placement,span): (&[&str],Option<TakeSpan>) = if let Some(name) = take_placement(&words)? {
                    let (path,span)=resolve_take(&mut sections,name)?;
                    // Replace only the basename, preserving the original clock, origin,
                    // instrument alias and bus through the usual placement parser.
                    replaced[..words.len()].copy_from_slice(&words);
                    replaced[2]=path;
                    (&replaced[..words.len()],Some(span))
                } else { (&words,None) };
                if placement.get(3).map_or(false, |value| value.starts_with("tick=")) {
                    notes += score.place(&instruments,&recipe,placement,number+1,assets,max_events-used-notes,span)?;
                    after_pending_note=true;
                } else {
                    notes += crate::pattern::place(&mut instruments,&mut recipe,placement,number+1,assets,max_events-used-notes,span)?;
                    score.bind(placement[1],false)?;
                    after_pending_note=false;
                }
            }
            "note" if header => {
                instrument::play(&mut instruments, &mut recipe, &words, number + 1,0)?;
                score.bind(words[1], false)?;
                after_pending_note = false;
                notes += 1;
            }
            "transition" if header => {
                if words.len()!=9 || !words[8].starts_with("bus=") {
                    return Err("expected transition INSTRUMENT FROM TO ARRIVAL GAIN PAN FADE bus=BUS");
                }
                let take=instruments.transition(words[1],words[2],words[3])?;
                let arrival=if let Some(tick)=words[4].strip_prefix("tick=") {
                    score.cue(tick,recipe.rate,recipe.frames)?
                } else { start_frame(&recipe,words[4])? };
                // Select the first mix sample not before the declared source
                // marker, then emit one ordinary clip through add_layer.
                let lead=crate::resample::convert_count(take.arrival-take.first,take.rate,recipe.rate)?;
                let play=crate::resample::convert_count(take.end-take.first,take.rate,recipe.rate)?;
                if lead>=play { return Err("recorded transition arrival is outside the rendered source span at this rate"); }
                let start=arrival.checked_sub(lead).ok_or("recorded transition starts before frame zero")?.to_string();
                let first=format!("in={}",take.first);
                let end=format!("out={}",take.end);
                let authored=["layer",take.path.as_str(),start.as_str(),words[5],words[6],words[7],
                              first.as_str(),end.as_str(),words[8],"resample"];
                let length=if take.rate==recipe.rate {9} else {10};
                used=add_layer(&mut recipe,&authored[..length],used,number+1,after_pending_note,max_plays,Some(take.rate))?;
                after_pending_note=false;
            }
            "layer" if header => {
                used = add_layer(&mut recipe, &words, used, number + 1, after_pending_note, max_plays, None)?;
                after_pending_note = false;
            }
            _ if !header => return Err("expected mix RATE FRAMES before bus, curve, effect, cue or layer"),
            _ => return Err("unknown recipe command"),
            }
            if used + notes > max_events {
                return Err(if max_events == MAX_EVENTS { "too many notes and layer plays (maximum 512)" }
                           else { "expanded score exceeds schedule memory budget" });
            }
            Ok(())
        })();
        parsed.map_err(|reason| {
            let line = number + 1;
            match words[0] {
                "instrument" if header => Diagnostic::new(line, "instrument", reason),
                "note" if header => Diagnostic::new(line, "note", reason),
                "pattern" if header && words.get(2).map_or(false, |value| value.starts_with("take=")) =>
                    Diagnostic::new(line, "section take", reason),
                "pattern" if header && words.get(3).map_or(false, |value| value.starts_with("tick=")) => Diagnostic::new(line, "pattern", reason),
                "section" | "take" | "select" if header => Diagnostic::new(line, "section take", reason),
                "pattern" if header => Diagnostic::new(line, "note", reason),
                "clock" if header => Diagnostic::new(line, "clock", reason),
                "tempo" if header => Diagnostic::new(line, "tempo", reason),
                "transition" if header => Diagnostic::new(line, "recorded transition", reason),
                "layer" if header => Diagnostic::layer(line, reason),
                "mix" => Diagnostic::new(line, match reason {
                    "invalid sample rate" => "rate",
                    "invalid frame count" => "frames",
                    _ => "mix",
                }, reason),
                "cue" if header => Diagnostic::new(line, "cue", reason),
                "effect" if header => Diagnostic::new(line, "effect", reason),
                "curve" if header => Diagnostic::new(line, "curve", reason),
                "bus" if header => Diagnostic::new(line, "bus", reason),
                _ => Diagnostic::new(line, "recipe", reason),
            }
        })?;
    }
    if !header { return Err(Diagnostic::new(0, "mix", "missing mix header")); }
    if let Some(line)=sections.values().filter(|s| !s.placed).map(|s| s.line).min() {
        return Err(Diagnostic::new(line,"section take","each declared take section needs one placement"));
    }
    score.finish(&mut instruments, &mut recipe)?;
    Ok(recipe)
}
