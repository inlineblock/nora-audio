// Stateful, bounded DSP on the mix sample clock. A chain only rounds once,
// from binary64 back to Q20; there is no PCM16 conversion between processors.
use crate::audio::{MAX_FRAMES, PCM_UNIT};
use crate::room;


pub type Frame = (i64, i64);
pub const MAX_BLOCK_FRAMES: usize = 8192;
pub const MAX_EFFECTS: usize = 16;
pub const MAX_GAIN_POINTS: usize = 1024;
const MAX_Q20: i64 = 1 << 52;
const MAX_Q20_AS_FLOAT: f64 = 4503599627370496.0;
const PCM_FULL_SCALE_Q20: i64 = 32768 * PCM_UNIT;
const FULL_SCALE_Q20: f64 = 34359738368.0;
const RECIPROCAL_FULL_SCALE_Q20: f64 = 2.9103830456733704e-11;
const LOG_AMPLITUDE_PER_DB: f64 = 0.11512925464970229;
const IGNORE_DENORMAL: f64 = 1e-25;

#[inline(always)]
pub(crate) fn fadd(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) + (b)).to_bits())
}
#[inline(always)]
pub(crate) fn fsub(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) - (b)).to_bits())
}
#[inline(always)]
pub(crate) fn fmul(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) * (b)).to_bits())
}
#[inline(always)]
pub(crate) fn fdiv(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) / (b)).to_bits())
}

pub(crate) fn db_to_amplitude(db: f64) -> f64 {
    fmul(db, LOG_AMPLITUDE_PER_DB).exp()
}

fn validate_rate(rate: u32) -> Result<(), &'static str> {
    if rate < 8000 || rate > 96000 { return Err("effects require a sample rate in 8000..96000 Hz"); }
    Ok(())
}

pub(crate) fn channel_input(q20: i64) -> f64 {
    let magnitude = q20.unsigned_abs();
    let upper = (magnitude >> 32) as u32;
    let lower = (magnitude & 0xffff_ffff) as u32;
    let normalized = fmul(fadd(fmul(upper as f64, 4294967296.0), lower as f64), RECIPROCAL_FULL_SCALE_Q20);
    if q20 < 0 { fsub(0.0, normalized) } else { normalized }
}

pub(crate) fn mono_fold(frame: (f64, f64)) -> f64 {
    fmul(0.5, fadd(frame.0, frame.1))
}

pub(crate) fn channel_output(value: f64) -> Result<i64, &'static str> {
    let q20 = fmul(value, FULL_SCALE_Q20);
    if !q20.is_finite() || q20.abs() > MAX_Q20_AS_FLOAT {
        return Err("effect output exceeded mixer headroom; reduce upstream gain");
    }
    Ok(q20.round() as i64)
}

fn valid_frame(frame: Frame) -> bool {
    frame.0.unsigned_abs() <= MAX_Q20 as u64 && frame.1.unsigned_abs() <= MAX_Q20 as u64
}

fn blend_scalar(from: f64, toward: f64, retention: f64) -> f64 {
    fadd(toward, fmul(retention, fsub(from, toward)))
}

fn retention(frames: u32) -> f64 {
    if frames == 0 { 0.0 } else { fdiv(-1.0, frames as f64).exp() }
}

fn validate_time(frames: u32) -> Result<(), &'static str> {
    if frames as usize > MAX_FRAMES { return Err("effect time constant exceeds timeline limit"); }
    Ok(())
}

#[derive(Clone, Copy)]
struct FilterMemory {
    z1: f64,
    z2: f64,
}

const REST: FilterMemory = FilterMemory { z1: 0.0, z2: 0.0 };

pub(crate) struct Biquad {
    sample_rate: u32,
    b: [f64; 3],
    a: [f64; 2],
    memories: [FilterMemory; 2],
}

impl Biquad {
    pub(crate) fn first_allpass(sample_rate: u32) -> Self {
        Self { sample_rate, b: [0.0,1.0,0.0], a: [0.0,0.0], memories: [REST; 2] }
    }

    pub(crate) fn capture_allpass(&mut self, channel: usize, input: f64, pole: f64) -> f64 {
        self.a[0] = pole;
        self.b[0] = pole;
        self.capture(channel,input)
    }

    pub(crate) fn coefficients(&self) -> ([f64; 3],[f64; 2]) { (self.b,self.a) }

