// Four first-order all-pass stages, with one shared modulation clock and
// no delay line. The existing chain owns ordering, Q20 and bus admission.
use crate::{acoustics, audio, effects, moddelay};
use crate::effects::{fadd, fdiv, fmul, fsub, Automation, Biquad, GainPoint};

const COUNT: usize = 4;
const PI: f64 = 3.141592653589793;

#[derive(Clone)]
pub(crate) struct Settings {
    pub(crate) low_hz: f64,
    pub(crate) high_hz: f64,
    pub(crate) rate_mhz: u32,
    pub(crate) wet_milli: u32,
    pub(crate) spread_deg: u32,
    pub(crate) wet_curve: Option<Vec<GainPoint>>,
}

impl Settings {
    pub(crate) fn validate(&self, rate: u32) -> Result<(), &'static str> {
        if !(8000..=96000).contains(&rate) || !self.low_hz.is_finite() || !self.high_hz.is_finite() ||
            self.low_hz < 10.0 || self.low_hz > self.high_hz || self.high_hz > fmul(rate as f64,0.45) {
            return Err("phaser corners require 10 Hz <= low <= high <= 45 percent of the mix rate");
        }
        if self.rate_mhz == 0 || self.rate_mhz > moddelay::MAX_RATE_MHZ || self.wet_milli > 1000 ||
            self.spread_deg > moddelay::MAX_SPREAD_DEG {
            return Err("phaser needs rate 1..20000 millihertz, wet 0..1000, and spread 0..359 degrees");
        }
        if let Some(points) = &self.wet_curve {
            if points.is_empty() || points.len() > effects::MAX_GAIN_POINTS ||
                points.iter().any(|p| p.frame >= audio::MAX_FRAMES || p.gain_milli > 1000) ||
                points.windows(2).any(|p| p[0].frame >= p[1].frame) {
                return Err("phaser wet curve requires ordered in-range frames and values 0..1000");
            }
        }
        Ok(())
    }

    fn active(&self) -> bool {
        self.wet_milli != 0 && self.wet_curve.as_ref().map_or(true, |points| points.iter().any(|p| p.gain_milli != 0))
    }

    pub(crate) fn budget(&self, rate: u32, frames: usize) -> Result<(usize, usize), &'static str> {
        self.validate(rate)?;
        if self.wet_curve.as_ref().and_then(|p| p.last()).map_or(false, |p| p.frame >= frames) {
            return Err("phaser wet curve point lies outside mix");
        }
        if !self.active() { return Ok((0,0)); }
        let points = self.wet_curve.as_ref().map_or(0, |knots| knots.len());
        // Four fixed biquads, oscillator, envelope metadata and allocator allowance.
        let live = 768 + points * 32;
        let work = frames.checked_mul(if points == 0 { 12 } else { 15 })
            .and_then(|n| n.checked_add(points)).ok_or("phaser work exceeds render budget")?;
        Ok((live,work))
    }
}

fn pole(rate: u32, hz: f64) -> Result<f64, &'static str> {
    let warp = fdiv(fmul(PI,hz),rate as f64).tan();
    let value = fdiv(fsub(warp,1.0),fadd(warp,1.0));
    if !value.is_finite() || value.abs() >= 0.99995 { return Err("phaser pole has no decay margin"); }
    Ok(value)
}


struct State {
    stages: [Biquad; COUNT],
    clock: moddelay::Oscillator,
    low: f64,
    span: f64,
    wet: f64,
    frame: usize,
    automation: Option<Automation>,
}


pub(crate) struct Processor(Option<Box<State>>);

