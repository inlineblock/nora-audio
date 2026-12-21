// Instruments compile to ordinary Nora layers. Only pitch and the note gate
// need the recording's header, including the clock for a marked attack.
use crate::{audio, effects, file_open, note_amp, pitch, recipe, routing, sustain, voice};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

// File-backed maps use the existing session-planning metadata envelope.
// Individual declarations and returned metadata stay independently bounded.
pub(crate) const MAX_BYTES: usize = crate::stream::PLAN_METADATA_BYTES;
pub(crate) const LINE_BYTES: usize = 4096;
pub(crate) const INSPECT_ZONES: usize = 64;
const INSPECT_BYTES: usize = 16 * 1024;
const KEY_COUNT: usize = 128;

pub(crate) struct Note {
    semitones: i16,
    duration: usize,
    release: usize,
    choke_at: Option<usize>,
    pub(crate) synth: Option<voice::Strike>,
    pub(crate) sustain: Option<sustain::Loop>,
    acoustic_anchor: u32,
    section_floor: u32,
    bend: Option<pitch::Curve>,
    bend_duration: usize,
    amp: Option<note_amp::Authored>,
}

impl Note {
    pub(crate) fn authored_span(&self)->usize { self.bend_duration }
    pub(crate) fn acoustic_anchor(&self)->Option<(usize,usize)> {
        if self.acoustic_anchor==0 { None }
        else { Some((self.acoustic_anchor as usize,self.section_floor as usize)) }
    }
    // Equal temperament, nearest Q24 rate factor for -12 through +12.
    // Use the same integer clock and anti-aliasing filter as regular layers.
    pub(crate) fn source_clock(&self, rate: u32) -> Result<u32, &'static str> {
        const RATIOS: [u64; 25] = [
            8388608, 8887421, 9415894, 9975792, 10568984, 11197448, 11863283,
            12568711, 13316085, 14107901, 14946800, 15835583, 16777216,
            17774841, 18831788, 19951585, 21137968, 22394897, 23726566,
            25137421, 26632170, 28215802, 29893600, 31671166, 33554432,
        ];
        let ratio = RATIOS[(self.semitones + 12) as usize];
        let clock = ((rate as u64 * ratio + (1 << 23)) >> 24) as u32;
        if clock < 8000 || clock > 96000 { return Err("pitched rate outside 8000..96000 Hz; use a closer recording"); }
        Ok(clock)
    }

    // Loop notes use the event length as a held gate, not a fade that
    // eats the last part of it. The currently cycling sound falls away
    // after note-off on the same phase timeline; it never jumps to a tail.
    pub(crate) fn bend_clock(&self, clock: u32) -> Result<Option<pitch::Clock>, &'static str> {
        if let Some(curve) = &self.bend {
            let hold = self.choke_at.unwrap_or(self.duration).min(self.duration);
            Ok(Some(pitch::Clock::new(curve, clock, self.bend_duration, hold)?))
        } else { Ok(None) }
    }

    pub(crate) fn amp_clock(&self, natural_hold: usize) -> Result<Option<note_amp::Prepared<effects::Automation>>, &'static str> {
        if let Some(amp) = &self.amp {
            let hold = self.choke_at.unwrap_or(self.duration).min(self.duration).min(natural_hold);
            Ok(Some(amp.prepare(self.bend_duration, hold, |points| {
                effects::scalar_automation_through(points, 4000, audio::MAX_FRAMES,
                    "note amplitude requires in-range frames and gain 0..4000 milli")
            })?))
        } else { Ok(None) }
    }

    pub(crate) fn held_gate(&self, available: usize, rate: u32) -> (usize, usize) {
        let mut hold = self.duration.min(available);
        let mut end = hold + self.release.min(available - hold);
        if let Some(choke) = self.choke_at {
            hold = hold.min(choke);
            end = end.min(choke.saturating_add((rate as usize * 3 + 500) / 1000 + 1));
        }
        (end, end - hold)
    }

    pub(crate) fn gate(&self, natural: usize, rate: u32) -> (usize, usize) {
        let mut length = natural.min(self.duration);
        let release = self.synth.as_ref().map_or(self.release, |model| model.release(rate));
        let mut fade = if length < natural { release.min(length - 1) } else { 0 };
        if let Some(at) = self.choke_at {
            if at < length {
                // Never move the start of a release later, which could make
                // an already fading note suddenly jump back to full volume.
                let start = (length - 1 - fade).min(at);
                length = length.min(at + (rate as usize * 3 + 500) / 1000 + 1);
                fade = length - 1 - start;
            }
        }
        (length, fade)
    }
}