    pub(crate) fn capture(&mut self, channel: usize, input: f64) -> f64 {
        let memory = &mut self.memories[channel];
        let output = fadd(fmul(input, self.b[0]), memory.z1);
        let first = fadd(fsub(fmul(input, self.b[1]), fmul(output, self.a[0])), memory.z2);
        let second = fsub(fmul(input, self.b[2]), fmul(output, self.a[1]));
        memory.z1 = if first.abs() < IGNORE_DENORMAL { 0.0 } else { first };
        memory.z2 = if second.abs() < IGNORE_DENORMAL { 0.0 } else { second };
        output
    }
}

#[derive(Clone, Copy)]
pub struct GainPoint {
    pub frame: usize,
    pub gain_milli: u32,
}

struct GainSegment {
    start: usize,
    level: f64,
    slope: f64,
}


pub(crate) struct Automation {
    segments: Vec<GainSegment>,
    segment: usize,
}

fn scalar_gain(segments: &[GainSegment], cursor: &mut usize, frame: usize) -> f64 {
    while *cursor + 1 < segments.len() && segments[*cursor + 1].start <= frame {
        *cursor += 1;
    }
    let segment = &segments[*cursor];
    let distance = frame.saturating_sub(segment.start) as u32;
    fadd(segment.level, fmul(distance as f64, segment.slope))
}

pub(crate) struct AutomationRead<'a> {
    segments: &'a [GainSegment],
    cursor: usize,
}

impl AutomationRead<'_> {
    pub(crate) fn gain(&mut self, frame: usize) -> f64 {
        scalar_gain(self.segments, &mut self.cursor, frame)
    }
}

impl Automation {
    pub(crate) fn gain(&mut self, frame: usize) -> f64 {
        scalar_gain(&self.segments, &mut self.segment, frame)
    }

    pub(crate) fn reader(&self, frame: usize) -> AutomationRead<'_> {
        let cursor = self.segments.partition_point(|p| p.start <= frame).saturating_sub(1);
        AutomationRead { segments: &self.segments, cursor }
    }
}

struct Compressor {
    threshold: f64,
    strength: f64,
    attack: f64,
    release: f64,
    makeup: f64,
    sidechain: bool,
    envelope: f64,
}

impl Compressor {
    fn gain(&mut self, detector: f64) -> f64 {
        let retention = if detector > self.envelope { self.attack } else { self.release };
        let envelope = blend_scalar(self.envelope, detector, retention);
        self.envelope = if envelope < IGNORE_DENORMAL { 0.0 } else { envelope };
        if self.envelope <= self.threshold || self.strength == 0.0 {
            self.makeup
        } else {
            let reduced = fdiv(self.threshold, self.envelope).powf(self.strength);
            fmul(reduced, self.makeup)
        }
    }
}

struct Gate {
    opening: f64,
    closing: f64,
    attack_frames: u32,
    hold_frames: u32,
    release_frames: u32,
    inv_attack: f64,
    inv_release: f64,
    floor: f64,
    sidechain: bool,
    open: bool,
    below: u32,
    remaining: u32,
    current: f64,
    target: f64,
    step: f64,
}

impl Gate {
    fn gain(&mut self, detector: f64) -> f64 {
        if self.floor == 1.0 { return 1.0; }
        let was_open = self.open;
        if self.open {
            if detector >= self.closing {
                self.below = 0;
            } else if self.below < self.hold_frames {
                self.below += 1;
            } else {
                self.open = false;
                self.below = 0;
            }
        } else if detector >= self.opening {
            self.open = true;
            self.below = 0;
        }
        if self.open != was_open {
            let (target, frames, reciprocal) = if self.open {
                (1.0, self.attack_frames, self.inv_attack)
            } else {
                (self.floor, self.release_frames, self.inv_release)
            };
            self.remaining = frames;
            self.target = target;
            self.step = fmul(fsub(target, self.current), reciprocal);
            if frames == 0 { self.current = target; }
        }
        if self.remaining != 0 {
            self.remaining -= 1;
            // Compute exact ends; a partial release reverses from its
            // reached gain, never restarting at one or at the floor.
            self.current = if self.remaining == 0 { self.target }
                else { fadd(self.current, self.step).clamp(self.floor, 1.0) };
        }
        self.current
    }
}

struct Limiter {
    ceiling: f64,
    release: f64,
    gain: f64,
}

impl Limiter {
    fn gain(&mut self, peak: f64) -> f64 {
        let max_gain = if peak > self.ceiling { fdiv(self.ceiling, peak) } else { 1.0 };
        let recovering = blend_scalar(self.gain, 1.0, self.release);
        self.gain = max_gain.min(recovering);
        self.gain
    }
}


