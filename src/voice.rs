// Native parameterized finite and held voices. Pure data and fixed-point sound math;
// no loader, executable, external dependency, or random system input.
use crate::{granular_plan, granular_source, held_profile, master, pitch, wavetable, wavetable_source};
use std::sync::Arc;
// Normalized phase-clock rate, not an audio resampling rate. A full octave still fits the shared clock.
pub(crate) const PHASE_RATE: u32 = 48_000;
pub(crate) const MAX_WORK: usize = 24_000_000;

#[derive(Clone, Copy)]
enum Kind { Pluck, Sub, Harmonic, Fm, Wavetable, Granular }

#[derive(Clone)]
enum HeldOscillator {
    Additive(Arc<held_profile::Profile>),
    Fm(held_profile::Operator),
    Wavetable(Arc<wavetable_source::Declaration>),
    Granular(Arc<granular_source::Declaration>),
}

#[derive(Clone)]
pub(crate) struct Model {
    kind: Kind, low: u8, high: u8, attack_ms: u32, decay_ms: u32, release_ms: u32,
    brightness: u32, variation: u32, seed: u32,
    oscillator: Option<HeldOscillator>,
    sustain_milli: u32,
}


pub(crate) struct Strike {
    model: Model, key: u8, velocity: u8, ordinal: u32,
}