struct Take {
    path: String,
    gain: i64,
    release: Option<usize>,
    sustain: Option<sustain::Loop>,
    acoustic_anchor: u32,
}


struct Zone {
    lo: u8, hi: u8, root: u8,
    soft: u8, hard: u8,
    choke: usize,
    takes: Vec<Take>,
    has_anchors:bool,
    next: usize,
}


pub(crate) struct RecordedTransition {
    pub(crate) path: String,
    pub(crate) rate: u32,
    pub(crate) first: usize,
    pub(crate) arrival: usize,
    pub(crate) end: usize,
}


pub(crate) struct Instrument {
    recorded: bool,
    zones: Vec<Zone>,
    transitions: BTreeMap<(u8,u8),RecordedTransition>,
    keys: Vec<Vec<usize>>,
    metadata_bytes: usize,
    model: Option<voice::Model>,
    strikes: u32,
    last: [Option<usize>; 128],
}

fn midi(word: &str) -> Result<u8, &'static str> {
    word.parse::<u8>().ok().filter(|key| *key < 128).ok_or("MIDI keys must be 0..127")
}

fn velocity(word: &str) -> Result<u8, &'static str> {
    word.parse::<u8>().ok().filter(|v| *v > 0 && *v < 128).ok_or("velocity must be 1..127")
}

fn option<'a>(word: &'a str) -> Result<(&'a str, &'a str), &'static str> {
    let mut parts = word.split('=');
    let key = parts.next().ok_or("expected key=value")?;
    let value = parts.next().ok_or("expected key=value")?;
    if value.is_empty() || parts.next().is_some() { return Err("expected key=value"); }
    Ok((key, value))
}

fn frames(word: &str) -> Result<usize, &'static str> {
    word.parse::<usize>().ok().filter(|n| *n <= audio::MAX_FRAMES).ok_or("invalid instrument frame count")
}

fn spend(left: &mut usize, bytes: usize) -> Result<(), &'static str> {
    *left=left.checked_sub(bytes).ok_or("instrument metadata exceeds planning memory budget")?;
    Ok(())
}

fn key_partition(indices: &[usize], zones: &[Zone], floor: u8) -> usize {
    indices.partition_point(|id| zones[*id].hard<floor)
}

fn pair(from: &str, to: &str) -> Result<(u8,u8), &'static str> {
    let order=(midi(from)?,midi(to)?);
    if order.0==order.1 { return Err("a recorded transition needs two distinct MIDI keys"); }
    Ok(order)
}

fn add_transition(bank: &mut Instrument, left: &mut usize, words: &[&str]) -> Result<(), &'static str> {
    if words.len()!=8 || !file_open::source_name(words[3]) {
        return Err("expected transition FROM TO FILE RATE IN ARRIVAL OUT with a scoped WAV or FLAC");
    }
    let order=pair(words[1],words[2])?;
    let rate=words[4].parse::<u32>().ok().filter(|v|(8000..=96000).contains(v))
        .ok_or("invalid recorded transition source rate")?;
    let first=frames(words[5])?;
    let arrival=frames(words[6])?;
    let end=frames(words[7])?;
    if first>=arrival || arrival>=end { return Err("recorded transition needs IN < ARRIVAL < OUT in source frames"); }
    if bank.transitions.contains_key(&order) { return Err("duplicate ordered recorded transition"); }
    let bytes=3*core::mem::size_of::<((u8,u8),RecordedTransition)>()+2*words[3].len()+96;
    spend(left,bytes)?;
    bank.transitions.insert(order,RecordedTransition {path:words[3].to_string(),rate,first,arrival,end});
    Ok(())
}