enum Stage {
    Filter(Biquad),
    Drive(crate::drive::Processor),
    Gain(Automation),
    Width(Width),
    Compress(Compressor),
    Gate(Gate),
    Limit(Limiter),
    Room(room::Processor),
}


enum Width {
    Fixed(f64),
    Curve(Automation),
}

impl Width {
    fn at(&mut self,frame:usize)->f64 {
        match self {Self::Fixed(v)=>*v,Self::Curve(curve)=>curve.gain(frame)}
    }
}

pub(crate) fn stereo_width(milli:u32)->Result<Effect,&'static str> {
    if milli>4000 {return Err("stereo width must be 0..4000 milli");}
    Ok(Effect {stage:Stage::Width(Width::Fixed(fmul(milli as f64,0.001)))})
}

pub(crate) fn stereo_width_curve(points:&[GainPoint])->Result<Effect,&'static str> {
    let curve=scalar_automation(points,4000,"stereo width curve takes in-range frames and width 0..4000 milli")?;
    if let Some(first)=points.first() {
        if points.iter().all(|p|p.gain_milli==first.gain_milli) {return stereo_width(first.gain_milli);}
    }
    Ok(Effect {stage:Stage::Width(Width::Curve(curve))})
}


pub struct Effect {
    stage: Stage,
}

pub(crate) fn room_effect(processor: room::Processor) -> Effect {
    Effect { stage: Stage::Room(processor) }
}

pub(crate) fn drive(drive_db: f64, trim_db: f64, wet_milli: u32) -> Result<Effect, &'static str> {
    let processor = crate::drive::Processor::new(drive_db, trim_db, wet_milli)?;
    Ok(Effect { stage: Stage::Drive(processor) })
}

pub fn biquad(sample_rate: u32, b: [f64; 3], a: [f64; 2]) -> Result<Effect, &'static str> {
    Ok(Effect { stage: Stage::Filter(filter_biquad(sample_rate,b,a)?) })
}

fn filter_biquad(sample_rate: u32, b: [f64; 3], a: [f64; 2]) -> Result<Biquad, &'static str> {
    validate_rate(sample_rate)?;
    for value in b {
        if !value.is_finite() || value.abs() > 8.0 {
            return Err("biquad numerator exceeds finite coefficient bounds");
        }
    }
    for value in a {
        if !value.is_finite() || value.abs() > 2.0 {
            return Err("biquad denominator exceeds finite coefficient bounds");
        }
    }
    // Jury conditions on the scaled denominator keep both poles strictly
    // inside a circle of radius 0.99995, not merely clear of unit roots.
    let scaled_a1 = fdiv(a[0], 0.99995);
    let scaled_a2 = fdiv(a[1], 0.9999000025);
    let sum = fadd(1.0, scaled_a2);
    if scaled_a2 >= 1.0 || sum <= scaled_a1.abs() {
        return Err("biquad poles must be stable with a nonzero decay margin");
    }
    Ok(Biquad { sample_rate, b, a, memories: [REST; 2] })
}

fn normalized_biquad(
    rate: u32, b: [f64; 3], a0: f64, a1: f64, a2: f64,
) -> Result<Effect, &'static str> {
    Ok(Effect { stage: Stage::Filter(normalized_filter(rate,b,a0,a1,a2)?) })
}

fn normalized_filter(
    rate: u32, b: [f64; 3], a0: f64, a1: f64, a2: f64,
) -> Result<Biquad, &'static str> {
    filter_biquad(rate, [fdiv(b[0], a0), fdiv(b[1], a0), fdiv(b[2], a0)], [fdiv(a1, a0), fdiv(a2, a0)])
}

fn eq_parameters(rate: u32, frequency_hz: f64, q: f64) -> Result<(f64, f64), &'static str> {
    validate_rate(rate)?;
    let half_rate = fmul(rate as f64, 0.5);
    if !frequency_hz.is_finite() || frequency_hz < 10.0 || frequency_hz >= half_rate {
        return Err("EQ frequency must be at least 10 Hz and below Nyquist");
    }
    if !q.is_finite() || q < 0.1 || q > 20.0 { return Err("EQ Q must be 0.1..20"); }
    let omega = fdiv(fmul(6.283185307179586, frequency_hz), rate as f64);
    Ok((omega.cos(), fdiv(omega.sin(), fmul(2.0, q))))
}