impl Model {
    pub(crate) fn parse(words: &[&str]) -> Result<Self, &'static str> {
        let kind = match words.get(1) {
            Some(&"pluck") => Kind::Pluck,
            Some(&"sub") => Kind::Sub,
            Some(&"harmonic") => Kind::Harmonic,
            Some(&"fm") => Kind::Fm,
            Some(&"wavetable") => Kind::Wavetable,
            Some(&"granular") => Kind::Granular,
            _ => return Err("voice must be pluck, sub, harmonic, fm, wavetable or granular"),
        };
        let fm = matches!(kind, Kind::Fm);
        let additive = matches!(kind, Kind::Harmonic);
        let table_kind=matches!(kind,Kind::Wavetable);
        let grain_kind=matches!(kind,Kind::Granular);
        let held = fm || additive || table_kind || grain_kind;
        let mut grain_source=None;
        let mut grain_root=None;
        let mut grain_first=0;
        let mut grain_end=None;
        let mut grain_ms=80;
        let mut hop_ms=20;
        let mut grain_scan=None;
        let mut scatter_ms=0;
        let mut table=None;
        let mut cycle=None;
        let mut morph=None;
        let mut ratio_milli = 1000;
        let mut index_milli = 0;
        let mut model = Self { kind, low: 24, high: 84, attack_ms: if held { 14 } else { 3 },
            decay_ms: if held { 90 } else { 750 }, release_ms: if held { 120 } else { 20 },
            brightness: 500, variation: if held { 0 } else { 120 }, seed: 1,
            oscillator: None, sustain_milli: 720 };
        let mut set: u32 = 0;
        for word in &words[2..] {
            let (name, value) = word.split_once('=').ok_or("expected voice key=value")?;
            if additive && name == "partials" {
                if model.oscillator.is_some() { return Err("duplicate voice parameter"); }
                model.oscillator = Some(HeldOscillator::Additive(Arc::new(held_profile::Profile::read(value)?)));
                continue;
            }
            if table_kind && name=="table" {
                if table.is_some(){return Err("duplicate wavetable source");}
                table=Some(value);
                continue;
            }
            if table_kind && name=="morph" {
                if morph.is_some(){return Err("duplicate wavetable morph");}
                morph=Some(value);
                continue;
            }
            if grain_kind && name=="source" {
                if grain_source.is_some(){return Err("duplicate granular source");}
                grain_source=Some(value);
                continue;
            }
            if grain_kind && name=="scan_milli" {
                if grain_scan.is_some(){return Err("duplicate granular scan");}
                grain_scan=Some(value.parse::<i32>().map_err(|_|"granular scan_milli must be a signed integer")?);
                continue;
            }
            let n = value.parse::<u32>().map_err(|_| "voice values must be unsigned integers")?;
            let field = match name {
                "low" if (12..=96).contains(&n) => { model.low = n as u8; 1 },
                "high" if (12..=96).contains(&n) => { model.high = n as u8; 2 },
                "attack_ms" if (held && n > 0) || (1..=160).contains(&n) => { model.attack_ms = n; 4 },
                "decay_ms" if (held && n > 0) || (20..=3800).contains(&n) => { model.decay_ms = n; 8 },
                "release_ms" if (held && n > 0) || (2..=240).contains(&n) => { model.release_ms = n; 16 },
                "brightness" if !held && n <= 1000 => { model.brightness = n; 32 },
                "sustain_milli" if held && n <= 1000 => { model.sustain_milli = n; 256 },
                "ratio_milli" if fm && n > 0 && n <= u16::MAX as u32 => { ratio_milli = n as u16; 512 },
                "index_milli" if fm && n <= u16::MAX as u32 => { index_milli = n as u16; 1024 },
                "cycle" if table_kind => {cycle=Some(n as usize);2048},
                "root" if grain_kind && (12..=96).contains(&n) => {grain_root=Some(n as u8);4096},
                "in" if grain_kind => {grain_first=n as usize;8192},
                "out" if grain_kind => {grain_end=Some(n as usize);16384},
                "grain_ms" if grain_kind => {grain_ms=n;32768},
                "hop_ms" if grain_kind => {hop_ms=n;65536},
                "scatter_ms" if grain_kind => {scatter_ms=n;131072},
                "variation" if !grain_kind && n <= 1000 => { model.variation = n; 64 },
                "seed" => { model.seed = n; 128 },
                _ => return Err("unknown voice parameter or value outside range"),
            };
            if (set & field) != 0 { return Err("duplicate voice parameter"); }
            set |= field;
        }
        if model.low > model.high { return Err("voice low exceeds high"); }
        if additive && model.oscillator.is_none() { return Err("harmonic voice needs partials=HARMONIC:WEIGHT"); }
        if fm { model.oscillator = Some(HeldOscillator::Fm(held_profile::Operator::new(ratio_milli,index_milli)?)); }
        if table_kind {
            let spec=wavetable_source::Declaration::new(table.ok_or("wavetable voice needs table=FILE.wav")?,
                cycle.ok_or("wavetable voice needs cycle=FRAMES")?,morph.unwrap_or("0:0"))?;
            model.oscillator=Some(HeldOscillator::Wavetable(Arc::new(spec)));
        }
        if grain_kind {
            let spec=granular_source::Declaration::new(grain_source.ok_or("granular voice needs source=FILE.wav")?,
                grain_root.ok_or("granular voice needs the source's root=MIDI")?,grain_first,grain_end,
                granular_plan::Spec{grain_ms,hop_ms,scan_milli:grain_scan.unwrap_or(1000),scatter_ms,seed:u64::from(model.seed)})?;
            model.oscillator=Some(HeldOscillator::Granular(Arc::new(spec)));
        }
        Ok(model)
    }

    pub(crate) fn strike(&self, key: u8, velocity: u8, ordinal: u32) -> Result<Strike, &'static str> {
        if key < self.low || key > self.high { return Err("key outside voice range"); }
        Ok(Strike { model: Model::clone(self), key, velocity, ordinal })
    }

    pub(crate) fn retained_profile_bytes(&self) -> usize {
        match &self.oscillator {
            Some(HeldOscillator::Additive(profile)) => profile.bytes() + 4 * core::mem::size_of::<usize>(),
            Some(HeldOscillator::Wavetable(spec)) => spec.retained_bytes(),
            Some(HeldOscillator::Granular(spec)) => spec.retained_bytes(),
            _ => 0, // FM operator data is inline in the Model; it makes no heap allocation.
        }
    }

    pub(crate) fn table(&self)->Option<&wavetable_source::Declaration> {
        match &self.oscillator {
            Some(HeldOscillator::Wavetable(s))=>Some(s.as_ref()),
            _=>None,
        }
    }

    pub(crate) fn prepared_source(&self)->Option<wavetable_source::Request<'_>> {
        match &self.oscillator {
            Some(HeldOscillator::Wavetable(s))=>Some(wavetable_source::Request::Wavetable(s.as_ref())),
            Some(HeldOscillator::Granular(s))=>Some(wavetable_source::Request::Granular(s.as_ref())),
            _=>None,
        }
    }
    pub(crate) fn summary(&self) -> String {
        if let Some(HeldOscillator::Granular(g))=&self.oscillator {
            return format!("{{\"instrument\":1,\"voice\":\"granular\",\"source\":\"{}\",\"root\":{},\"in\":{},\"out\":{},\"keys\":[{},{}],\"grain_ms\":{},\"hop_ms\":{},\"scan_milli\":{},\"scatter_ms\":{},\"attack_ms\":{},\"decay_ms\":{},\"sustain_milli\":{},\"release_ms\":{},\"seed\":{}}}",
                g.path(),g.root,g.first,g.end.map_or_else(||"null".to_string(),|n|n.to_string()),self.low,self.high,
                g.grains.grain_ms,g.grains.hop_ms,g.grains.scan_milli,g.grains.scatter_ms,self.attack_ms,
                self.decay_ms,self.sustain_milli,self.release_ms,self.seed);
        }
        if let Some(HeldOscillator::Additive(profile)) = &self.oscillator {
            return format!("{{\"instrument\":1,\"voice\":\"harmonic\",\"keys\":[{},{}],\"attack_ms\":{},\"decay_ms\":{},\"sustain_milli\":{},\"release_ms\":{},\"partial_count\":{},\"profile_bytes\":{},\"variation\":{},\"seed\":{}}}",
                self.low, self.high, self.attack_ms, self.decay_ms, self.sustain_milli, self.release_ms,
                profile.count(), profile.bytes(), self.variation, self.seed);
        }
        if let Some(HeldOscillator::Fm(patch)) = &self.oscillator {
            return format!("{{\"instrument\":1,\"voice\":\"fm\",\"keys\":[{},{}],\"attack_ms\":{},\"decay_ms\":{},\"sustain_milli\":{},\"release_ms\":{},\"ratio_milli\":{},\"index_milli\":{},\"sideband_order\":{},\"variation\":{},\"seed\":{}}}",
                self.low,self.high,self.attack_ms,self.decay_ms,self.sustain_milli,self.release_ms,
                patch.ratio_milli,patch.index_milli,patch.band_order(),self.variation,self.seed);
        }
        if let Some(table)=self.table(){
            let (from,to)=table.endpoints();
            return format!("{{\"instrument\":1,\"voice\":\"wavetable\",\"keys\":[{},{}],\"table\":\"{}\",\"cycle\":{},\"morph\":[{},{}],\"attack_ms\":{},\"decay_ms\":{},\"sustain_milli\":{},\"release_ms\":{},\"variation\":{},\"seed\":{}}}",
                self.low,self.high,table.path(),table.cycle(),from,to,self.attack_ms,self.decay_ms,self.sustain_milli,
                self.release_ms,self.variation,self.seed);
        }
        let kind = if matches!(self.kind, Kind::Pluck) { "pluck" } else { "sub" };
        format!("{{\"instrument\":1,\"voice\":\"{}\",\"keys\":[{},{}],\"attack_ms\":{},\"decay_ms\":{},\"release_ms\":{},\"brightness\":{},\"variation\":{},\"seed\":{}}}",
            kind, self.low, self.high, self.attack_ms, self.decay_ms, self.release_ms,
            self.brightness, self.variation, self.seed)
    }
}