fn add_zone(bank: &mut Instrument, left: &mut usize, words: &[&str]) -> Result<(), &'static str> {
    if words.len() < 7 || words[0] != "zone" {
        return Err("expected zone KEY_MIN KEY_MAX ROOT VELOCITY_MIN VELOCITY_MAX FILE");
    }
    let lo = midi(words[1])?;
    let hi = midi(words[2])?;
    let root = midi(words[3])?;
    let soft = velocity(words[4])?;
    let hard = velocity(words[5])?;
    if lo > hi || soft > hard || lo.abs_diff(root) > 12 || hi.abs_diff(root) > 12 {
        return Err("invalid zone range; use ordered bounds within an octave of root");
    }
    if !file_open::source_name(words[6]) { return Err("zone needs a scoped .wav or .flac basename"); }
    let mut gain = None;
    let mut release = None;
    let mut choke = None;
    let mut looped = None;
    let mut anchor = None;
    for word in &words[7..] {
        let (key, value) = option(word)?;
        match key {
            "gain" if gain.is_none() => gain = Some(value.parse::<i64>().ok()
                .filter(|n| *n >= 0 && *n <= 4000).ok_or("zone gain must be 0..4000")?),
            "release" if release.is_none() => release = Some(frames(value)?),
            "anchor" if anchor.is_none() => anchor = Some(frames(value)
                .map_err(|_| "acoustic anchor must be a nonnegative source frame")? as u32),
            "loop" if looped.is_none() => {
                let mut parts = value.split(':');
                let begin = frames(parts.next().ok_or("loop needs START:END[:CROSSFADE]")?)?;
                let end = frames(parts.next().ok_or("loop needs START:END[:CROSSFADE]")?)?;
                let blend = if let Some(part) = parts.next() { Some(frames(part)?) } else { None };
                if parts.next().is_some() { return Err("loop needs START:END[:CROSSFADE]"); }
                looped = Some(sustain::Loop::valid(begin, end, blend)?);
            }
            "choke" if choke.is_none() => choke = Some(value.parse::<usize>().ok()
                .filter(|n| *n > 0 && *n < 128).ok_or("choke group must be 1..127")?),
            _ => return Err("unknown or duplicate zone option; use gain, release, choke, loop or anchor"),
        }
    }
    let choke = choke.unwrap_or(0);
    if bank.keys.is_empty() {
        spend(left,KEY_COUNT*2*core::mem::size_of::<Vec<usize>>())?;
        bank.keys=(0..KEY_COUNT).map(|_|Vec::new()).collect();
    }
    let mut alternate=None;
    // The key domain is fixed and a valid zone is at most 25 keys wide.
    // Each velocity list is disjoint, sorted and at most 127 intervals.
    for key in lo as usize..=hi as usize {
        let intervals=&bank.keys[key];
        if let Some(&at)=intervals.get(key_partition(intervals,&bank.zones,soft)) {
            let zone=&bank.zones[at];
            if hard<zone.soft { continue; }
            if (lo,hi,root,soft,hard,choke)!=(zone.lo,zone.hi,zone.root,zone.soft,zone.hard,zone.choke)
                || alternate.map_or(false, |prior|prior!=at) {
                return Err("overlapping instrument zones; alternate takes need identical key, root, velocity and choke");
            }
            alternate=Some(at);
        }
    }
    // Charge up-front for live paths, entries and conservative Vec spare
    // capacity rather than treating 257 short rows like 257 loaded samples.
    spend(left,2*core::mem::size_of::<Take>()+2*words[6].len())?;
    let acoustic_anchor=anchor.unwrap_or(0);
    let take=Take { path:words[6].to_string(),gain:gain.unwrap_or(1000),release,sustain:looped,acoustic_anchor };
    if let Some(at)=alternate {
        bank.zones[at].has_anchors|=acoustic_anchor!=0;
        bank.zones[at].takes.push(take);
        return Ok(());
    }
    spend(left,2*core::mem::size_of::<Zone>()+
        2*(hi as usize-lo as usize+1)*core::mem::size_of::<usize>())?;
    let index=bank.zones.len();
    for key in lo as usize..=hi as usize {
        let slot=key_partition(&bank.keys[key],&bank.zones,soft);
        bank.keys[key].insert(slot,index);
    }
    bank.zones.push(Zone { lo,hi,root,soft,hard,choke,takes:vec![take],has_anchors:acoustic_anchor!=0,next:0 });
    Ok(())
}


pub(crate) struct Parser {
    bank: Instrument, declared: bool, initial: usize, left: usize, source_bytes: usize,
}

