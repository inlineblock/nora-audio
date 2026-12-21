// Short stereo modulated delay: one causal ring, one deterministic LFO,
// shared by chorus and flanger racks. No frame buffers or audio-rate libm.
use crate::acoustics::{self, Frame};
use crate::effects::{self, fadd, fdiv, fmul, fsub, Automation, GainPoint};
use crate::audio::MAX_FRAMES;

const TAU: f64 = 6.283185307179586;
pub(crate) const MIN_DELAY_US: u32 = 125; // one sample even at 8 kHz
pub(crate) const MAX_DELAY_US: u32 = 100_000;
pub(crate) const MAX_RATE_MHZ: u32 = 20_000;
pub(crate) const MAX_FEEDBACK_MILLI: i32 = 900;
pub(crate) const MAX_SPREAD_DEG: u32 = 359;
const REFRESH: u32 = 128;
const SILENCE: Frame = (0.0, 0.0);

#[derive(Clone)]
pub(crate) struct Settings {
    pub(crate) center_us: u32,
    pub(crate) depth_us: u32,
    pub(crate) rate_mhz: u32,
    pub(crate) feedback_milli: i32,
    pub(crate) wet_milli: u32,
    pub(crate) spread_deg: u32,
    pub(crate) wet_curve: Option<Vec<GainPoint>>,
}

impl Settings {
    pub(crate) fn validate(&self, sample_rate: u32) -> Result<(), &'static str> {
        if !(8000..=96000).contains(&sample_rate) { return Err("moddelay requires a mix rate in 8000..96000 Hz"); }
        if self.center_us > MAX_DELAY_US || self.depth_us > self.center_us ||
            self.center_us - self.depth_us < MIN_DELAY_US || self.center_us + self.depth_us > MAX_DELAY_US {
            return Err("moddelay center plus/minus depth must stay within 125..100000 microseconds");
        }
        if self.rate_mhz == 0 || self.rate_mhz > MAX_RATE_MHZ {
            return Err("moddelay rate must be 1..20000 millihertz");
        }
        if !(-MAX_FEEDBACK_MILLI..=MAX_FEEDBACK_MILLI).contains(&self.feedback_milli) ||
            self.wet_milli > 1000 || self.spread_deg > MAX_SPREAD_DEG {
            return Err("moddelay needs feedback -900..900, wet 0..1000, and spread 0..359 degrees");
        }
        if let Some(points) = self.wet_curve.as_ref() {
            if points.is_empty() || points.len() > effects::MAX_GAIN_POINTS ||
                points.iter().any(|p| p.frame >= MAX_FRAMES || p.gain_milli > 1000) ||
                points.windows(2).any(|pair| pair[0].frame >= pair[1].frame) {
                return Err("moddelay wet curve requires ordered in-range frames and values 0..1000");
            }
        }
        // 2*pi*depth_seconds*rate_hz must be strictly below 1. 6.283186
        // rounds 2*pi upward so the check is conservative; rows are already
        // bounded, and the whole product fits u64.
        if 6_283_186 * self.depth_us as u64 * self.rate_mhz as u64 >= 1_000_000_000_000_000 {
            return Err("moddelay depth and rate would reverse the causal read head");
        }
        Ok(())
    }

    fn active(&self) -> bool {
        self.wet_milli != 0 && self.wet_curve.as_ref().map_or(true, |points| points.iter().any(|p| p.gain_milli != 0))
    }

    fn ring_len(&self, rate: u32) -> usize {
        let bound = (self.center_us + self.depth_us) as u64 * rate as u64;
        // Ceil plus room for interpolation's older sample.
        ((bound + 999_999) / 1_000_000) as usize + 2
    }

    pub(crate) fn budget(&self, rate: u32, frames: usize) -> Result<(usize, usize), &'static str> {
        self.validate(rate)?;
        if let Some(points) = self.wet_curve.as_ref() {
            if points.last().map_or(false, |point| point.frame >= frames) {
                return Err("moddelay wet curve point lies outside mix");
            }
        }
        if !self.active() { return Ok((0, 0)); }
        let points = self.wet_curve.as_ref().map_or(0, |curve| curve.len());
        // Bound live compiled segments and frame interpolation in addition
        // to the existing delay budget. Static admission remains identical.
        let curve_bytes = if points == 0 { 0 } else { points * 32 + 128 };
        let work = frames.checked_mul(if points == 0 { 4 } else { 7 })
            .and_then(|base| base.checked_add(points)).ok_or("moddelay work exceeds render budget")?;
        Ok((self.ring_len(rate) * 16 + 512 + curve_bytes, work))
    }
}

