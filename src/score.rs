// A song clock determines placement, not mixing. Its notes still use the
// instrument resolver, so source selection, pitching and choke stay in one place.
use crate::{file_open, instrument, library, pattern, recipe, routing};
use std::collections::BTreeMap;
use std::mem::size_of;
use std::path::Path;

const MAX_TICK: u64 = 100_000_000;
const MAX_POINTS: usize = 128;
const PATTERN_CACHE_BYTES: usize = crate::stream::PLAN_METADATA_BYTES;

// Borrow authored file names; events retain integer slots into the one cache.
// Charge backing capacity, plus conservative vector/index overhead per key,
// before inserting. Raw source work is admitted independently of residency.
fn pattern_cache_bytes(pattern: &pattern::Pattern) -> usize {
    let vectors = pattern.notes.capacity() * size_of::<(u64, u8, u8, u64)>()
        + (pattern.bends.capacity() + pattern.amps.capacity()) * size_of::<Option<String>>();
    let expressions = pattern.bends.iter().chain(&pattern.amps)
        .filter_map(Option::as_ref).map(String::capacity).sum::<usize>();
    let bookkeeping = 4 * size_of::<pattern::Pattern>() + 16 * size_of::<(&str, usize)>();
    vectors + expressions + bookkeeping
}

struct Point {
    tick: u64,
    micros: u64,
    elapsed: u64, // sum(delta_ticks * micros_per_quarter)
}

struct Event<'a> {
    line: usize,
    name: &'a str,
    bus: Option<&'a str>,
    when: usize,
    section_floor:u32,
    duration: usize,
    key: u8,
    velocity: u8,
    bend_pattern: usize,
    bend_row: usize,
}


pub(crate) struct Score<'a> {
    ppq: u64,
    clock_line: usize,
    used: bool,
    points: Vec<Point>,
    patterns: Vec<pattern::Pattern>,
    pattern_ids: BTreeMap<&'a str, usize>,
    pattern_bytes_left: usize,
    pattern_source_left: usize,
    modes: Vec<(&'a str, bool)>,
    events: Vec<Event<'a>>,
}

pub(crate) fn tick(word: &str) -> Result<u64, &'static str> {
    word.parse::<u64>().ok().filter(|n| *n <= MAX_TICK).ok_or("ticks must be 0..100000000")
}

fn micros(word: &str) -> Result<u64, &'static str> {
    const ERR: &str = "tempo must be 20..400 BPM (up to 3 decimal places) or a period like 625000us";
    if let Some(us) = word.strip_suffix("us") {
        return us.parse::<u64>().ok().filter(|n| *n >= 150_000 && *n <= 3_000_000).ok_or(ERR);
    }
    let (integer, fraction) = word.split_once('.').unwrap_or((word, ""));
    if integer.is_empty() || integer.len() > 3 || fraction.len() > 3
        || (fraction.is_empty() && word.ends_with('.'))
        || !integer.bytes().all(|c| c.is_ascii_digit()) || !fraction.bytes().all(|c| c.is_ascii_digit()) {
        return Err(ERR);
    }
    let mut bpm = integer.parse::<u64>().map_err(|_| ERR)? * 1000;
    let mut digit = 100;
    for value in fraction.bytes() {
        bpm += (value - b'0') as u64 * digit;
        digit /= 10;
    }
    if bpm < 20_000 || bpm > 400_000 { return Err(ERR); }
    Ok((60_000_000_000 + bpm / 2) / bpm)
}

impl<'a> Score<'a> {
    pub(crate) fn new() -> Self {
        Self { ppq: 0, clock_line: 0, used: false, points: Vec::new(),
            patterns: Vec::new(), pattern_ids: BTreeMap::new(),
            pattern_bytes_left: PATTERN_CACHE_BYTES, pattern_source_left: PATTERN_CACHE_BYTES,
            modes: Vec::new(), events: Vec::new() }
    }