impl Parser {
    pub(crate) fn new(limit: usize) -> Result<Self,&'static str> {
        let mut left=limit;
        spend(&mut left,core::mem::size_of::<Instrument>())?;
        Ok(Self { bank:Instrument { recorded:false,zones:Vec::new(),transitions:BTreeMap::new(),keys:Vec::new(),metadata_bytes:0,
            model:None,strikes:0,last:[None;KEY_COUNT] }, declared:false,initial:limit,left,source_bytes:0 })
    }

    pub(crate) fn line(&mut self, raw:&[u8]) -> Result<(),&'static str> {
        if raw.len()>LINE_BYTES { return Err("instrument line exceeds bounded 4096-byte declaration"); }
        self.source_bytes=self.source_bytes.checked_add(raw.len())
            .filter(|n|*n<=MAX_BYTES).ok_or("instrument source exceeds planning metadata budget")?;
        let words:Vec<&str>=crate::library::source(raw)?.split_whitespace().collect();
        if words.is_empty() || words[0].starts_with("#") { return Ok(()); }
        if !self.declared {
            self.bank.recorded=match words.as_slice() {
                ["instrument","1"] | ["instrument","1","dynamics=linear"]=>false,
                ["instrument","1","dynamics=recorded"]=>true,
                _=>return Err("expected instrument 1 [dynamics=linear|recorded]"),
            };
            self.declared=true;
            return Ok(());
        }
        if words[0]=="voice" {
            if !self.bank.transitions.is_empty() { return Err("cannot mix a synth voice with recorded transitions"); }
            if self.bank.model.is_some() || !self.bank.zones.is_empty() || self.bank.recorded {
                return Err("voice needs one model, with linear dynamics and no samples");
            }
            let model=voice::Model::parse(&words)?;
            spend(&mut self.left,model.retained_profile_bytes())?;
            self.bank.model=Some(model);
            return Ok(());
        }
        if words[0]=="transition" {
            if self.bank.model.is_some() { return Err("cannot mix a synth voice with recorded transitions"); }
            return add_transition(&mut self.bank,&mut self.left,&words);
        }
        if self.bank.model.is_some() { return Err("cannot mix voice and recorded zones"); }
        add_zone(&mut self.bank,&mut self.left,&words)
    }

    pub(crate) fn finish(mut self) -> Result<Instrument,&'static str> {
        if self.bank.zones.is_empty() && self.bank.transitions.is_empty() && self.bank.model.is_none() {
            return Err("instrument needs at least one zone, a recorded transition, or a voice");
        }
        self.bank.metadata_bytes=self.initial-self.left;
        Ok(self.bank)
    }
}


fn read_with_budget(assets: &Path, name: &str, remaining: usize,
                    remaining_source: &mut usize) -> Result<Instrument,&'static str> {
    if !file_open::instrument_name(name) { return Err("expected a scoped .nori basename"); }
    let file=std::fs::OpenOptions::new().read(true).custom_flags(file_open::read_flags(false)?)
        .open(assets.join(name).as_path()).map_err(|_|"cannot open instrument file")?;
    let metadata=file.metadata().map_err(|_|"cannot inspect instrument file")?;
    if !metadata.file_type().is_file() || metadata.len()>MAX_BYTES as u64 {
        return Err("instrument must be a regular file within the planning metadata budget");
    }
    if metadata.len() > *remaining_source as u64 {
        return Err("instrument declarations exceed cumulative source byte limit");
    }
    // Retained map allocation and raw text work are separate. Count every
    // streamed byte (including comments) even when a name is reused by
    // independent aliases. One lookahead detects a concurrently grown input.
    let cap = *remaining_source;
    parse_stream(file.take(cap as u64 + 1),remaining,|raw| {
        if raw.len() > *remaining_source {
            return Err("instrument declarations exceed cumulative source byte limit");
        }
        *remaining_source -= raw.len();
        Ok(())
    })
}