// Integer-phase clock shared by this delay and the phaser. The sampler
// can call it across any render block size without restarting phase.

pub(crate) struct Oscillator {
    phase: u32,
    cycle: u32,
    step: u32,
    left_sin: f64,
    left_cos: f64,
    step_sin: f64,
    step_cos: f64,
    spread_sin: f64,
    spread_cos: f64,
    until_reset: u32,
}

impl Oscillator {
    pub(crate) fn new(rate: u32, rate_mhz: u32, spread_deg: u32) -> Self {
        let cycle = rate * 1000;
        let delta = fmul(TAU, fdiv(rate_mhz as f64, cycle as f64));
        let spread = fmul(TAU, fdiv(spread_deg as f64, 360.0));
        Self {
            phase: 0, cycle, step: rate_mhz,
            left_sin: 0.0, left_cos: 1.0, step_sin: delta.sin(), step_cos: delta.cos(),
            spread_sin: spread.sin(), spread_cos: spread.cos(), until_reset: 0,
        }
    }

    pub(crate) fn next(&mut self) -> (f64,f64) {
        if self.until_reset == 0 {
            // Re-anchor against an exact sample-clock phase, every 128
            // frames regardless of renderer block size. This bounds drift
            // and avoids a pair of trigonometric calls on every sample.
            let at = fmul(TAU, fdiv(self.phase as f64, self.cycle as f64));
            self.left_sin = at.sin();
            self.left_cos = at.cos();
            self.until_reset = REFRESH;
        }
        let right = fadd(fmul(self.left_sin, self.spread_cos), fmul(self.left_cos, self.spread_sin));
        let left = self.left_sin;
        self.left_sin = fadd(fmul(left, self.step_cos), fmul(self.left_cos, self.step_sin));
        self.left_cos = fsub(fmul(self.left_cos, self.step_cos), fmul(left, self.step_sin));
        self.phase += self.step;
        if self.phase >= self.cycle { self.phase -= self.cycle; }
        self.until_reset -= 1;
        (left,right)
    }
}


pub(crate) struct Processor {
    ring: Vec<Frame>,
    cursor: usize,
    center: f64,
    depth: f64,
    peak: f64,
    feedback: f64,
    dry: f64,
    wet: f64,
    mix: f64,
    automation: Option<Automation>,
    frame: usize,
    clock: Oscillator,
}