// Bilinear-transform filter design per W3C Audio EQ Cookbook.
pub fn low_pass(rate: u32, frequency_hz: f64, q: f64) -> Result<Effect, &'static str> {
    Ok(Effect { stage: Stage::Filter(low_pass_biquad(rate,frequency_hz,q)?) })
}

pub(crate) fn low_pass_biquad(rate: u32, frequency_hz: f64, q: f64) -> Result<Biquad, &'static str> {
    let (cosine, alpha) = eq_parameters(rate, frequency_hz, q)?;
    let middle = fsub(1.0, cosine);
    let edge = fmul(middle, 0.5);
    normalized_filter(rate, [edge, middle, edge], fadd(1.0, alpha), fmul(-2.0, cosine), fsub(1.0, alpha))
}

pub fn high_pass(rate: u32, frequency_hz: f64, q: f64) -> Result<Effect, &'static str> {
    let (cosine, alpha) = eq_parameters(rate, frequency_hz, q)?;
    let edge = fmul(fadd(1.0, cosine), 0.5);
    normalized_biquad(rate, [edge, fmul(-2.0, edge), edge], fadd(1.0, alpha), fmul(-2.0, cosine), fsub(1.0, alpha))
}

pub fn peaking_eq(rate: u32, frequency_hz: f64, q: f64, decibels: f64) -> Result<Effect, &'static str> {
    let (cosine, alpha) = eq_parameters(rate, frequency_hz, q)?;
    if !decibels.is_finite() || decibels.abs() > 24.0 { return Err("EQ gain must be -24..24 dB"); }
    let band_amplitude = db_to_amplitude(fmul(decibels, 0.5));
    let numerator = fmul(alpha, band_amplitude);
    let denominator = fdiv(alpha, band_amplitude);
    let middle = fmul(-2.0, cosine);
    normalized_biquad(rate, [fadd(1.0, numerator), middle, fsub(1.0, numerator)],
        fadd(1.0, denominator), middle, fsub(1.0, denominator))
}

pub fn gain_automation(points: &[GainPoint]) -> Result<Effect, &'static str> {
    Ok(Effect { stage: Stage::Gain(scalar_automation(points, 4000,
        "gain automation takes in-range frames and gain 0..4000 milli")?) })
}

// Same linear segments for gain and wet mixing. Domains are checked when
// compiling control points, never by trusting the author-supplied macro.
pub(crate) fn scalar_automation(points: &[GainPoint], max_milli: u32, range_error: &'static str)
    -> Result<Automation, &'static str> {
    scalar_automation_through(points, max_milli, MAX_FRAMES - 1, range_error)
}

// A note may author a final 100% point at the mix's end. Although the
// endpoint itself is not rendered, it is needed to compute the last slope.
pub(crate) fn scalar_automation_through(points: &[GainPoint], max_milli: u32, bound: usize,
                                        range_error: &'static str) -> Result<Automation, &'static str> {
    if points.is_empty() || points.len() > MAX_GAIN_POINTS {
        return Err("gain automation requires 1..1024 points");
    }
    let mut segments = Vec::with_capacity(points.len());
    for index in 0..points.len() {
        let point = &points[index];
        if point.frame > bound || point.gain_milli > max_milli {
            return Err(range_error);
        }
        let level = fmul(point.gain_milli as f64, 0.001);
        let slope = if index + 1 == points.len() { 0.0 } else {
            let next = &points[index + 1];
            if next.frame <= point.frame || next.frame > bound {
                return Err("gain automation frames must be strictly increasing and in range");
            }
            let delta = fsub(fmul(next.gain_milli as f64, 0.001), level);
            fdiv(delta, ((next.frame - point.frame) as u32) as f64)
        };
        segments.push(GainSegment { start: point.frame, level, slope });
    }
    Ok(Automation { segments, segment: 0 })
}

pub struct CompressorSettings {
    pub threshold_dbfs: f64,
    pub ratio: f64,
    pub attack_frames: u32,
    pub release_frames: u32,
    pub makeup_db: f64,
    pub use_sidechain: bool,
}

pub fn compressor(settings: &CompressorSettings) -> Result<Effect, &'static str> {
    if !settings.threshold_dbfs.is_finite() || settings.threshold_dbfs < -90.0 || settings.threshold_dbfs > 0.0 {
        return Err("compressor threshold must be -90..0 dBFS");
    }
    if !settings.ratio.is_finite() || settings.ratio < 1.0 || settings.ratio > 32.0 {
        return Err("compressor ratio must be 1..32");
    }
    if !settings.makeup_db.is_finite() || settings.makeup_db.abs() > 24.0 {
        return Err("compressor makeup gain must be -24..24 dB");
    }
    validate_time(settings.attack_frames)?;
    validate_time(settings.release_frames)?;
    Ok(Effect { stage: Stage::Compress(Compressor {
        threshold: db_to_amplitude(settings.threshold_dbfs),
        strength: fsub(1.0, fdiv(1.0, settings.ratio)),
        attack: retention(settings.attack_frames),
        release: retention(settings.release_frames),
        makeup: db_to_amplitude(settings.makeup_db),
        sidechain: settings.use_sidechain,
        envelope: 0.0,
    }) })
}

