// Prepared room effects. The caller controls where a named recording may be
// read. This module handles format-neutral Q20 conversion and work admission.
use crate::{acoustics, audio, cutoff, effects, moddelay, phaser};

const MAX_IR_RESIDENT_FRAMES: usize = 1_048_576; // 16 MiB normalized taps
const MAX_BUS_STATE_BYTES: usize = 64 * 1024 * 1024;
pub(crate) const MAX_ROOM_WORK: usize = 640_000_000;

#[derive(Clone)]
pub(crate) enum Spec {
    Reverb { path: String, out: Option<usize>, dry: f64, wet: f64 },
    Delay { left: f64, right: f64 },
    Modulated(moddelay::Settings),
    Phaser(phaser::Settings),
    Cutoff(cutoff::Settings),
    Spatial { pan: f64, distance: f64, propagation: bool },
}

impl Spec {
    pub(crate) fn validate(&self, rate: u32) -> Result<(), &'static str> {
        match self {
            Spec::Reverb { path, out, dry, wet } => {
                let name = path.as_str();
                if !crate::file_open::source_name(name) {
                    return Err("reverb requires a scoped WAV or FLAC asset basename");
                }
                if out.map_or(false, |end| end == 0 || end > acoustics::MAX_IMPULSE_FRAMES) {
                    return Err("reverb out must be 1..262144 impulse frames");
                }
                if !dry.is_finite() || !wet.is_finite() || *dry < 0.0 || *dry > 4.0 || *wet < 0.0 || *wet > 4.0 {
                    return Err("reverb dry and wet gains must be finite and in 0..4");
                }
            }
            Spec::Delay { left, right } => {
                let bound = (rate * 2) as f64;
                if !left.is_finite() || !right.is_finite() || *left < 0.0 || *left > bound
                    || *right < 0.0 || *right > bound {
                    return Err("delay must be between zero and two seconds in frames");
                }
            }
            Spec::Modulated(settings) => settings.validate(rate)?,
            Spec::Phaser(settings) => settings.validate(rate)?,
            Spec::Cutoff(settings) => settings.validate(rate)?,
            Spec::Spatial { pan, distance, .. } => {
                if !pan.is_finite() || *pan < -1.0 || *pan > 1.0 { return Err("spatial pan must be -1..1"); }
                if !distance.is_finite() || *distance < 1.0 || *distance > 300.0 {
                    return Err("spatial distance must be 1..300 metres");
                }
            }
        }
        Ok(())
    }

    pub(crate) fn bind(&self, rate: u32, assets: &Assets) -> Result<Processor, &'static str> {
        match self {
            Spec::Reverb { path, out, dry, wet } => {
                let impulse = assets.find(path.as_str(), *out).ok_or("unprepared reverb impulse")?;
                Ok(Processor::Reverb(acoustics::Convolver::new(rate, impulse.rate, &impulse.samples,
                    impulse.mono, *dry, *wet)?))
            }
            Spec::Delay { left, right } => Ok(Processor::Delay(acoustics::StereoDelay::new(rate, *left, *right)?)),
            Spec::Modulated(settings) => Ok(Processor::Modulated(moddelay::Processor::new(rate, settings)?)),
            Spec::Phaser(settings) => Ok(Processor::Phaser(phaser::Processor::new(rate, settings)?)),
            Spec::Cutoff(settings) => Ok(Processor::Cutoff(cutoff::Processor::new(rate, settings)?)),
            Spec::Spatial { pan, distance, propagation } => Ok(Processor::Spatial(
                acoustics::Spatializer::new(rate, *pan, *distance, *propagation)?)),
        }
    }
}


pub(crate) enum Processor {
    Reverb(acoustics::Convolver),
    Delay(acoustics::StereoDelay),
    Modulated(moddelay::Processor),
    Phaser(phaser::Processor),
    Cutoff(cutoff::Processor),
    Spatial(acoustics::Spatializer),
}