impl Processor {
    pub(crate) fn new(rate: u32, settings: &Settings) -> Result<Processor, &'static str> {
        settings.validate(rate)?;
        let feedback = fdiv(settings.feedback_milli as f64, 1000.0);
        let mix = fdiv(settings.wet_milli as f64, 1000.0);
        // The entire zero curve bypasses allocation. A zero segment in a
        // nonzero curve must keep the delay clock, phase and feedback warm.
        let length = if settings.active() { settings.ring_len(rate) } else { 0 };
        let automation = if length == 0 { None } else if let Some(points) = settings.wet_curve.as_ref() {
            Some(effects::scalar_automation(points, 1000, "moddelay wet curve values must be 0..1000")?)
        } else { None };
        let nominal = rate as f64;
        let as_frames = |us: u32| fdiv(fmul(us as f64, nominal), 1_000_000.0);
        Ok(Processor {
            ring: vec![SILENCE; length], cursor: 0,
            center: as_frames(settings.center_us), depth: as_frames(settings.depth_us),
            peak: as_frames(settings.center_us + settings.depth_us),
            feedback, dry: fsub(1.0, mix), wet: fmul(mix, fsub(1.0, feedback.abs())),
            mix, automation, frame: 0,
            clock: Oscillator::new(rate,settings.rate_mhz,settings.spread_deg),
        })
    }

    fn taps(&mut self) -> (f64, f64) {
        if self.depth == 0.0 { return (self.center, self.center); }
        let (left,right) = self.clock.next();
        let position = |signal: f64| fadd(self.center, fmul(signal, self.depth)).max(1.0).min(self.peak);
        (position(left), position(right))
    }

    pub(crate) fn process_frame(&mut self, sample: Frame) -> Result<Frame, &'static str> {
        if !acoustics::valid_frame(sample) { return Err("moddelay input contains an invalid sample"); }
        if self.ring.is_empty() { return Ok(sample); }
        let cursor = self.cursor;
        let (left, right) = self.taps();
        // Tap strictly before writing: at least one sample, so the feedback
        // path never forms an algebraic loop. Linear taps are convex.
        let delayed = acoustics::read_variable_delay(&self.ring, cursor, left, right);
        let store = |input: f64, echo: f64| {
            let value = fadd(input, fmul(self.feedback, echo));
            if value.abs() < 1e-25 { 0.0 } else { value }
        };
        self.ring[cursor] = (store(sample.0, delayed.0), store(sample.1, delayed.1));
        self.cursor = if cursor + 1 == self.ring.len() { 0 } else { cursor + 1 };
        // (1 - abs(feedback)) keeps any bounded input's wet stream bounded
        // even across transients; this is not a final bus peak limiter.
        let (dry, wet) = if let Some(automation) = self.automation.as_mut() {
            let amount = fmul(self.mix, automation.gain(self.frame).max(0.0).min(1.0));
            self.frame += 1;
            if amount == 0.0 { return Ok(sample); }
            (fsub(1.0, amount), fmul(amount, fsub(1.0, self.feedback.abs())))
        } else { (self.dry, self.wet) };
        Ok((fadd(fmul(sample.0, dry), fmul(delayed.0, wet)),
            fadd(fmul(sample.1, dry), fmul(delayed.1, wet))))
    }
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    let chorus = Settings { center_us: 18000, depth_us: 2200, rate_mhz: 430,
        feedback_milli: 0, wet_milli: 360, spread_deg: 90, wet_curve: None };
    assert!(chorus.budget(96000, 1000)? == (31_584, 4000));
    let mut bad = chorus.clone();
    bad.depth_us = 17900;
    assert!(bad.validate(96000).is_err());
    bad = chorus.clone();
    bad.depth_us = 17500;
    bad.rate_mhz = MAX_RATE_MHZ;
    assert!(bad.validate(96000).is_err());
    let mut osc = Processor::new(48000, &chorus)?;
    for frame in 0..96001u32 {
        let fraction = fdiv((frame * chorus.rate_mhz % (48000 * 1000)) as f64, 48_000_000.0);
        let angle = fmul(TAU, fraction);
        let (l, r) = osc.taps();
        assert!(fsub(l, fadd(864.0, fmul(105.6, angle.sin()))).abs() < 1e-9);
        assert!(fsub(r, fadd(864.0, fmul(105.6, angle.cos()))).abs() < 1e-9);
    }
    let mut fixed = chorus;
    fixed.center_us = 125;
    fixed.depth_us = 0;
    fixed.wet_milli = 1000;
    fixed.feedback_milli = -500;
    let mut tap = Processor::new(8000, &fixed)?;
    assert!(tap.process_frame((1.0, 0.0))? == SILENCE);
    assert!(tap.process_frame(SILENCE)? == (0.5, 0.0));
    assert!(tap.process_frame(SILENCE)? == (-0.25, 0.0));
    assert!(tap.process_frame(SILENCE)? == (0.125, 0.0));
    fixed.feedback_milli = 0;
    fixed.center_us = 3125;
    let mut old = acoustics::StereoDelay::new(48000, 150.0, 150.0)?;
    let mut new = Processor::new(48000, &fixed)?;
    for i in 0..1000u32 {
        let f = (i % 31) as f64;
        let sample = (fmul(f, 0.03), fmul(f, -0.015));
        assert!(old.process_frame(sample)? == new.process_frame(sample)?);
    }
    fixed.wet_milli = 0;
    let mut bypass = Processor::new(48000, &fixed)?;
    assert!(bypass.ring.is_empty() && bypass.process_frame((1.25, -1.0))? == (1.25, -1.0));
    fixed.feedback_milli = -500;
    fixed.wet_milli = 1000;
    fixed.wet_curve = Some(vec![GainPoint { frame: 0, gain_milli: 0 },
        GainPoint { frame: 150, gain_milli: 1000 }, GainPoint { frame: 300, gain_milli: 0 }]);
    let mut warm = Processor::new(48000, &fixed)?;
    let s = (1.0,-0.75);
    assert!(warm.process_frame(s)? == s);
    for _ in 1..150 { assert!(warm.process_frame(SILENCE)? == SILENCE); }
    assert!(warm.process_frame(SILENCE)? == (0.5,-0.375));
    fixed.wet_curve = Some(vec![GainPoint { frame: 0, gain_milli: 0 }]);
    assert!(fixed.budget(48000, 1000)? == (0,0));
    assert!(Processor::new(48000,&fixed)?.ring.is_empty());
    Ok(())
}

