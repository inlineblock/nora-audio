// Reusable musical notes. Literal-frame placements supply one local tempo;
// tick placements use the session score clock. Use one instrument resolver.
use crate::{audio, instrument, library, recipe};
use std::path::Path;


pub(crate) struct Pattern {
    pub(crate) ticks: u64,
    pub(crate) notes: Vec<(u64, u8, u8, u64)>,
    pub(crate) bends: Vec<Option<String>>,
    pub(crate) amps: Vec<Option<String>>,
}

fn number(word: &str, min: u64, max: u64) -> Result<u64, &'static str> {
    word.parse::<u64>().ok().filter(|v| *v >= min && *v <= max).ok_or("pattern value out of range")
}

pub(crate) fn parse(text: &str) -> Result<Pattern, &'static str> {
    let mut pattern = Pattern { ticks: 0, notes: Vec::new(), bends: Vec::new(), amps: Vec::new() };
    for line in text.lines() {
        let words: Vec<&str> = line.split_whitespace().collect();
        if words.is_empty() || words[0].starts_with('#') { continue; }
        match words.as_slice() {
            ["pattern","1",ppq] if pattern.ticks == 0 => pattern.ticks = number(ppq, 1, 9600)?,
            ["note",at,key,v,duration,..] if pattern.ticks > 0 && words.len() <= 7 => {
                if pattern.notes.len() >= audio::MAX_EVENTS { return Err("pattern exceeds event budget"); }
                let tick = number(at, 0, 100_000_000)?;
                if pattern.notes.last().map_or(false, |prev| prev.0 > tick) { return Err("pattern notes must be in time order"); }
                pattern.notes.push((tick, number(key,0,127)? as u8, number(v,1,127)? as u8,
                                    number(duration,1,100_000_000)?));
                let mut bend = None;
                let mut amp = None;
                for option in &words[5..] {
                    if let Some(contour) = option.strip_prefix("bend=") {
                        if bend.is_some() { return Err("duplicate note bend"); }
                        let _ = crate::pitch::Curve::read(contour)?;
                        bend = Some((*option).to_string());
                    } else if let Some(contour) = option.strip_prefix("amp=") {
                        if amp.is_some() { return Err("duplicate note amplitude"); }
                        let _ = crate::note_amp::Authored::read(contour, crate::pitch::progress)?;
                        amp = Some((*option).to_string());
                    } else { return Err("expected bend=PERCENT:CENTS,... or amp=PERCENT:MILLI,..."); }
                }
                pattern.bends.push(bend);
                pattern.amps.push(amp);
            }
            _ => return Err("expected pattern 1 TICKS_PER_BEAT then note TICK KEY VELOCITY DURATION_TICKS [bend=PERCENT:CENTS,...] [amp=PERCENT:MILLI,...]"),
        }
    }
    if pattern.notes.is_empty() { return Err("empty pattern"); }
    Ok(pattern)
}


pub(crate) fn place(instruments: &mut instrument::Bank, session: &mut recipe::Recipe,
                    words: &[&str], line: usize, assets: &Path, remaining: usize,
                    span: Option<recipe::TakeSpan>) -> Result<usize, &'static str> {
    if !(words.len() == 5 || (words.len() == 6 && words[5].starts_with("bus=")))
        || !crate::file_open::scoped_name(words[2], ".norn") {
        return Err("expected pattern INSTRUMENT FILE.norn START BPM [bus=NAME]");
    }
    let start = recipe::start_frame(session, words[3])?;
    let bpm = number(words[4], 20, 400)?;
    let bytes = library::read(assets, words[2], 32*1024)?;
    let pattern = parse(library::source(&bytes)?)?;
    if pattern.notes.len() > remaining { return Err("pattern exceeds remaining event budget"); }
    let scale = session.rate as u64 * 60;
    let denominator = bpm * pattern.ticks;
    let frame = |tick: u64| ((tick * scale + denominator/2) / denominator) as usize;
    let section = if let Some(s) = span {
        s.check_ppq(pattern.ticks)?;
        let limit = frame(s.end);
        if limit<=frame(s.start) || limit>session.frames-start {
            return Err("take section must span at least one frame inside the mix");
        }
        Some((start+frame(s.start),limit))
    } else { None };
    for (i, &(at, key, velocity, length)) in pattern.notes.iter().enumerate() {
        if let Some(s) = span { s.check_gate(at,length)?; }
        let offset = frame(at);
        let event_frames = (frame(at+length)-offset).max(1);
        if section.map_or(false,|(_,end)| offset+event_frames>end) {
            return Err("selected take note or gate crosses its section end after frame rounding");
        }
        // Keep authored time until note planning clips playback to the mix.
        let duration = event_frames.min(audio::MAX_FRAMES);
        play_note(instruments, session, words[1], start + offset, key, velocity, duration, words.get(5).copied(), pattern.bends[i].as_ref().map(|s| s.as_str()),
            pattern.amps[i].as_ref().map(|s| s.as_str()), line,section.map_or(0,|(floor,_)|floor as u32))?;
    }
    Ok(pattern.notes.len())
}

pub(crate) fn play_note(instruments: &mut instrument::Bank, session: &mut recipe::Recipe,
                        name: &str, frame: usize, key: u8, velocity: u8, duration: usize,
                        bus: Option<&str>, bend: Option<&str>, amp: Option<&str>, line: usize, section_floor:u32) -> Result<(), &'static str> {
    let when = frame.to_string();
    let midi = key.to_string();
    let strike = velocity.to_string();
    let gate = format!("duration={}", duration);
    let mut values = ["note", name, &when, &midi, &strike, &gate, "", "", ""];
    let mut count = 6;
    if let Some(bus) = bus { values[count] = bus; count += 1; }
    if let Some(bend) = bend { values[count] = bend; count += 1; }
    if let Some(amp) = amp { values[count] = amp; count += 1; }
    instrument::play(instruments, session, &values[..count], line,section_floor)
}