pub(crate) fn parse_stream(input: impl Read, remaining:usize, mut observe:impl FnMut(&[u8])->Result<(),&'static str>) -> Result<Instrument,&'static str> {
    let mut reader=BufReader::new(input);
    let mut parser=Parser::new(remaining)?;
    let mut line=Vec::new();
    loop {
        line.clear();
        let n=(&mut reader).take((LINE_BYTES+1) as u64).read_until(b'\n',&mut line)
            .map_err(|_|"cannot read instrument declaration")?;
        if n==0 { break; }
        if n>LINE_BYTES { return Err("instrument line exceeds bounded 4096-byte declaration"); }
        parser.line(&line)?;
        observe(&line)?;
    }
    parser.finish()
}


pub(crate) fn read_versioned(assets: &Path, name:&str) -> Result<(Instrument,usize,u64),&'static str> {
    if !file_open::instrument_name(name) { return Err("expected a scoped .nori basename"); }
    crate::library::read_versioned_source(assets,name,MAX_BYTES,|file,hash|
        parse_stream(file,MAX_BYTES,|line| { *hash=crate::library::digest_more(*hash,line); Ok(()) }))
}

// CLI and MCP use the same opened-file snapshot, page bounds and revision fence.

pub(crate) fn inspect_page(assets:&Path, name:&str, offset:usize, limit:usize,
    expected:Option<&str>) -> Result<String,&'static str> {
    let (instrument,bytes,hash)=read_versioned(assets,name)?;
    let revision=format!("{:016x}",hash);
    if (offset!=0 || expected.is_some()) && expected!=Some(revision.as_str()) {
        return Err("missing or stale instrument revision; restart at offset 0");
    }
    let page=instrument.summary_page(offset,limit)?;
    let fields=page.strip_prefix('{').and_then(|s|s.strip_suffix('}')).ok_or("invalid instrument metadata")?;
    Ok(format!("{{\"bytes\":{},\"revision\":\"{}\",{}}}",bytes,revision,fields))
}

pub(crate) fn parse(text: &str) -> Result<Instrument,&'static str> {
    if text.len()>MAX_BYTES { return Err("instrument source exceeds planning metadata budget"); }
    let mut parser=Parser::new(MAX_BYTES)?;
    for line in text.as_bytes().split_inclusive(|b|*b==b'\n') { parser.line(line)?; }
    parser.finish()
}


pub(crate) struct Bank {
    instruments:BTreeMap<String,Instrument>,
    remaining:usize,
    remaining_source:usize,
}

impl Bank {
    pub(crate) fn new() -> Self {
        Self { instruments:BTreeMap::new(),remaining:MAX_BYTES,remaining_source:MAX_BYTES }
    }
    pub(crate) fn contains(&self,name:&str) -> bool { self.instruments.contains_key(name) }
    pub(crate) fn transition(&self, alias:&str, from:&str, to:&str) -> Result<&RecordedTransition,&'static str> {
        let instrument=self.instruments.get(alias).ok_or("define the transition instrument alias before use")?;
        let order=pair(from,to)?;
        instrument.transitions.get(&order).ok_or("no recording for this ordered transition on the instrument")
    }
}


pub(crate) fn define(bank:&mut Bank, words:&[&str], assets: &Path) -> Result<(),&'static str> {
    if words.len()!=3 { return Err("expected instrument NAME FILE.nori"); }
    let alias=words[1];
    if alias.len()>64 || !alias.as_bytes().iter().all(|b|b.is_ascii_alphanumeric() || *b==b'_' || *b==b'-') {
        return Err("instrument names use 1..64 ASCII letters, digits, underscore or hyphen");
    }
    if bank.contains(alias) { return Err("duplicate instrument name"); }
    let mut remaining=bank.remaining;
    spend(&mut remaining,2*alias.len()+2*core::mem::size_of::<String>()+128)?;
    let instrument=read_with_budget(assets,words[2],remaining,&mut bank.remaining_source)?;
    spend(&mut remaining,instrument.metadata_bytes)?;
    bank.instruments.insert(alias.to_string(),instrument);
    bank.remaining=remaining;
    Ok(())
}

impl Instrument {
    fn zone_at(&self,key:u8,strike:u8) -> Option<usize> {
        let intervals=self.keys.get(key as usize)?;
        let &id=intervals.get(key_partition(intervals,&self.zones,strike))?;
        if strike<self.zones[id].soft { None } else { Some(id) }
    }

    pub(crate) fn sources(&self) -> impl Iterator<Item=&str> {
        self.zones.iter().flat_map(|zone| zone.takes.iter().map(|take| take.path.as_str()))
            .chain(self.transitions.values().map(|take| take.path.as_str()))
            .chain(self.model.as_ref().and_then(|voice|voice.prepared_source()).map(|decl|decl.path()).into_iter())
    }