impl Processor {
    pub(crate) fn process(&mut self, sample: acoustics::Frame) -> Result<acoustics::Frame, &'static str> {
        match self {
            Processor::Reverb(filter) => filter.process_frame(sample),
            Processor::Delay(filter) => filter.process_frame(sample),
            Processor::Modulated(filter) => filter.process_frame(sample),
            Processor::Phaser(filter) => filter.process_frame(sample),
            Processor::Cutoff(filter) => filter.process(sample),
            Processor::Spatial(filter) => filter.process_frame(effects::mono_fold(sample)),
        }
    }
}


pub(crate) struct Impulse {
    rate: u32,
    mono: bool,
    samples: Vec<acoustics::Frame>,
}

pub(crate) fn impulse_frames(
    input_rate: u32, mix_rate: u32, available: usize, out: Option<usize>,
) -> Result<usize, &'static str> {
    if input_rate != mix_rate { return Err("reverb impulse rate must match the mix; resample it first"); }
    let frames = out.unwrap_or(available);
    if frames == 0 || frames > available || frames > acoustics::MAX_IMPULSE_FRAMES {
        return Err("reverb impulse must contain 1..262144 frames; use out=N to trim a longer file");
    }
    Ok(frames)
}

impl Impulse {
    pub(crate) fn from_source(
        source: &impl audio::SampleSource, rate: u32, out: Option<usize>, remaining: usize,
    ) -> Result<Impulse, &'static str> {
        let frames = impulse_frames(source.rate(), rate, audio::pcm_frames(source)?, out)?;
        if frames > remaining { return Err("reverb impulse sample storage limit exceeded"); }

        let channels = source.channels() as usize;
        let mono = channels == 1;
        let mut samples = Vec::with_capacity(frames);
        for frame in 0..frames {
            let index = frame * channels;
            let left = effects::channel_input(source.sample_q20(index));
            let right = if mono { left } else { effects::channel_input(source.sample_q20(index + 1)) };
            if left.abs() > acoustics::MAX_IMPULSE_TAP || right.abs() > acoustics::MAX_IMPULSE_TAP {
                return Err("reverb impulse contains sample above 8x full scale");
            }
            samples.push((left, right));
        }
        Ok(Impulse { rate, mono, samples })
    }
}


pub(crate) struct Assets {
    responses: Vec<(String, Option<usize>, Impulse)>,
    frames: usize,
    pub(crate) work: usize,
}

impl Assets {
    pub(crate) fn new() -> Assets {
        Assets { responses: Vec::new(), frames: 0, work: 0 }
    }

    fn find(&self, name: &str, out: Option<usize>) -> Option<&Impulse> {
        for (path, stop, response) in &self.responses {
            if path.as_str() == name && *stop == out { return Some(response); }
        }
        None
    }

    pub(crate) fn admit(
        &mut self, spec: &Spec, mix_rate: u32, mix_frames: usize, bus_state: &mut usize,
        work_limit: usize, load: &mut impl FnMut(&str, Option<usize>, usize) -> Result<Impulse, &'static str>,
    ) -> Result<(), &'static str> {
        let (state, work) = match spec {
            Spec::Reverb { path, out, wet, .. } => {
                if self.find(path.as_str(), *out).is_none() {
                    let response = load(path.as_str(), *out, MAX_IR_RESIDENT_FRAMES - self.frames)?;
                    self.frames += response.samples.len();
                    self.responses.push((path.clone(), *out, response));
                }
                let response = self.find(path.as_str(), *out).ok_or("unprepared reverb impulse")?;
                acoustics::convolution_budget(mix_frames, response.samples.len(), response.mono, *wet != 0.0)
            }
            Spec::Modulated(settings) => settings.budget(mix_rate, mix_frames)?,
            Spec::Phaser(settings) => settings.budget(mix_rate, mix_frames)?,
            Spec::Cutoff(settings) => settings.budget(mix_rate, mix_frames)?,
            Spec::Delay { .. } | Spec::Spatial { .. } => ((2 * mix_rate as usize + 2) * 16 + 4096, mix_frames),
        };
        if state > MAX_BUS_STATE_BYTES - *bus_state {
            return Err("room effects exceed per-bus DSP memory budget");
        }
        if work > work_limit - self.work {
            return Err("room effects exceed render convolution work budget");
        }
        *bus_state += state;
        self.work += work;
        Ok(())
    }
}