impl Processor {
    pub(crate) fn new(rate: u32, settings: &Settings) -> Result<Self, &'static str> {
        settings.validate(rate)?;
        if !settings.active() { return Ok(Self(None)); }
        let low = pole(rate,settings.low_hz)?;
        let high = pole(rate,settings.high_hz)?;
        let automation = if let Some(points) = &settings.wet_curve {
            Some(effects::scalar_automation(points,1000,"phaser wet curve values must be 0..1000")?)
        } else { None };
        Ok(Self(Some(Box::new(State {
            stages: [Biquad::first_allpass(rate), Biquad::first_allpass(rate),
                Biquad::first_allpass(rate), Biquad::first_allpass(rate)],
            clock: moddelay::Oscillator::new(rate,settings.rate_mhz,settings.spread_deg),
            low, span: fsub(high,low), wet: fdiv(settings.wet_milli as f64,1000.0),
            frame: 0, automation,
        }))))
    }

    pub(crate) fn process_frame(&mut self, sample: acoustics::Frame) -> Result<acoustics::Frame, &'static str> {
        if !acoustics::valid_frame(sample) { return Err("phaser input contains an invalid sample"); }
        let state = match &mut self.0 { Some(live) => live, None => return Ok(sample) };
        let (left_pole,right_pole) = if state.span == 0.0 { (state.low,state.low) } else {
            let (l,r) = state.clock.next();
            let position = |wave: f64| fadd(state.low, fmul(state.span, fmul(0.5,fadd(1.0,wave.max(-1.0).min(1.0)))));
            (position(l),position(r))
        };
        let mut filtered = sample;
        for stage in &mut state.stages {
            filtered = (stage.capture_allpass(0,filtered.0,left_pole),stage.capture_allpass(1,filtered.1,right_pole));
        }
        let amount = if let Some(curve) = &mut state.automation {
            fmul(state.wet, curve.gain(state.frame).max(0.0).min(1.0))
        } else { state.wet };
        state.frame += 1;
        if amount == 0.0 { return Ok(sample); } // maintain warm state above even when dry
        if amount == 1.0 { return Ok(filtered); }
        let dry = fsub(1.0,amount);
        Ok((fadd(fmul(sample.0,dry),fmul(filtered.0,amount)),
            fadd(fmul(sample.1,dry),fmul(filtered.1,amount))))
    }
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    for rate in [8000,44100,48000,96000] {
        let mut settings = Settings { low_hz: 430.0, high_hz: 1800.0, rate_mhz: 710,
            wet_milli: 690, spread_deg: 90, wet_curve: None };
        assert!(pole(rate,10.0)?.abs() < 0.99995);
        assert!(settings.budget(rate,19001)?.0 <= 2048);
        let mut wet = Processor::new(rate,&settings)?;
        let mut changed = false;
        for i in 0..400 {
            let data = if i == 3 { (0.62,-0.41) } else { (0.0,0.0) };
            let got = wet.process_frame(data)?;
            changed |= got != data;
            assert!(got.0.is_finite() && got.1.is_finite());
        }
        assert!(changed);
        let mut full = Processor::new(rate,&settings)?;
        settings.wet_curve = Some(vec![GainPoint { frame: 0, gain_milli: 0 },
            GainPoint { frame: 132, gain_milli: 0 }, GainPoint { frame: 253, gain_milli: 1000 }]);
        let mut swept = Processor::new(rate,&settings)?;
        for i in 0..480 {
            let data = (fmul((i % 17) as f64,0.008),fmul(-0.003,(i % 23) as f64));
            let a = full.process_frame(data)?;
            let b = swept.process_frame(data)?;
            if i <= 132 { assert!(b == data); }
            if i >= 253 { assert!(b == a); } // same warmed four-section state
        }
        settings.wet_curve = Some(vec![GainPoint { frame: 0, gain_milli: 0 }]);
        assert!(settings.budget(rate,481)? == (0,0));
        assert!(Processor::new(rate,&settings)?.process_frame((0.17,-0.23))? == (0.17,-0.23));
        settings.high_hz = fmul(rate as f64,0.50);
        assert!(Processor::new(rate,&settings).is_err());
    }
    Ok(())
}