    pub(crate) fn clock(&mut self, words: &[&str], line: usize) -> Result<(), &'static str> {
        if words.len() != 2 || self.ppq != 0 { return Err("expected one clock TICKS_PER_QUARTER"); }
        self.ppq = words[1].parse::<u64>().ok().filter(|n| *n > 0 && *n <= 9600)
            .ok_or("clock ticks per quarter must be 1..9600")?;
        self.clock_line = line;
        Ok(())
    }

    pub(crate) fn tempo(&mut self, words: &[&str]) -> Result<(), &'static str> {
        if words.len() != 3 || self.ppq == 0 { return Err("define clock TICKS_PER_QUARTER, then tempo TICK BPM"); }
        if self.used { return Err("write the full tempo map before tick placements and cues (including tick curves)"); }
        if self.points.len() >= MAX_POINTS { return Err("too many tempo points (maximum 128)"); }
        let at = tick(words[1])?;
        let period = micros(words[2])?;
        let elapsed = match self.points.last() {
            None if at == 0 => 0,
            None => return Err("first tempo point must be at tick 0"),
            Some(prev) if prev.tick < at => prev.elapsed + (at - prev.tick) * prev.micros,
            _ => return Err("tempo points must have increasing ticks"),
        };
        self.points.push(Point { tick: at, micros: period, elapsed });
        Ok(())
    }

    // pattern_ticks are in a file's clock, not necessarily the song clock.
    // Integrate exactly in integer microseconds per quarter, retain the
    // tick fraction, and round only the final frame. For bounds: at most
    // 300M ticks * 9600 subdivisions * 3M us <= 8.64e18; the remainder times
    // 96k Hz fits because its denominator is at most 9600*9600*1M.
    fn frame(&self, position: u64, pattern_ticks: u64, resolution: u64, rate: u32) -> u64 {
        let numerator = position * resolution + pattern_ticks * self.ppq;
        let index = self.points.partition_point(|p| p.tick * resolution <= numerator) - 1;
        let point = &self.points[index];
        let elapsed = point.elapsed * resolution + (numerator - point.tick * resolution) * point.micros;
        let denominator = self.ppq * resolution * 1_000_000;
        let rate = rate as u64;
        elapsed / denominator * rate + ((elapsed % denominator) * rate + denominator / 2) / denominator
    }

    fn ready(&mut self) -> Result<(), &'static str> {
        if self.points.is_empty() { return Err("tick timing needs a clock and tempo at tick 0"); }
        self.used = true;
        Ok(())
    }

    // Beats address the same absolute project clock for notes, cues, and
    // automation. No second tempo parser, rounding rule, or render clock.
    pub(crate) fn anchor_frame(&mut self, value: &str, rate: u32) -> Result<u64, &'static str> {
        self.ready()?;
        Ok(self.frame(tick(value)?,0,1,rate))
    }

    pub(crate) fn cue(&mut self, value: &str, rate: u32, frames: usize) -> Result<usize, &'static str> {
        let at = self.anchor_frame(value,rate)?;
        if at >= frames as u64 { return Err("cue frame outside mix"); }
        Ok(at as usize)
    }

    pub(crate) fn bind(&mut self, name: &'a str, musical: bool) -> Result<(), &'static str> {
        if let Some(m) = self.modes.iter().find(|m| m.0 == name) {
            if m.1 != musical { return Err("use one timing mode per instrument alias; define another alias for frame notes"); }
        } else {
            self.modes.push((name, musical));
        }
        Ok(())
    }

    
    pub(crate) fn place(&mut self, instruments: &instrument::Bank, session: &recipe::Recipe,
                        words: &[&'a str], line: usize, assets: &Path, remaining: usize,
                        span: Option<recipe::TakeSpan>) -> Result<usize, &'static str> {
        if !(words.len() == 4 || (words.len() == 5 && words[4].starts_with("bus=")))
            || !file_open::scoped_name(words[2], ".norn") {
            return Err("expected pattern INSTRUMENT FILE.norn tick=N [bus=NAME]");
        }
        let at = tick(words[3].strip_prefix("tick=").ok_or("expected tick=N")?)?;
        if !instruments.contains(words[1]) { return Err("define an instrument before playing it"); }
        if let Some(bus) = words.get(4) {
            if routing::find(&session.buses, bus.strip_prefix("bus=").unwrap_or("")).is_none() { return Err("unknown note bus"); }
        }
        self.ready()?;
        self.bind(words[1], true)?;
        let name = words[2];
        let index = match self.pattern_ids.get(name) {
            Some(&index) => index,
            None => {
                if self.pattern_source_left == 0 { return Err("score patterns exceed source byte budget"); }
                let bytes = library::read(assets, name, 32 * 1024)?;
                let source_left = self.pattern_source_left.checked_sub(bytes.len())
                    .ok_or("score patterns exceed source byte budget")?;
                let pattern = pattern::parse(library::source(&bytes)?)?;
                if pattern.notes.len() > remaining { return Err("pattern exceeds remaining event budget"); }
                let bytes_left = self.pattern_bytes_left.checked_sub(pattern_cache_bytes(&pattern))
                    .ok_or("score patterns exceed planning metadata budget")?;
                let index = self.patterns.len();
                self.patterns.push(pattern);
                self.pattern_ids.insert(name, index);
                self.pattern_source_left = source_left;
                self.pattern_bytes_left = bytes_left;
                index
            }
        };
        let pattern = &self.patterns[index];
        if pattern.notes.len() > remaining { return Err("pattern exceeds remaining event budget"); }
        let section = if let Some(s) = span {
            s.check_ppq(pattern.ticks)?;
            let frame = self.frame(at,s.end,s.ppq,session.rate);
            let floor = self.frame(at,s.start,s.ppq,session.rate);
            if frame<=floor || frame>session.frames as u64 {
                return Err("take section must span at least one frame inside the mix");
            }
            Some((floor as u32,frame))
        } else { None };
        for (row, &(offset, key, velocity, length)) in pattern.notes.iter().enumerate() {
            if let Some(s) = span { s.check_gate(offset,length)?; }
            let when = self.frame(at, offset, pattern.ticks, session.rate);
            if when >= session.frames as u64 { return Err("start frame outside mix"); }
            let end = self.frame(at, offset + length, pattern.ticks, session.rate);
            if section.map_or(false, |(_,boundary)| when+(end-when).max(1)>boundary) {
                return Err("selected take note or gate crosses its section end after frame rounding");
            }
            // Keep authored time until note planning clips playback to the mix.
            let duration = (end - when).max(1).min(crate::audio::MAX_FRAMES as u64) as usize;
            self.events.push(Event { line, name: words[1], bus: words.get(4).copied(),
                when: when as usize, section_floor:section.map_or(0,|(floor,_)|floor),
                duration, key, velocity, bend_pattern: index, bend_row: row });
        }
        Ok(pattern.notes.len())
    }

    pub(crate) fn finish(&mut self, instruments: &mut instrument::Bank,
                         session: &mut recipe::Recipe) -> Result<(), recipe::Diagnostic> {
        if self.ppq != 0 && self.points.is_empty() {
            return Err(recipe::Diagnostic::new(self.clock_line, "clock", "clock needs tempo at tick 0"));
        }
        // Stable sort: simultaneous events keep placement and pattern row order.
        // Only compact events are staged; no expanded text, PCM or repeat buffers.
        self.events.sort_by_key(|event| event.when);
        for event in &self.events {
            pattern::play_note(instruments, session, event.name, event.when, event.key, event.velocity,
                event.duration, event.bus,
                self.patterns[event.bend_pattern].bends[event.bend_row].as_ref().map(|x| x.as_str()),
                self.patterns[event.bend_pattern].amps[event.bend_row].as_ref().map(|x| x.as_str()),
                event.line,event.section_floor)
                .map_err(|reason| recipe::Diagnostic::new(event.line, "pattern", reason))?;
        }
        Ok(())
    }
}