    fn zone_summary(zone:&Zone) -> String {
        let mut out=format!("{{\"keys\":[{},{}],\"root\":{},\"velocity\":[{},{}],\"takes\":{},\"choke\":{}",
            zone.lo,zone.hi,zone.root,zone.soft,zone.hard,zone.takes.len(),zone.choke);
        let mut first_loop=true;
        let mut more=false;
        for (i,take) in zone.takes.iter().enumerate() {
            if let Some(looped)=take.sustain {
                let field=format!("{{\"take\":{},\"start\":{},\"end\":{},\"crossfade\":{},\"release\":{}}}",
                    i,looped.begin,looped.end,looped.blend,
                    take.release.map_or("null".to_string(),|n|n.to_string()));
                if out.len()+field.len()+64>LINE_BYTES { more=true; break; }
                out.push_str(if first_loop { ",\"loops\":[" } else { "," });
                first_loop=false;
                out.push_str(&field);
            }
        }
        if !first_loop { out.push(']'); }
        if more { out.push_str(",\"loops_truncated\":true"); }
        if zone.has_anchors {
            let mut first=true;
            let mut truncated=false;
            for (i,take) in zone.takes.iter().enumerate() {
                if take.acoustic_anchor==0 { continue; }
                let field=format!("[{},{}]",i,take.acoustic_anchor);
                if out.len()+field.len()+64>LINE_BYTES { truncated=true; break; }
                out.push_str(if first { ",\"anchors\":[" } else { "," });
                first=false;
                out.push_str(&field);
            }
            if !first { out.push(']'); }
            if truncated { out.push_str(",\"anchors_truncated\":true"); }
        }
        out.push('}');
        out
    }

    pub(crate) fn summary_page(&self, offset:usize, limit:usize) -> Result<String,&'static str> {
        if !(1..=INSPECT_ZONES).contains(&limit) { return Err("instrument page limit must be 1..64"); }
        if let Some(model)=&self.model {
            if offset!=0 { return Err("synth voices have no zone pages"); }
            return Ok(model.summary());
        }
        let mut index=offset.min(self.zones.len());
        let end=index.saturating_add(limit).min(self.zones.len());
        let mut list=String::new();
        while index<end {
            let row=Self::zone_summary(&self.zones[index]);
            if list.len()+row.len()+1>INSPECT_BYTES { break; }
            if !list.is_empty() { list.push(','); }
            list.push_str(&row);
            index+=1;
        }
        let next=if index==self.zones.len() { "null".to_string() } else { index.to_string() };
        let transitions=if self.transitions.is_empty() { String::new() }
            else { format!(",\"transition_count\":{}",self.transitions.len()) };
        Ok(format!("{{\"instrument\":1,\"dynamics\":\"{}\",\"zone_count\":{},\"zones\":[{}],\"next_offset\":{}{}}}",
            if self.recorded { "recorded" } else { "linear" },self.zones.len(),list,next,transitions))
    }
}