pub(crate) struct GateSettings {
    pub(crate) open_dbfs: f64,
    pub(crate) close_dbfs: f64,
    pub(crate) attack_frames: u32,
    pub(crate) hold_frames: u32,
    pub(crate) release_frames: u32,
    pub(crate) floor_milli: u32,
    pub(crate) use_sidechain: bool,
}

pub(crate) fn noise_gate(settings: &GateSettings) -> Result<Effect, &'static str> {
    if !settings.open_dbfs.is_finite() || !settings.close_dbfs.is_finite()
        || !(-90.0..=0.0).contains(&settings.open_dbfs)
        || !(-90.0..=0.0).contains(&settings.close_dbfs) {
        return Err("gate thresholds must be -90..0 dBFS");
    }
    if settings.close_dbfs > settings.open_dbfs { return Err("gate close threshold must not exceed open threshold"); }
    if settings.floor_milli > 1000 { return Err("gate floor must be 0..1000 milli"); }
    validate_time(settings.attack_frames)?;
    validate_time(settings.hold_frames)?;
    validate_time(settings.release_frames)?;
    let inverse = |frames: u32| if frames == 0 { 0.0 } else { fdiv(1.0, frames as f64) };
    let floor = fmul(settings.floor_milli as f64, 0.001);
    Ok(Effect { stage: Stage::Gate(Gate {
        opening: db_to_amplitude(settings.open_dbfs), closing: db_to_amplitude(settings.close_dbfs),
        attack_frames: settings.attack_frames, hold_frames: settings.hold_frames, release_frames: settings.release_frames,
        inv_attack: inverse(settings.attack_frames), inv_release: inverse(settings.release_frames),
        floor, sidechain: settings.use_sidechain, open: false, below: 0,
        remaining: 0, current: floor, target: floor, step: 0.0,
    }) })
}

pub fn sample_peak_limiter(ceiling_dbfs: f64, release_frames: u32) -> Result<Effect, &'static str> {
    if !ceiling_dbfs.is_finite() || ceiling_dbfs < -60.0 || ceiling_dbfs > 0.0 {
        return Err("sample-peak limiter ceiling must be -60..0 dBFS");
    }
    validate_time(release_frames)?;
    // 0 dBFS is asymmetrical at PCM16 export: -32768 fits, +32768 saturates.
    // At unity or near unity choose the positive rail to keep both sides safe.
    let symmetric_pcm_ceiling = fdiv(32767.0, 32768.0);
    let ceiling = db_to_amplitude(ceiling_dbfs).min(symmetric_pcm_ceiling);
    Ok(Effect { stage: Stage::Limit(Limiter { ceiling, release: retention(release_frames), gain: 1.0 }) })
}


pub struct Chain {
    sample_rate: u32,
    stages: Vec<Effect>,
    frame: usize,
    needs_sidechain: bool,
    failed: bool,
}