fn millis(rate: u32, ms: u32) -> usize { (rate as usize * ms as usize + 500) / 1000 }

impl Strike {
    pub(crate) fn table(&self)->Option<&wavetable_source::Declaration> { self.model.table() }
    pub(crate) fn frames(&self, rate: u32) -> usize {
        if self.model.oscillator.is_some() { return 1; } // The held plan supplies the actual extent.
        millis(rate, self.model.attack_ms + self.model.decay_ms)
    }

    pub(crate) fn prepared_source(&self)->Option<wavetable_source::Request<'_>> { self.model.prepared_source() }
    pub(crate) fn key(&self)->u8 {self.key}
    pub(crate) fn held(&self, rate: u32, note_off: usize,
                      available: usize) -> Result<Option<held_profile::Envelope>, &'static str> {
        if self.model.oscillator.is_none() { return Ok(None); }
        Ok(Some(held_profile::Envelope::prepare(rate, self.model.attack_ms, self.model.decay_ms,
            self.model.sustain_milli, self.model.release_ms, note_off, available)?))
    }

    pub(crate) fn release(&self, rate: u32) -> usize { millis(rate, self.model.release_ms) }

    fn harmonics(&self) -> usize { if matches!(self.model.kind, Kind::Pluck) { 8 } else { 2 } }

    pub(crate) fn peak_step(&self,rate:u32,bend:Option<&pitch::Clock>)->Result<u64,&'static str> {
        let full=step(self.key,rate);
        if let Some(clock)=bend {
            // Validate the true step before narrowing. Pitches above the
            // sample rate can wrap in 32-bit phase and otherwise evade this.
            let peak=(full*clock.max_rate as u64+PHASE_RATE as u64-1)/PHASE_RATE as u64;
            if peak >= (1u64<<31) {return Err("voice bend crosses Nyquist; lower the note or raise the mix rate");}
            Ok(peak)
        } else {
            // Retain established unbent oscillator admission and exact PCM.
            Ok(full as u32 as u64)
        }
    }

    pub(crate) fn work(&self, rate: u32, frames: usize, bend: Option<&pitch::Clock>) -> Result<usize, &'static str> {
        if let Some(kind) = &self.model.oscillator {
            let peak = self.peak_step(rate,bend)?;
            let cost = match kind {
                HeldOscillator::Additive(profile) => 8 + profile.active(peak)?.len() * if bend.is_some() { 12 } else { 6 },
                HeldOscillator::Fm(patch) => { patch.admit(peak)?; if bend.is_some() { 36 } else { 24 } }
                HeldOscillator::Wavetable(_) => {
                    if peak==0 || peak>=(1u64<<31) {return Err("wavetable fundamental must be below Nyquist");}
                    if bend.is_some(){ 48 } else { 36 }
                }
                HeldOscillator::Granular(_) => return Err("granular plan not bound to admitted source")
            };
            return frames.checked_mul(cost).ok_or("held voice work estimate exceeds integer range");
        }
        let partials=self.harmonics();
        Ok(frames*(partials+if bend.is_some() {12+4*partials} else {0}))
    }

    // Generate only the live part of the voice. Preserve authored clock and
    // use the same mix placement, gate, room effects, pan and export path.
    pub(crate) fn render(&self, rate: u32, length: usize, bend: Option<&pitch::Clock>,
                         held: Option<&held_profile::Envelope>,
                         wave_context:(Option<&wavetable::Prepared>,usize),
                         check: &impl Fn() -> Result<(), &'static str>) -> Result<master::SourceAudio, &'static str> {
        self.window(rate, 0, length, bend, held, wave_context, check)
    }

    pub(crate) fn window(&self, rate: u32, first: usize, length: usize, bend: Option<&pitch::Clock>,
                         held: Option<&held_profile::Envelope>,
                         wave_context:(Option<&wavetable::Prepared>,usize),
                         check: &impl Fn() -> Result<(), &'static str>) -> Result<master::SourceAudio, &'static str> {
        if let Some(kind) = &self.model.oscillator {
            let envelope = held.ok_or("missing held voice plan")?;
            return self.held_window(rate, first, length, bend, envelope, kind, wave_context, check);
        }
        if first > self.frames(rate) || length > self.frames(rate) - first { return Err("voice window exceeds note"); }
        check()?;
        let attack = millis(rate, self.model.attack_ms);
        let decay = millis(rate, self.model.decay_ms);
        let base = step(self.key, rate) as u32;
        // Select stable anti-aliasing once across the entire sweep, avoiding
        // pop-in from partials crossing Nyquist while a note is active.
        let mut fly=bend.map(|clock|clock.phase_provider(first,PHASE_RATE));
        let max_step=self.peak_step(rate,bend)?;
        let count=self.harmonics().min((((1u64<<31)-1)/max_step) as usize);
        let mut phase = [0u32; 8];
        let mut steps = [0u32; 8];
        let mut amplitude = [0i64; 8];
        let mut ends = [0usize; 8];
        let touch = (self.velocity as u32 * 1000 + 63) / 127;
        let bright = (self.model.brightness * (500 + touch / 2)) / 1000;
        let mut entropy = self.model.seed ^ (self.key as u32).wrapping_mul(747796405)
            ^ self.ordinal.wrapping_mul(2891336453);
        for k in 0..count {
            let harmonic = (k + 1) as u32;
            entropy = entropy.wrapping_mul(1664525).wrapping_add(1013904223);
            let jitter = (entropy >> 24) as i64 - 128;
            phase[k] = (jitter * self.model.variation as i64 * 8192) as u32;
            steps[k] = base * harmonic;
            // Skip directly to the exact wrapping oscillator phase; age never resets.
            if bend.is_none() {phase[k]=phase[k].wrapping_add(steps[k].wrapping_mul(first as u32));}
            ends[k] = attack + decay * 1000 / (1000 + k * (1700 - bright as usize));
            let level = if k == 0 { 6300 } else if matches!(self.model.kind, Kind::Sub) {
                (bright as i64 * 1000) / 1000
            } else { (bright as i64 * 4) / (harmonic as i64 * harmonic as i64) };
            amplitude[k] = level + level * jitter * self.model.variation as i64 / 1_280_000;
        }
        let mut samples = Vec::with_capacity(length);
        for age in first..first + length {
            if age % 4096 == 0 { check()?; }
            let up = (age.min(attack) * 1024 / attack) as i64;
            let mut sum = 0i64;
            let position=fly.as_mut().map(|phase_at|phase_at(age));
            for k in 0..count {
                if age >= ends[k] { continue; }
                let remaining = (ends[k] - age.max(attack)) as i64;
                let span = (ends[k] - attack) as i64;
                let drop = remaining * 1024 / span;
                // Smoother low decay with faster upper harmonics; avoid
                // oscillator aliasing by omitting partials over Nyquist.
                let env = drop * drop;
                let oscillator=if let Some((whole,sub,denom))=position {
                    // The fixed accumulated bend times a phase step. Split
                    // whole and fractional phase to stay exact in bounded u64.
                    let step=steps[k];
                    let fract=(step as u64*sub as u64+denom as u64/2)/denom as u64;
                    phase[k].wrapping_add(step.wrapping_mul(whole as u32)).wrapping_add(fract as u32)
                } else {
                    let p=phase[k];
                    phase[k]=phase[k].wrapping_add(steps[k]);
                    p
                };
                sum += sine(oscillator) * amplitude[k] * env / 32_768;
            }
            samples.push(sum * up / 1024);
        }
        check()?;
        Ok(master::pcm24_source_q20(rate, 1, samples))
    }

    fn held_window(&self, rate: u32, first: usize, length: usize, bend: Option<&pitch::Clock>,
                   envelope: &held_profile::Envelope, kind: &HeldOscillator,
                   wave_context:(Option<&wavetable::Prepared>,usize),check: &impl Fn() -> Result<(), &'static str>) -> Result<master::SourceAudio, &'static str> {
        if first > envelope.frames() || length > envelope.frames() - first { return Err("held voice window exceeds note"); }
        check()?;
        let peak = self.peak_step(rate,bend)?;
        let base = step(self.key,rate);
        let seed = self.model.seed ^ (self.key as u32).wrapping_mul(747796405)
            ^ self.ordinal.wrapping_mul(2891336453);
        let jitter = |index: u32| {
            if self.model.variation == 0 { return 0; }
            let entropy = (seed ^ index.wrapping_mul(2246822519)).wrapping_mul(1664525).wrapping_add(1013904223);
            let centered = (entropy >> 24) as i64 - 128;
            (centered * self.model.variation as i64 * 8192) as u32
        };
        let carrier = jitter(1);
        let modulator = jitter(2);
        let (partials,normalization,fm,table) = match kind {
            HeldOscillator::Additive(profile) => (profile.active(peak)?, profile.normalization() as i64, None,None),
            HeldOscillator::Fm(operator) => {
                operator.admit(peak)?;
                (&[][..],1,Some((*operator,operator.mod_step(base) as u32)),None)
            }
            HeldOscillator::Wavetable(spec) => {
                let table=wave_context.0.ok_or("missing prepared wavetable")?;
                (&[][..],1,None,Some((table,table.choose_band(peak)?,spec.as_ref())))
            }
            HeldOscillator::Granular(_) => return Err("granular carrier context not bound")
        };
        let mut pitch = bend.map(|clock| clock.phase_provider(first,PHASE_RATE));
        let mut samples = Vec::with_capacity(length);
        for age in first..first+length {
            if age % 4096 == 0 { check()?; }
            let envelope_level = envelope.at(age);
            let position = pitch.as_mut().map(|clock| clock(age));
            let phase = |step:u32, start:u32| {
                if let Some((whole,sub,denom)) = position {
                    let fract = (step as u64 * sub as u64 + denom as u64/2) / denom as u64;
                    start.wrapping_add(step.wrapping_mul(whole as u32)).wrapping_add(fract as u32)
                } else { start.wrapping_add(step.wrapping_mul(age as u32)) }
            };
            if let Some((table,band,spec))=table {
                let morph=spec.coordinate(age,wave_context.1,envelope.note_off());
                // Existing held envelope and absolute pitch phase; the table
                // stores Q20 PCM already, unlike the Q15 sine carrier.
                let raw=table.sample(band,phase(base as u32,carrier),morph);
                samples.push((raw*envelope_level as i64 / held_profile::ONE as i64)*3/5);
                continue;
            }
            let sum = if let Some((operator,mod_step)) = fm {
                let off = if operator.index_milli == 0 { 0 }
                    else { operator.deviation(sine(phase(mod_step,modulator))) };
                sine(phase(base as u32,carrier).wrapping_add(off))
            } else {
                let mut sum = 0i64;
                for partial in partials {
                    let index = partial.index as u32;
                    sum += sine(phase((base as u32).wrapping_mul(index),jitter(index))) * partial.weight as i64;
                }
                sum
            };
            // PCM16 sine × Q20 envelope, divided by authored absolute
            // weights to keep additive level stable across its key range.
            samples.push((sum * envelope_level as i64 / normalization) * 3 / 5);
        }
        check()?;
        Ok(master::pcm24_source_q20(rate, 1, samples))
    }
}

pub(crate) fn step(key: u8, rate: u32) -> u64 {
    const HZ_Q24: [u64; 12] = [137167144, 145323527, 153964914, 163120144, 172819773, 183096171, 193983636, 205518503, 217739269, 230686720, 244404066, 258937088];
    let freq = HZ_Q24[(key % 12) as usize] << (key / 12);
    ((freq << 8) + rate as u64 / 2) / rate as u64
}

// Quarter-wave lookup and interpolation. Tables are source constants; every
// supported platform performs the same exact integer phase evolution.
pub(crate) fn sine(phase: u32) -> i64 {
    const WAVE: [i64; 65] = [0, 804, 1608, 2410, 3212, 4011, 4808, 5602, 6393, 7179, 7962, 8739, 9512, 10278, 11039, 11793, 12539, 13279, 14010, 14732, 15446, 16151, 16846, 17530, 18204, 18868, 19519, 20159, 20787, 21403, 22005, 22594, 23170, 23731, 24279, 24811, 25329, 25832, 26319, 26790, 27245, 27683, 28105, 28510, 28898, 29268, 29621, 29956, 30273, 30571, 30852, 31113, 31356, 31580, 31785, 31971, 32137, 32285, 32412, 32521, 32609, 32678, 32728, 32757, 32767];
    let quarter = phase >> 30;
    let forward = (phase & ((1 << 30) - 1)) as usize;
    let pos = if quarter & 1 == 0 { forward } else { (1 << 30) - forward };
    let index = pos >> 24;
    let result = if index == 64 { WAVE[64] } else {
        WAVE[index] + ((WAVE[index+1] - WAVE[index]) * ((pos & ((1 << 24) - 1)) as i64) >> 24)
    };
    if quarter < 2 { result } else { -result }
}