pub(crate) fn play(
    bank: &mut Bank, recipe: &mut recipe::Recipe, words: &[&str], line: usize, section_floor:u32,
) -> Result<(), &'static str> {
    if words.len() < 5 { return Err("expected note NAME START MIDI VELOCITY"); }
    let instrument=bank.instruments.get_mut(words[1]).ok_or("define an instrument before playing it")?;
    let start = recipe::start_frame(recipe, words[2])?;
    let key = midi(words[3])?;
    let strike = velocity(words[4])?;
    let mut gain = None;
    let mut pan = None;
    let mut duration = None;
    let mut bend = None;
    let mut bend_seen = false;
    let mut amp = None;
    let mut amp_seen = false;
    let mut bus = None;
    for word in &words[5..] {
        let (field, value) = option(word)?;
        match field {
            "gain" if gain.is_none() => gain = Some(value.parse::<i64>().ok()
                .filter(|n| *n >= -4000 && *n <= 4000).ok_or("note gain must be -4000..4000")?),
            "pan" if pan.is_none() => pan = Some(value.parse::<i64>().ok()
                .filter(|n| *n >= -1000 && *n <= 1000).ok_or("note pan must be -1000..1000")?),
            "duration" if duration.is_none() => {
                let n = frames(value)?;
                if n == 0 { return Err("note duration must be positive"); }
                duration = Some(n);
            }
            "bend" if !bend_seen => {
                bend = pitch::Curve::read(value)?;
                bend_seen = true;
            }
            "amp" if !amp_seen => {
                amp = note_amp::Authored::read(value, pitch::progress)?;
                amp_seen = true;
            }
            "bus" if bus.is_none() => bus = Some(routing::find(&recipe.buses, value).ok_or("unknown note bus")?),
            _ => return Err("unknown or duplicate note option; use gain, pan, duration, bend, amp or bus"),
        }
    }
    if bend.is_some() && duration.is_none() { return Err("a bend needs an explicit note duration"); }
    if let Some(curve) = &bend {
        if curve.points() > pitch::POINT_BUDGET - recipe.bend_points { return Err("bend point memory budget exceeded"); }
        recipe.bend_points += curve.points();
    }
    if let Some(curve) = &amp {
        if duration.is_none() { return Err("non-unity note amplitude needs an explicit duration"); }
        if curve.count() > pitch::POINT_BUDGET - recipe.bend_points {
            return Err("note control point memory budget exceeded");
        }
        recipe.bend_points += curve.count();
    }
    if let Some(model) = &instrument.model {
        let model_strike = model.strike(key, strike, instrument.strikes)?;
        instrument.strikes += 1;
        let gain = audio::rounded_ratio(gain.unwrap_or(1000) * strike as i64, 127);
        if let Some(curve) = &amp { curve.validate_static_gain(gain)?; }
        let remaining = recipe.frames - start;
        recipe.layers.push(recipe::Layer {
            line, path: String::new(), bus: bus.unwrap_or(0), start, gain, pan: pan.unwrap_or(0),
            transition_source_rate: None, anchor: None,
            resample: false, source_in: 0, source_out: None, fade_in: 0, fade_out: 0,
            plays: 1, seam: 0, from_previous: false, required_end: None,
            note: Some(Note { semitones: 0, duration: duration.unwrap_or(remaining).min(remaining),
                release: 0, choke_at: None, synth: Some(model_strike), sustain: None, acoustic_anchor:0, section_floor:0, bend, bend_duration: duration.unwrap_or(remaining), amp }),
        });
        return Ok(());
    }
    let zone_id=instrument.zone_at(key,strike).ok_or("no instrument zone for this key and velocity")?;
    let zone=&mut instrument.zones[zone_id];
    let take = &zone.takes[zone.next];
    zone.next = (zone.next + 1) % zone.takes.len();
    let level = if instrument.recorded { 127 } else { strike as i64 };
    let gain = audio::rounded_ratio(gain.unwrap_or(1000) * take.gain * level, 127000);
    if gain < -4000 || gain > 4000 { return Err("combined instrument gain exceeds 4000"); }
    if let Some(curve) = &amp { curve.validate_static_gain(gain)?; }
    if zone.choke != 0 {
        if let Some(index) = instrument.last[zone.choke] {
            let previous = &mut recipe.layers[index];
            if start <= previous.start { return Err("write notes in each choke group in increasing time order"); }
            previous.note.as_mut().ok_or("invalid choke target")?.choke_at = Some(start - previous.start);
        }
        instrument.last[zone.choke] = Some(recipe.layers.len());
    }
    let remaining = recipe.frames - start;
    let note = Note {
        semitones: key as i16 - zone.root as i16,
        duration: duration.unwrap_or(remaining).min(remaining),
        release: take.release.unwrap_or((recipe.rate as usize + 100) / 200),
        choke_at: None,
        synth: None,
        sustain: take.sustain,
        acoustic_anchor:take.acoustic_anchor, section_floor,
        bend,
        bend_duration: duration.unwrap_or(remaining),
        amp,
    };
    recipe.layers.push(recipe::Layer {
        line, path: take.path.to_string(), bus: bus.unwrap_or(0), start, gain, pan: pan.unwrap_or(0),
        transition_source_rate: None, anchor: None,
        resample: true, source_in: 0, source_out: None, fade_in: 0, fade_out: 0,
        plays: 1, seam: 0, from_previous: false, required_end: None, note: Some(note),
    });
    Ok(())
}