impl Chain {
    pub fn new(sample_rate: u32) -> Result<Chain, &'static str> {
        validate_rate(sample_rate)?;
        Ok(Chain { sample_rate, stages: Vec::new(), frame: 0, needs_sidechain: false, failed: false })
    }

    pub fn push(&mut self, effect: Effect) -> Result<(), &'static str> {
        if self.frame != 0 || self.failed { return Err("cannot change an active effect chain"); }
        if self.stages.len() >= MAX_EFFECTS { return Err("too many effects in one chain"); }
        match &effect.stage {
            Stage::Filter(filter) if filter.sample_rate != self.sample_rate => {
                return Err("biquad sample rate does not match effect chain");
            }
            Stage::Compress(compressor) if compressor.sidechain => self.needs_sidechain = true,
            Stage::Gate(gate) if gate.sidechain => self.needs_sidechain = true,
            _ => {}
        }
        self.stages.push(effect);
        Ok(())
    }

    pub fn position(&self) -> usize { self.frame }

    // Inputs and optional key share the chain clock and must be in Q20. A
    // numerical headroom failure invalidates the chain and its partial block;
    // callers must discard the output instead of retrying this instance.
    pub fn process(&mut self, samples: &mut [Frame], key: Option<&[Frame]>) -> Result<(), &'static str> {
        if self.failed { return Err("effect chain failed; restart from its original input"); }
        if samples.len() > MAX_BLOCK_FRAMES || samples.len() > MAX_FRAMES - self.frame {
            return Err("effect block or timeline exceeds frame budget");
        }
        if let Some(sidechain) = key {
            if !self.needs_sidechain { return Err("effect chain has no keyed effect"); }
            if sidechain.len() != samples.len() { return Err("sidechain and effect block lengths differ"); }
            for sample in sidechain {
                if !valid_frame(*sample) { return Err("sidechain exceeds mixer headroom"); }
            }
        } else if self.needs_sidechain { return Err("keyed effect requires sidechain frames"); }
        for sample in &*samples {
            if !valid_frame(*sample) { return Err("effect input exceeds mixer headroom"); }
        }
        if self.stages.is_empty() {
            self.frame += samples.len();
            return Ok(());
        }

        for index in 0..samples.len() {
            let frame = self.frame + index;
            let mut left = channel_input(samples[index].0);
            let mut right = channel_input(samples[index].1);
            let key_peak = if let Some(sidechain) = key {
                let sample = sidechain[index];
                channel_input(sample.0).abs().max(channel_input(sample.1).abs())
            } else { 0.0 };
            for effect in &mut self.stages {
                let gain = match &mut effect.stage {
                    Stage::Filter(filter) => {
                        left = filter.capture(0, left);
                        right = filter.capture(1, right);
                        continue;
                    }
                    Stage::Drive(processor) => {
                        left = processor.capture(0, left);
                        right = processor.capture(1, right);
                        continue;
                    }
                    Stage::Room(processor) => {
                        match processor.process((left, right)) {
                            Ok((out_left, out_right)) => { left = out_left; right = out_right; }
                            Err(error) => { self.failed = true; return Err(error); }
                        }
                        continue;
                    }
                    Stage::Gain(automation) => automation.gain(frame),
                    Stage::Width(control) => {
                        let width=control.at(frame);
                        if width==0.0 {
                            let mid=mono_fold((left,right));
                            left=mid;
                            right=mid;
                        } else if width!=1.0 && left!=right {
                            // Equal and opposite moves preserve the center
                            // without attenuating either input ahead of time.
                            let side=fmul(fsub(left,right),0.5);
                            let delta=fmul(side,fsub(width,1.0));
                            left=fadd(left,delta);
                            right=fsub(right,delta);
                        }
                        continue;
                    },
                    Stage::Compress(compressor) => {
                        let detector = if compressor.sidechain { key_peak } else { left.abs().max(right.abs()) };
                        compressor.gain(detector)
                    }
                    Stage::Gate(gate) => {
                        let detector = if gate.sidechain { key_peak } else { left.abs().max(right.abs()) };
                        gate.gain(detector)
                    }
                    Stage::Limit(limiter) => limiter.gain(left.abs().max(right.abs())),
                };
                left = fmul(left, gain);
                right = fmul(right, gain);
            }
            let output = match (channel_output(left), channel_output(right)) {
                (Ok(left), Ok(right)) => (left, right),
                _ => {
                    self.failed = true;
                    return Err("effect output exceeded mixer headroom; reduce upstream gain");
                }
            };
            samples[index] = output;
        }
        self.frame += samples.len();
        Ok(())
    }
}

fn test_q20(amplitude: f64) -> i64 {
    fmul(amplitude, FULL_SCALE_Q20).round() as i64
}

fn fill_tone(frequency: f64, frames: usize) -> Vec<Frame> {
    let angular_step = fdiv(fmul(6.283185307179586, frequency), 48000.0);
    let mut tone = Vec::with_capacity(frames);
    for frame in 0..frames {
        let angle = fmul(angular_step, (frame as u32) as f64);
        let left = test_q20(fmul(angle.sin(), 0.125));
        tone.push((left, 0));
    }
    tone
}

fn energy_after(samples: &[Frame], skip: usize) -> f64 {
    let mut energy = 0.0;
    for sample in &samples[skip..] {
        let value = channel_input(sample.0);
        energy = fadd(energy, fmul(value, value));
    }
    energy
}

fn test_biquads() -> Result<(), &'static str> {
    let q = 0.7071067811865476;
    let mut low = Chain::new(48000)?;
    low.push(low_pass(48000, 1000.0, q)?)?;
    let mut high = Chain::new(48000)?;
    high.push(high_pass(48000, 1000.0, q)?)?;
    // At the Butterworth corner both LP and HP have half the input energy.
    let mut corner = fill_tone(1000.0, 4800);
    let input_energy = energy_after(&corner, 2400);
    low.process(&mut corner, None)?;
    assert!(fsub(fdiv(energy_after(&corner, 2400), input_energy), 0.5).abs() < 1e-8);
    let mut corner = fill_tone(1000.0, 4800);
    high.process(&mut corner, None)?;
    assert!(fsub(fdiv(energy_after(&corner, 2400), input_energy), 0.5).abs() < 1e-8);
    assert!(corner[4799].1 == 0);

    let mut peak = Chain::new(48000)?;
    peak.push(peaking_eq(48000, 1000.0, 2.0, 6.0)?)?;
    let mut tone = fill_tone(1000.0, 4800);
    peak.process(&mut tone, None)?;
    assert!(fsub(fdiv(energy_after(&tone, 2400), input_energy), 3.981071705534972).abs() < 1e-8);
    let mut inverse = Chain::new(48000)?;
    inverse.push(peaking_eq(48000, 1000.0, 2.0, 6.0)?)?;
    inverse.push(peaking_eq(48000, 1000.0, 2.0, -6.0)?)?;
    let reference = fill_tone(1000.0, 4800);
    let mut cancelled = fill_tone(1000.0, 4800);
    inverse.process(&mut cancelled, None)?;
    assert!(reference == cancelled);
    assert!(biquad(48000, [1.0, 0.0, 0.0], [-2.0, 1.0]).is_err());
    assert!(biquad(48000, [1.0, 0.0, 0.0], [0.0, -1.1]).is_err());
    assert!(biquad(48000, [f64::INFINITY, 0.0, 0.0], [0.0, 0.0]).is_err());
    assert!(low_pass(48000, 24000.0, q).is_err());
    let mut different_rate = Chain::new(44100)?;
    assert!(different_rate.push(low_pass(48000, 1000.0, q)?).is_err());
    Ok(())
}

fn test_gain_clock() -> Result<(), &'static str> {
    let points = [GainPoint { frame: 1, gain_milli: 0 }, GainPoint { frame: 5, gain_milli: 1000 }];
    let mut both = Chain::new(48000)?;
    both.push(gain_automation(&points)?)?;
    let mut split = Chain::new(48000)?;
    split.push(gain_automation(&points)?)?;
    let mut contiguous = [(10000i64, -10000i64); 8];
    let mut broken = contiguous;
    both.process(&mut contiguous, None)?;
    split.process(&mut broken[..2], None)?;
    split.process(&mut broken[2..7], None)?;
    split.process(&mut broken[7..], None)?;
    assert!(contiguous == broken && split.position() == 8);
    assert!(contiguous[0].0 == 0 && contiguous[1].0 == 0 && contiguous[2].0 == 2500);
    assert!(contiguous[4].1 == -7500 && contiguous[7].0 == 10000);
    assert!(split.push(gain_automation(&points)?).is_err());
    assert!(gain_automation(&[GainPoint { frame: 2, gain_milli: 1000 }, GainPoint { frame: 2, gain_milli: 0 }]).is_err());

    // Half a Q20 quantum must survive until the following gain restores it.
    let mut exact = Chain::new(48000)?;
    exact.push(gain_automation(&[GainPoint { frame: 0, gain_milli: 500 }])?)?;
    exact.push(gain_automation(&[GainPoint { frame: 0, gain_milli: 2000 }])?)?;
    let mut smallest: [Frame; 1] = [(1, -1)];
    exact.process(&mut smallest, None)?;
    assert!(smallest[0] == (1, -1));

    let mut rejected = Chain::new(48000)?;
    rejected.push(gain_automation(&[GainPoint { frame: 0, gain_milli: 4000 }])?)?;
    let mut outside: [Frame; 1] = [(MAX_Q20, 1)];
    assert!(rejected.process(&mut outside, None).is_err());
    assert!(rejected.process(&mut smallest, None).is_err());
    Ok(())
}

fn test_dynamics() -> Result<(), &'static str> {
    let settings = CompressorSettings {
        threshold_dbfs: -12.041199826559248, ratio: 4.0,
        attack_frames: 0, release_frames: 0, makeup_db: 0.0, use_sidechain: true,
    };
    let mut keyed = Chain::new(48000)?;
    keyed.push(compressor(&settings)?)?;
    let weak_pair = (test_q20(0.125), test_q20(0.0625));
    let key = [(test_q20(0.5), 0), (0, 0)];
    let mut source: [Frame; 2] = [weak_pair; 2];
    assert!(keyed.process(&mut source, None).is_err());
    assert!(keyed.process(&mut source, Some(&key[..1])).is_err());
    assert!(keyed.position() == 0 && source[0] == weak_pair);
    keyed.process(&mut source, Some(&key))?;
    assert!(source[0].0 == test_q20(0.07432544468767007));
    assert!(source[0].1 == test_q20(0.037162722343835034));
    assert!(source[1] == weak_pair);

    let mut envelope = Chain::new(48000)?;
    let eased = CompressorSettings {
        threshold_dbfs: -12.041199826559248, ratio: 4.0, attack_frames: 8,
        release_frames: 80, makeup_db: 0.0, use_sidechain: false,
    };
    envelope.push(compressor(&eased)?)?;
    let loud_pair = (test_q20(0.5), test_q20(-0.125));
    let mut burst = [loud_pair; 80];
    envelope.process(&mut burst, None)?;
    assert!(burst[0] == loud_pair && burst[16].0 < burst[5].0 && burst[79].0 < burst[16].0);
    let mut tail = [weak_pair; 400];
    envelope.process(&mut tail, None)?;
    assert!(tail[0].0 < tail[60].0 && tail[399] == weak_pair);

    let mut limited = Chain::new(48000)?;
    limited.push(sample_peak_limiter(-6.0, 48)?)?;
    let peak = test_q20(1.2);
    let mut impulse: [Frame; 2] = [(peak, -peak / 2), (peak / 8, 0)];
    limited.process(&mut impulse, None)?;
    assert!(impulse[0].0 == test_q20(0.5011872336272722));
    assert!(impulse[0].1 == test_q20(-0.2505936168136361));
    assert!(impulse[1].0 > 0 && impulse[1].0 < peak / 8);
    let mut unity_limit = Chain::new(48000)?;
    unity_limit.push(sample_peak_limiter(0.0, 0)?)?;
    let mut rails: [Frame; 1] = [(PCM_FULL_SCALE_Q20, -PCM_FULL_SCALE_Q20)];
    unity_limit.process(&mut rails, None)?;
    assert!(rails[0] == (32767 * PCM_UNIT, -32767 * PCM_UNIT));
    Ok(())
}

fn test_drive() -> Result<(), &'static str> {
    let mut one = Chain::new(48000)?;
    let mut split = Chain::new(48000)?;
    let mut dry = Chain::new(48000)?;
    one.push(drive(18.0, -14.0, 1000)?)?;
    split.push(drive(18.0, -14.0, 1000)?)?;
    dry.push(drive(48.0, -48.0, 0)?)?;
    let mut expected = fill_tone(2111.0, MAX_BLOCK_FRAMES);
    let mut pieces = expected.clone();
    dry.process(&mut pieces, None)?;
    assert!(expected == pieces);
    one.process(&mut expected, None)?;
    for block in pieces.chunks_mut(137) { split.process(block, None)?; }
    assert!(expected == pieces && split.position() == MAX_BLOCK_FRAMES);
    assert!(pieces.iter().all(|p| p.1 == 0));
    let mut hot = Chain::new(96000)?;
    hot.push(drive(48.0, 0.0, 1000)?)?;
    let mut step = [(MAX_Q20, -MAX_Q20); 4];
    step[2] = (0, 0);
    step[3] = (0, 0);
    hot.process(&mut step, None)?;
    assert!(step[0].0 > 0 && step[0].0 == -step[0].1 && step[1].0 <= PCM_FULL_SCALE_Q20);
    assert!(step[2] == step[0] && step[3] == (0, 0));
    assert!(drive(f64::INFINITY, 0.0, 0).is_err());
    assert!(drive(0.0, 0.1, 1000).is_err());
    assert!(drive(0.0, 0.0, 1001).is_err());
    Ok(())
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    test_drive()?;
    test_biquads()?;
    test_gain_clock()?;
    test_dynamics()
}
